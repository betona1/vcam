"""녹화 목록: 썸네일 · 이름 · 길이 · 해상도 · 크기. 메인 창에 붙는 목록과 큰 썸네일의 '전체 목록' 창.

- 항목마다 체크박스가 있어 여러 파일을 골라 자막을 한꺼번에 만든다 (`SelectionBar`).
- 목록이 보여 주는 폴더는 `FolderBar`로 바꾸고, 📌로 기억해 두면 다음 실행에도 그 폴더를 연다.
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, Signal, Slot
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from vcam.encoding.ffmpeg import FfmpegPaths
from vcam.platform.windows.trash import TrashError, send_to_trash
from vcam.services.media_library import (
    AUDIO_SUFFIXES,
    LibraryItem,
    has_subtitle,
    list_recordings,
    load_item,
    subtitle_names,
)
from vcam.ui import icons
from vcam.ui.tokens import Palette
from vcam.util.paths import format_bytes, format_duration

log = logging.getLogger(__name__)

THUMB = QSize(128, 72)
LARGE_THUMB = QSize(224, 126)
LIST_LIMIT = 300  # 한 폴더에서 보여 줄 최대 파일 수 (최신 순)
RECENT_DIRS_MAX = 8
PATH_ROLE = Qt.ItemDataRole.UserRole
SUBTITLE_ROLE = Qt.ItemDataRole.UserRole + 1


class _Loader(QObject):
    listed = Signal(int, object)  # generation, list[(Path, size_bytes, has_srt)]
    item_loaded = Signal(int, object)  # generation, LibraryItem


def reveal_in_explorer(path: Path) -> None:
    subprocess.Popen(["explorer", "/select,", str(path)])  # noqa: S603,S607


def remember_recent_dir(recent: tuple[str, ...], folder: str, limit: int = RECENT_DIRS_MAX) -> tuple[str, ...]:
    """최근 폴더 목록 맨 앞에 folder를 넣는다 (대소문자·구분자만 다른 같은 폴더는 하나로)."""
    key = os.path.normcase(os.path.normpath(folder))
    rest = [d for d in recent if os.path.normcase(os.path.normpath(d)) != key]
    return (folder, *rest)[:limit]


class RecentRecordings(QListWidget):
    count_changed = Signal(int)
    checked_changed = Signal(int)  # 체크된 파일 수
    edit_requested = Signal(object)  # Path
    subtitles_requested = Signal(object)  # list[Path]
    trashed = Signal(object)  # Path — 사용자가 휴지통으로 옮긴 파일

    def __init__(self, palette_tokens: Palette, parent: QWidget | None = None, thumb: QSize = THUMB) -> None:
        super().__init__(parent)
        self.p = palette_tokens
        self.thumb = thumb
        self.setIconSize(thumb)
        self.setSpacing(2)
        self.setUniformItemSizes(True)
        self.setAccessibleName("녹화 목록")
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)
        self.itemActivated.connect(lambda item: self.play(item))
        self.itemChanged.connect(self._on_item_changed)
        self._loader = _Loader(self)
        self._loader.listed.connect(self._on_listed)
        self._loader.item_loaded.connect(self._on_item_loaded)
        self._generation = 0
        self._rows: dict[str, QListWidgetItem] = {}
        self._checked_count = 0
        self._loading = False
        self._placeholder = self._make_placeholder()
        self._audio_placeholder = self._make_placeholder("music")

    def set_palette(self, p: Palette) -> None:
        self.p = p
        self._placeholder = self._make_placeholder()
        self._audio_placeholder = self._make_placeholder("music")

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self.count() == 0:
            painter = QPainter(self.viewport())
            painter.setPen(QColor(self.p.muted))
            text = ("폴더를 읽는 중…" if self._loading else
                    "이 폴더에 영상이 없습니다. F9로 녹화하거나 ⬇ 내려받기로 인터넷 영상을 받아 보세요.")  # fmt: skip
            painter.drawText(self.viewport().rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)

    def _make_placeholder(self, name: str = "film") -> QIcon:
        return QIcon(icons.pixmap(name, self.p.muted, 40, 2.0))

    # ── 불러오기 ──────────────────────────────────────────────────────────
    def refresh(self, directory: Path, ffmpeg: FfmpegPaths | None) -> None:
        """파일 목록을 먼저 보여 주고, 길이·썸네일은 한 개씩 채운다 (네트워크 폴더에서도 바로 고를 수 있게)."""
        self._generation += 1
        generation = self._generation
        self._loading = True
        self.viewport().update()
        loader = self._loader

        def work() -> None:
            try:
                paths = list_recordings(directory, limit=LIST_LIMIT)
                srt = subtitle_names(directory)
                listed = [(p, p.stat().st_size, has_subtitle(p, srt)) for p in paths]
            except OSError:
                log.warning("녹화 목록을 읽지 못했습니다", exc_info=True)
                listed = []
            try:
                loader.listed.emit(generation, listed)
                for path, _size, _srt in listed:
                    if generation != self._generation:
                        return  # 다른 폴더로 바뀌었으면 남은 썸네일은 만들지 않는다
                    try:
                        item = load_item(ffmpeg, path)
                    except OSError:
                        continue
                    loader.item_loaded.emit(generation, item)
            except RuntimeError:
                log.debug("목록을 다 읽기 전에 창이 닫혀 결과를 버립니다")

        threading.Thread(target=work, name="vcam-library", daemon=True).start()

    @Slot(int, object)
    def _on_listed(self, generation: int, listed: list[tuple[Path, int, bool]]) -> None:
        if generation != self._generation:
            return
        self._loading = False
        keep = set(self.checked_keys())
        self.blockSignals(True)
        self.clear()
        self._rows = {}
        for path, size, srt in listed:
            row = QListWidgetItem()
            row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            row.setData(PATH_ROLE, str(path))
            row.setData(SUBTITLE_ROLE, srt)
            row.setCheckState(Qt.CheckState.Checked if str(path) in keep else Qt.CheckState.Unchecked)
            row.setToolTip(str(path))
            row.setIcon(self._audio_placeholder if path.suffix.lower() in AUDIO_SUFFIXES else self._placeholder)
            row.setSizeHint(QSize(0, self.thumb.height() + 12))
            self._set_text(row, path, format_bytes(size))
            self.addItem(row)
            self._rows[str(path)] = row
        self.blockSignals(False)
        self._recount()
        self.count_changed.emit(len(listed))
        self.viewport().update()

    @Slot(int, object)
    def _on_item_loaded(self, generation: int, it: LibraryItem) -> None:
        row = self._rows.get(str(it.path))
        if generation != self._generation or row is None:
            return
        if it.media:
            detail = f"{format_duration(it.media.duration_s)}  ·  {it.media.width}×{it.media.height}  ·  {format_bytes(it.media.size_bytes)}"
        else:
            detail = format_bytes(it.path.stat().st_size) if it.path.exists() else ""
        self.blockSignals(True)
        self._set_text(row, it.path, detail)
        if it.thumbnail:
            row.setIcon(QIcon(QPixmap(str(it.thumbnail))))
        self.blockSignals(False)

    @staticmethod
    def _set_text(row: QListWidgetItem, path: Path, detail: str) -> None:
        mark = "  ·  자막 있음" if row.data(SUBTITLE_ROLE) else ""
        row.setText(f"{path.name}\n{detail}{mark}")
        row.setToolTip("두 번 클릭하면 재생합니다 · 오른쪽 클릭: 폴더에서 보기·편집·자막")

    # ── 선택(체크) ────────────────────────────────────────────────────────
    def _on_item_changed(self, _item: QListWidgetItem) -> None:
        self._recount()

    def _recount(self) -> None:
        self._checked_count = sum(1 for i in range(self.count()) if self.item(i).checkState() == Qt.CheckState.Checked)
        self.checked_changed.emit(self._checked_count)

    @property
    def checked_count(self) -> int:
        return self._checked_count

    def checked_keys(self) -> list[str]:
        return [self.item(i).data(PATH_ROLE) for i in range(self.count())
                if self.item(i).checkState() == Qt.CheckState.Checked]  # fmt: skip

    def checked_paths(self) -> list[Path]:
        return [Path(k) for k in self.checked_keys()]

    def set_all_checked(self, on: bool) -> None:
        state = Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
        self.blockSignals(True)
        for i in range(self.count()):
            self.item(i).setCheckState(state)
        self.blockSignals(False)
        self._recount()

    def check_without_subtitles(self) -> None:
        """아직 자막이 없는 파일만 체크한다."""
        self.blockSignals(True)
        for i in range(self.count()):
            item = self.item(i)
            item.setCheckState(Qt.CheckState.Unchecked if item.data(SUBTITLE_ROLE) else Qt.CheckState.Checked)
        self.blockSignals(False)
        self._recount()

    def target_paths(self) -> list[Path]:
        """체크한 파일들. 체크한 것이 없으면 지금 고른 한 개."""
        checked = self.checked_paths()
        if checked:
            return checked
        path = self.selected_path()
        return [path] if path else []

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space and self.currentItem() is not None:
            item = self.currentItem()
            checked = item.checkState() == Qt.CheckState.Checked
            item.setCheckState(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)
            return
        super().keyPressEvent(event)

    def selected_path(self) -> Path | None:
        item = self.currentItem()
        return Path(item.data(PATH_ROLE)) if item else None

    def play(self, item: QListWidgetItem | None = None) -> bool:
        """Windows 기본 플레이어로 연다. 실패하면 조용히 넘어가지 않고 이유를 알린다."""
        item = item or self.currentItem()
        if item is None:
            return False
        path = Path(item.data(PATH_ROLE))
        try:
            os.startfile(path)  # noqa: S606
        except OSError as exc:
            log.warning("재생 실패: %s (%s)", path.name, exc)
            QMessageBox.warning(
                self, "재생할 수 없습니다",
                f"'{path.name}'을(를) 열지 못했습니다.\n{exc.strerror or exc}\n\n"
                "파일이 옮겨졌거나, MP4를 열 기본 플레이어가 없을 수 있습니다. "
                "탐색기에서 파일을 오른쪽 클릭 → 연결 프로그램에서 플레이어를 골라 주세요.",
            )  # fmt: skip
            return False
        log.info("재생: %s", path.name)
        return True

    def _context_menu(self, pos) -> None:
        item = self.itemAt(pos)
        if item is None:
            return
        path = Path(item.data(PATH_ROLE))
        checked = self.checked_paths()
        menu = QMenu(self)
        menu.addAction(icons.icon("play", self.p.text), "재생", lambda: self.play(item))
        menu.addAction(icons.icon("folder", self.p.text), "폴더에서 보기", lambda: reveal_in_explorer(path))
        menu.addAction(icons.icon("scissors", self.p.text), "편집기에서 열기 (자르기·변환…)", lambda: self.edit_requested.emit(path))
        menu.addAction(icons.icon("subtitles", self.p.text), "이 파일 자막 만들기 (SRT)…", lambda: self.subtitles_requested.emit([path]))
        if len(checked) > 1 or (checked and checked[0] != path):
            menu.addAction(icons.icon("subtitles", self.p.text), f"체크한 {len(checked)}개 자막 한꺼번에 만들기…",
                           lambda: self.subtitles_requested.emit(checked))  # fmt: skip
        menu.addSeparator()
        menu.addAction(icons.icon("trash", self.p.rec), "휴지통으로 이동…", lambda: self.trash(item))
        menu.exec(self.viewport().mapToGlobal(pos))

    def trash(self, item: QListWidgetItem | None = None) -> None:
        item = item or self.currentItem()
        if item is None:
            return
        path = Path(item.data(PATH_ROLE))
        answer = QMessageBox.question(
            self, "휴지통으로 이동", f"'{path.name}' 파일을 휴지통으로 옮길까요?\n휴지통에서 다시 복원할 수 있습니다."
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            send_to_trash(path)
        except TrashError as exc:
            QMessageBox.warning(self, "휴지통으로 이동 실패", str(exc))
            return
        self._rows.pop(str(path), None)
        self.takeItem(self.row(item))
        self._recount()
        self.count_changed.emit(self.count())
        self.trashed.emit(path)


class SelectionBar(QWidget):
    """[☐ 전체 선택] N개 선택 · 자막 없는 것만 · [선택한 N개 자막 만들기]"""

    def __init__(self, recordings: RecentRecordings, palette_tokens: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.list = recordings
        self.p = palette_tokens
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.all_check = QCheckBox("전체 선택")
        self.all_check.setTristate(False)
        self.all_check.setAccessibleName("목록 전체 선택")
        self.all_check.clicked.connect(self._on_all_clicked)
        self.count_label = QLabel()
        self.count_label.setProperty("role", "muted")
        self.no_srt_btn = QToolButton()
        self.no_srt_btn.setText("자막 없는 것만")
        self.no_srt_btn.setToolTip("아직 자막(.srt)이 없는 파일만 체크합니다")
        self.no_srt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.no_srt_btn.clicked.connect(recordings.check_without_subtitles)
        self.play_btn = QPushButton("재생")
        self.play_btn.setToolTip("목록에서 고른 파일을 재생합니다 (파일을 두 번 클릭해도 됩니다)")
        self.play_btn.setAccessibleName("고른 파일 재생")
        self.play_btn.clicked.connect(lambda: recordings.play())
        recordings.currentItemChanged.connect(lambda cur, _prev: self.play_btn.setEnabled(cur is not None))
        self.play_btn.setEnabled(False)
        self.subs_btn = QPushButton()
        self.subs_btn.setProperty("role", "primary")
        self.subs_btn.setAccessibleName("체크한 파일 자막 한꺼번에 만들기")
        self.subs_btn.clicked.connect(self._request_subtitles)
        row.addWidget(self.all_check)
        row.addWidget(self.count_label)
        row.addWidget(self.no_srt_btn)
        row.addStretch(1)
        row.addWidget(self.play_btn)
        row.addWidget(self.subs_btn)
        recordings.checked_changed.connect(self._update)
        recordings.count_changed.connect(lambda _n: self._update(recordings.checked_count))
        self.set_palette(palette_tokens)
        self._update(0)

    def set_palette(self, p: Palette) -> None:
        self.p = p
        self.subs_btn.setIcon(icons.icon("subtitles", p.accent_text, disabled_color=p.muted))
        self.play_btn.setIcon(icons.icon("play", p.text, disabled_color=p.muted))

    def _on_all_clicked(self) -> None:
        total = self.list.count()
        self.list.set_all_checked(self.list.checked_count < total)

    def _update(self, n: int) -> None:
        total = self.list.count()
        self.all_check.blockSignals(True)
        self.all_check.setChecked(total > 0 and n == total)
        self.all_check.blockSignals(False)
        self.all_check.setEnabled(total > 0)
        self.no_srt_btn.setEnabled(total > 0)
        self.count_label.setText(f"{n} / {total}개 선택" if total else "")
        self.subs_btn.setText(f"선택한 {n}개 자막 만들기" if n else "자막 만들기")
        self.subs_btn.setEnabled(n > 0)
        self.subs_btn.setToolTip("체크한 영상의 자막(SRT)을 한 번에 만듭니다" if n else "목록에서 자막을 만들 영상을 체크해 주세요")

    def _request_subtitles(self) -> None:
        paths = self.list.checked_paths()
        if paths:
            self.list.subtitles_requested.emit(paths)


class FolderBar(QWidget):
    """목록이 보여 주는 폴더: [📁 경로 ▾] [바꾸기] [⌂ 작업 폴더] [📌 기억]

    경로를 누르면 최근에 본 폴더로 바로 옮길 수 있다. 📌를 켜 두면 다음 실행에도 이 폴더를 연다.
    """

    folder_chosen = Signal(str)
    remember_toggled = Signal(bool)
    home_requested = Signal()

    def __init__(self, palette_tokens: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.p = palette_tokens
        self._folder = ""
        self._home = ""
        self._recent: tuple[str, ...] = ()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.path_btn = QToolButton()
        self.path_btn.setObjectName("folderPath")
        self.path_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.path_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.path_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.path_btn.setAccessibleName("목록 폴더 — 눌러서 최근 폴더로 이동")
        self.path_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.menu = QMenu(self)
        self.menu.aboutToShow.connect(self._fill_menu)
        self.path_btn.setMenu(self.menu)
        self.change_btn = QToolButton()
        self.change_btn.setText("폴더 바꾸기")
        self.change_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.change_btn.setToolTip("목록에 보여 줄 폴더를 고릅니다 (녹화 저장 위치는 바뀌지 않습니다)")
        self.change_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.change_btn.clicked.connect(self.browse)
        self.home_btn = QToolButton()
        self.home_btn.setToolTip("작업 폴더(녹화 저장 위치)로 돌아가기")
        self.home_btn.setAccessibleName("작업 폴더로 돌아가기")
        self.home_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.home_btn.clicked.connect(self.home_requested)
        self.pin_btn = QToolButton()
        self.pin_btn.setCheckable(True)
        self.pin_btn.setText("위치 기억")
        self.pin_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.pin_btn.setAccessibleName("이 폴더 위치 기억")
        self.pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pin_btn.toggled.connect(self._on_pin)
        for b in (self.home_btn, self.pin_btn, self.change_btn):
            b.setIconSize(QSize(18, 18))
        self.path_btn.setIconSize(QSize(18, 18))
        row.addWidget(self.path_btn, 1)
        row.addWidget(self.change_btn)
        row.addWidget(self.home_btn)
        row.addWidget(self.pin_btn)
        self.set_palette(palette_tokens)

    def set_palette(self, p: Palette) -> None:
        self.p = p
        self.path_btn.setIcon(icons.icon("folder", p.text))
        self.change_btn.setIcon(icons.icon("folder_edit", p.text))
        self.home_btn.setIcon(icons.icon("home", p.text, disabled_color=p.muted))
        self._apply_pin_icon()

    def _apply_pin_icon(self) -> None:
        on = self.pin_btn.isChecked()
        self.pin_btn.setIcon(icons.icon("pin_on" if on else "pin", self.p.accent if on else self.p.muted))
        self.pin_btn.setToolTip(
            "이 폴더를 기억합니다 — 다음에 vCAM을 열어도 이 폴더를 보여 줍니다. 누르면 해제" if on
            else "누르면 이 폴더 위치를 기억해, 다음에 vCAM을 열 때도 이 폴더를 보여 줍니다"
        )  # fmt: skip

    @property
    def folder(self) -> str:
        return self._folder

    @property
    def remember(self) -> bool:
        return self.pin_btn.isChecked()

    def set_state(self, folder: str, home: str, remember: bool, recent: tuple[str, ...] = ()) -> None:
        self._folder, self._home, self._recent = folder, home, tuple(recent)
        is_home = os.path.normcase(os.path.normpath(folder)) == os.path.normcase(os.path.normpath(home))
        self.path_btn.setText(("작업 폴더 · " if is_home else "") + folder + "  ▾")
        self.path_btn.setToolTip(f"{folder}\n눌러서 최근에 본 폴더로 바로 이동")
        self.home_btn.setEnabled(not is_home)
        self.pin_btn.blockSignals(True)
        self.pin_btn.setChecked(remember)
        self.pin_btn.blockSignals(False)
        self._apply_pin_icon()

    def _on_pin(self, on: bool) -> None:
        self._apply_pin_icon()
        self.remember_toggled.emit(on)

    def browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "목록에 보여 줄 폴더 선택", self._folder)
        if folder:
            self.folder_chosen.emit(str(Path(folder)))

    def _fill_menu(self) -> None:
        self.menu.clear()
        self.menu.addAction(icons.icon("folder", self.p.text), "탐색기에서 열기", self._open_in_explorer)
        self.menu.addAction(icons.icon("folder_edit", self.p.text), "다른 폴더 고르기…", self.browse)
        self.menu.addAction(icons.icon("home", self.p.text), f"작업 폴더  {self._home}", self.home_requested.emit)
        others = [d for d in self._recent if os.path.normcase(d) != os.path.normcase(self._folder)]
        if others:
            self.menu.addSection("최근에 본 폴더")
            for d in others:
                action = self.menu.addAction(d)
                action.triggered.connect(lambda _=False, d=d: self.folder_chosen.emit(d))

    def _open_in_explorer(self) -> None:
        path = Path(self._folder)
        if path.is_dir():
            os.startfile(path)  # noqa: S606


class RecordingsLibraryDialog(QDialog):
    """목록 폴더의 모든 파일을 큰 썸네일로 보여 주는 창. 메인 창 목록과 같은 동작(재생·편집·자막·휴지통)을 쓴다."""

    edit_requested = Signal(object)  # Path
    subtitles_requested = Signal(object)  # list[Path]
    trashed = Signal(object)  # Path

    def __init__(self, palette_tokens: Palette, directory: Path, ffmpeg: FfmpegPaths | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("녹화 목록 — vCAM")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.p = palette_tokens
        self._directory, self._ffmpeg = directory, ffmpeg
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(8)
        head = QHBoxLayout()
        self.path_label = QLabel()
        self.path_label.setProperty("role", "muted")
        self.count_label = QLabel("0")
        self.count_label.setProperty("role", "badge")
        head.addWidget(self.count_label)
        head.addWidget(self.path_label, 1)
        self.list = RecentRecordings(palette_tokens, self, thumb=LARGE_THUMB)
        self.list.setAccessibleName("전체 녹화 목록")
        self.list.count_changed.connect(lambda n: self.count_label.setText(str(n)))
        self.list.trashed.connect(self.trashed)
        self.list.edit_requested.connect(self.edit_requested)
        self.list.subtitles_requested.connect(self.subtitles_requested)
        self._buttons: list[tuple[QToolButton, str, str]] = []
        for name, tip, slot in (
            ("play", "재생", lambda: self.list.play()),
            ("scissors", "편집기에서 열기", self._edit_selected),
            ("subtitles", "자막(SRT) 만들기 — 체크한 파일, 없으면 고른 파일", self._subtitles_selected),
            ("folder", "폴더에서 보기", self._reveal),
            ("trash", "휴지통으로 이동", lambda: self.list.trash()),
            ("refresh", "새로 고침", self.refresh),
        ):
            b = QToolButton()
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.setIconSize(QSize(20, 20))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(slot)
            head.addWidget(b)
            self._buttons.append((b, name, "rec" if name == "trash" else "text"))
        layout.addLayout(head)
        self.selection = SelectionBar(self.list, palette_tokens, self)
        layout.addWidget(self.selection)
        layout.addWidget(self.list, 1)
        self._apply_icons()
        self.set_source(directory, ffmpeg)

    def _apply_icons(self) -> None:
        for b, name, color in self._buttons:
            b.setIcon(icons.icon(name, getattr(self.p, color)))

    def set_palette(self, p: Palette) -> None:
        self.p = p
        self.list.set_palette(p)
        self.selection.set_palette(p)
        self._apply_icons()

    def set_source(self, directory: Path, ffmpeg: FfmpegPaths | None) -> None:
        self._directory, self._ffmpeg = directory, ffmpeg
        self.path_label.setText(str(directory))
        self.refresh()

    def refresh(self) -> None:
        self.list.refresh(self._directory, self._ffmpeg)

    def _edit_selected(self) -> None:
        path = self.list.selected_path()
        if path is not None:
            self.edit_requested.emit(path)

    def _subtitles_selected(self) -> None:
        paths = self.list.target_paths()
        if paths:
            self.subtitles_requested.emit(paths)

    def _reveal(self) -> None:
        path = self.list.selected_path()
        if path is not None:
            reveal_in_explorer(path)
