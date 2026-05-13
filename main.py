"""
Disk Analyzer — PyQt6 desktop app for finding the largest files and folders.
Run:     python main.py
Package: pyinstaller --onefile --windowed main.py
"""

import os
import shutil
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QFont
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


# ─────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────

def human_size(size_bytes: int) -> str:
    """Convert a byte count to a human-readable string."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} PB"


def folder_size(path: Path) -> int:
    """Recursively sum the size of all readable files under a folder."""
    total = 0
    try:
        for entry in os.scandir(path):
            try:
                if entry.is_dir(follow_symlinks=False):
                    total += folder_size(Path(entry.path))
                else:
                    total += entry.stat(follow_symlinks=False).st_size
            except (OSError, PermissionError):
                pass  # skip unreadable entries silently
    except (OSError, PermissionError):
        pass
    return total


# ─────────────────────────────────────────────
#  Background worker
# ─────────────────────────────────────────────

class ScanWorker(QThread):
    """
    Runs the directory scan on a background thread so the UI stays responsive.
    Emits progress updates and delivers results when done.
    """

    # (current_item_name, items_scanned_so_far, total_items)
    progress = pyqtSignal(str, int, int)
    # list of (path, is_dir, size_bytes) sorted largest-first, top 10
    finished = pyqtSignal(list)
    error = pyqtSignal(str)

    def __init__(self, directory: Path) -> None:
        super().__init__()
        self.directory = directory

    def run(self) -> None:
        try:
            # First pass: collect all direct children
            try:
                entries = list(self.directory.iterdir())
            except (OSError, PermissionError) as exc:
                self.error.emit(f"Cannot read directory:\n{exc}")
                return

            if not entries:
                self.error.emit("The selected directory is empty.")
                return

            results: list[tuple[Path, bool, int]] = []
            total = len(entries)

            for i, entry in enumerate(entries, start=1):
                self.progress.emit(entry.name, i, total)
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    size = folder_size(entry) if is_dir else entry.stat(follow_symlinks=False).st_size
                    results.append((entry, is_dir, size))
                except (OSError, PermissionError):
                    pass  # skip unreadable items silently

            # Sort descending by size, keep top 10
            results.sort(key=lambda t: t[2], reverse=True)
            self.finished.emit(results[:10])

        except Exception as exc:  # noqa: BLE001 — catch-all for unexpected errors
            self.error.emit(f"Unexpected error during scan:\n{exc}")


# ─────────────────────────────────────────────
#  Main window
# ─────────────────────────────────────────────

class DiskAnalyzer(QMainWindow):
    """Main application window with two screens managed by a QStackedWidget."""

    PAGE_HOME = 0
    PAGE_RESULTS = 1

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Disk Analyzer")
        self.setMinimumSize(720, 480)
        self.resize(820, 540)

        self._chosen_dir: Path | None = None
        self._scan_results: list[tuple[Path, bool, int]] = []
        self._worker: ScanWorker | None = None

        self._build_ui()
        self._build_menu()

    # ── UI construction ──────────────────────

    def _build_ui(self) -> None:
        self._stack = QStackedWidget()
        self.setCentralWidget(self._stack)

        self._stack.addWidget(self._make_home_page())    # PAGE_HOME = 0
        self._stack.addWidget(self._make_results_page()) # PAGE_RESULTS = 1
        self._stack.setCurrentIndex(self.PAGE_HOME)

        self._status: QStatusBar = QStatusBar()
        self.setStatusBar(self._status)
        self._status.showMessage("Choose a directory to get started.")

    def _make_home_page(self) -> QWidget:
        """Landing screen: folder picker + scan button."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(16)

        title = QLabel("Disk Analyzer")
        title_font = QFont()
        title_font.setPointSize(22)
        title_font.setBold(True)
        title.setFont(title_font)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        subtitle = QLabel("Find the largest files and folders in any directory.")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # Directory picker row
        picker_row = QHBoxLayout()
        self._lbl_dir = QLabel("No folder selected")
        self._lbl_dir.setStyleSheet("color: gray;")
        self._lbl_dir.setWordWrap(True)

        btn_pick = QPushButton("Choose Folder…")
        btn_pick.setFixedWidth(140)
        btn_pick.clicked.connect(self._pick_directory)

        picker_row.addWidget(self._lbl_dir, stretch=1)
        picker_row.addWidget(btn_pick)

        self._btn_scan = QPushButton("Scan")
        self._btn_scan.setFixedWidth(120)
        self._btn_scan.setEnabled(False)
        self._btn_scan.setStyleSheet("font-size: 14px; padding: 6px 0;")
        self._btn_scan.clicked.connect(self._start_scan)

        # Progress bar (hidden until scan starts)
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setVisible(False)
        self._progress.setTextVisible(True)

        self._lbl_scanning = QLabel("")
        self._lbl_scanning.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_scanning.setVisible(False)

        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addSpacing(20)
        layout.addLayout(picker_row)
        layout.addWidget(self._btn_scan, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._progress)
        layout.addWidget(self._lbl_scanning)

        return page

    def _make_results_page(self) -> QWidget:
        """Results screen: top-10 table + action buttons."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 8)
        layout.setSpacing(8)

        # Header row
        header_row = QHBoxLayout()
        self._lbl_results_title = QLabel("Top 10 Largest Items")
        font = QFont()
        font.setPointSize(13)
        font.setBold(True)
        self._lbl_results_title.setFont(font)

        btn_back = QPushButton("← New Scan")
        btn_back.setFixedWidth(110)
        btn_back.clicked.connect(self._go_home)

        header_row.addWidget(self._lbl_results_title)
        header_row.addStretch()
        header_row.addWidget(btn_back)
        layout.addLayout(header_row)

        # Scanned directory label
        self._lbl_scanned_dir = QLabel("")
        self._lbl_scanned_dir.setStyleSheet("color: gray; font-size: 11px;")
        self._lbl_scanned_dir.setWordWrap(True)
        layout.addWidget(self._lbl_scanned_dir)

        # Table
        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["Rank", "Name", "Type", "Size"])
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemSelectionChanged.connect(self._on_row_selected)
        layout.addWidget(self._table)

        # Selected-item path display
        self._lbl_selected_path = QLabel("Select an item to see its full path.")
        self._lbl_selected_path.setWordWrap(True)
        self._lbl_selected_path.setStyleSheet(
            "background: #f0f0f0; padding: 6px; border-radius: 4px; font-family: monospace;"
        )
        layout.addWidget(self._lbl_selected_path)

        # Action buttons
        btn_row = QHBoxLayout()
        self._btn_delete = QPushButton("Delete Selected")
        self._btn_delete.setEnabled(False)
        self._btn_delete.clicked.connect(self._delete_selected)

        self._btn_move = QPushButton("Move Selected…")
        self._btn_move.setEnabled(False)
        self._btn_move.clicked.connect(self._move_selected)

        btn_row.addStretch()
        btn_row.addWidget(self._btn_move)
        btn_row.addWidget(self._btn_delete)
        layout.addLayout(btn_row)

        return page

    def _build_menu(self) -> None:
        menu = self.menuBar()

        file_menu = menu.addMenu("&File")

        act_pick = QAction("&Choose Folder…", self)
        act_pick.setShortcut("Ctrl+O")
        act_pick.triggered.connect(self._pick_directory)
        file_menu.addAction(act_pick)

        act_scan = QAction("&Scan", self)
        act_scan.setShortcut("Ctrl+R")
        act_scan.triggered.connect(self._start_scan)
        file_menu.addAction(act_scan)

        file_menu.addSeparator()

        act_quit = QAction("&Quit", self)
        act_quit.setShortcut("Ctrl+Q")
        act_quit.triggered.connect(self.close)
        file_menu.addAction(act_quit)

    # ── Navigation ───────────────────────────

    def _go_home(self) -> None:
        self._stack.setCurrentIndex(self.PAGE_HOME)
        self._progress.setVisible(False)
        self._lbl_scanning.setVisible(False)
        self._btn_scan.setEnabled(self._chosen_dir is not None)
        self._status.showMessage("Choose a directory to scan.")

    # ── Directory picker ─────────────────────

    def _pick_directory(self) -> None:
        start = str(self._chosen_dir) if self._chosen_dir else str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Choose a Folder to Analyze", start)
        if folder:
            self._chosen_dir = Path(folder)
            # Truncate long paths for display
            display = str(self._chosen_dir)
            if len(display) > 70:
                display = "…" + display[-67:]
            self._lbl_dir.setText(display)
            self._lbl_dir.setStyleSheet("")
            self._btn_scan.setEnabled(True)
            self._status.showMessage(f"Folder selected: {self._chosen_dir}")

    # ── Scanning ─────────────────────────────

    def _start_scan(self) -> None:
        if not self._chosen_dir:
            QMessageBox.information(self, "No Folder", "Please choose a folder first.")
            return

        # If a previous worker is still running, ignore the request
        if self._worker and self._worker.isRunning():
            return

        self._btn_scan.setEnabled(False)
        self._progress.setValue(0)
        self._progress.setVisible(True)
        self._lbl_scanning.setText("Scanning…")
        self._lbl_scanning.setVisible(True)
        self._status.showMessage("Scanning…")

        self._worker = ScanWorker(self._chosen_dir)
        self._worker.progress.connect(self._on_scan_progress)
        self._worker.finished.connect(self._on_scan_finished)
        self._worker.error.connect(self._on_scan_error)
        self._worker.start()

    def _on_scan_progress(self, name: str, done: int, total: int) -> None:
        pct = int(done / total * 100) if total else 0
        self._progress.setValue(pct)
        # Truncate long names so the label stays on one line
        short = name if len(name) <= 50 else name[:47] + "…"
        self._lbl_scanning.setText(f"Scanning: {short}")

    def _on_scan_finished(self, results: list) -> None:
        self._scan_results = results
        self._progress.setValue(100)
        self._lbl_scanning.setVisible(False)
        self._btn_scan.setEnabled(True)
        self._populate_table(results)
        self._lbl_scanned_dir.setText(f"Directory: {self._chosen_dir}")
        self._stack.setCurrentIndex(self.PAGE_RESULTS)
        self._status.showMessage(
            f"Scan complete — {len(results)} item(s) shown, sorted by size."
        )

    def _on_scan_error(self, message: str) -> None:
        self._progress.setVisible(False)
        self._lbl_scanning.setVisible(False)
        self._btn_scan.setEnabled(True)
        QMessageBox.warning(self, "Scan Error", message)
        self._status.showMessage("Scan failed.")

    # ── Table population ─────────────────────

    def _populate_table(self, results: list[tuple[Path, bool, int]]) -> None:
        self._table.setRowCount(0)
        self._lbl_selected_path.setText("Select an item to see its full path.")
        self._btn_delete.setEnabled(False)
        self._btn_move.setEnabled(False)

        for rank, (path, is_dir, size) in enumerate(results, start=1):
            row = self._table.rowCount()
            self._table.insertRow(row)

            rank_item = QTableWidgetItem(str(rank))
            rank_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            name_item = QTableWidgetItem(path.name)
            # Store the full path as user data for later retrieval
            name_item.setData(Qt.ItemDataRole.UserRole, str(path))

            type_item = QTableWidgetItem("Folder" if is_dir else "File")
            type_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if is_dir:
                type_item.setForeground(QColor("#1565C0"))  # blue for folders

            size_item = QTableWidgetItem(human_size(size))
            size_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            # Store raw bytes for potential future sorting
            size_item.setData(Qt.ItemDataRole.UserRole, size)

            self._table.setItem(row, 0, rank_item)
            self._table.setItem(row, 1, name_item)
            self._table.setItem(row, 2, type_item)
            self._table.setItem(row, 3, size_item)

    # ── Row selection ────────────────────────

    def _on_row_selected(self) -> None:
        row = self._table.currentRow()
        if row < 0:
            self._lbl_selected_path.setText("Select an item to see its full path.")
            self._btn_delete.setEnabled(False)
            self._btn_move.setEnabled(False)
            return

        name_item = self._table.item(row, 1)
        if name_item:
            full_path = name_item.data(Qt.ItemDataRole.UserRole)
            self._lbl_selected_path.setText(full_path or "—")

        self._btn_delete.setEnabled(True)
        self._btn_move.setEnabled(True)

    def _selected_path(self) -> Path | None:
        row = self._table.currentRow()
        if row < 0:
            return None
        item = self._table.item(row, 1)
        if not item:
            return None
        raw = item.data(Qt.ItemDataRole.UserRole)
        return Path(raw) if raw else None

    # ── Delete ───────────────────────────────

    def _delete_selected(self) -> None:
        path = self._selected_path()
        if not path:
            return

        label = "folder" if path.is_dir() else "file"
        reply = QMessageBox.question(
            self,
            "Confirm Delete",
            f"Permanently delete this {label}?\n\n{path}\n\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            self._status.showMessage("Delete cancelled.")
            return

        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            self._status.showMessage(f"Deleted: {path.name}")
            # Remove from table
            self._table.removeRow(self._table.currentRow())
            # Re-number the Rank column
            for r in range(self._table.rowCount()):
                self._table.item(r, 0).setText(str(r + 1))
            self._lbl_selected_path.setText("Select an item to see its full path.")
            self._btn_delete.setEnabled(False)
            self._btn_move.setEnabled(False)
        except (OSError, shutil.Error) as exc:
            QMessageBox.critical(self, "Delete Failed", f"Could not delete:\n{exc}")
            self._status.showMessage("Delete failed.")

    # ── Move ─────────────────────────────────

    def _move_selected(self) -> None:
        path = self._selected_path()
        if not path:
            return

        dest_folder = QFileDialog.getExistingDirectory(
            self, "Move To…", str(path.parent)
        )
        if not dest_folder:
            return

        dest = Path(dest_folder) / path.name
        # Avoid clobbering an existing item with the same name
        counter = 1
        while dest.exists():
            dest = Path(dest_folder) / f"{path.stem}_{counter}{path.suffix}"
            counter += 1

        try:
            shutil.move(str(path), str(dest))
            self._status.showMessage(f"Moved '{path.name}' → {dest_folder}")
            # Update the stored path in the table so the label reflects the move
            row = self._table.currentRow()
            name_item = self._table.item(row, 1)
            if name_item:
                name_item.setData(Qt.ItemDataRole.UserRole, str(dest))
            self._lbl_selected_path.setText(str(dest))
        except (OSError, shutil.Error) as exc:
            QMessageBox.critical(self, "Move Failed", f"Could not move:\n{exc}")
            self._status.showMessage("Move failed.")


# ─────────────────────────────────────────────
#  Entry point
# ─────────────────────────────────────────────

def main() -> None:
    import sys

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("Disk Analyzer")

    window = DiskAnalyzer()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
