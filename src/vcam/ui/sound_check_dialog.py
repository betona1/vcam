"""녹화 전 소리 확인: '띵띵' 소리를 내보내고 들리는지 묻는다. 안 들리면 다음 장치로 넘겨 다시 들려준다.

출력 장치가 여럿(모니터 HDMI·광출력·헤드셋 …)인 PC에서 vCAM이 엉뚱한 장치를 녹음해 소리 없는 영상이
만들어지는 일을 녹화 전에 막는다. 장치 열기·재생·루프백 확인은 모두 작업 스레드에서 한다(GUI 스레드 보호).
"""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vcam.audio.sound_check import ChimeResult, OutputLevel
from vcam.ui.tokens import Palette

log = logging.getLogger(__name__)


class _Bridge(QObject):
    levels = Signal(object)  # list[OutputLevel] | str(오류)
    chime = Signal(object)  # ChimeResult


def _level_text(lv: OutputLevel) -> str:
    if lv.peak_db is None:
        return "열 수 없음"
    return "● 지금 소리 남" if lv.active else "조용함"


class SoundCheckDialog(QDialog):
    """exec()가 Accepted면 chosen_device_id(빈 문자열 = Windows 기본 장치 따르기)와 ask_again을 읽는다."""

    def __init__(self, saved_device_id: str, palette_tokens: Palette, parent: QWidget | None = None,
                 probe=None, play=None) -> None:  # fmt: skip
        super().__init__(parent)
        if probe is None or play is None:
            from vcam.audio.sound_check import play_chime, probe_output_levels

            probe, play = probe or probe_output_levels, play or play_chime
        self._probe, self._play = probe, play
        self.p = palette_tokens
        self.setWindowTitle("녹화 전 소리 확인")
        self.setMinimumWidth(520)
        self._saved = saved_device_id
        self._levels: list[OutputLevel] = []
        self._current = ""  # 지금 띵 소리를 보낸 장치 ID
        self._busy = False
        self.chosen_device_id = saved_device_id
        self.ask_again = True

        self._bridge = _Bridge(self)
        self._bridge.levels.connect(self._on_levels)
        self._bridge.chime.connect(self._on_chime)

        self.title = QLabel("소리 장치를 확인하는 중입니다…")
        self.title.setStyleSheet("font-size: 13pt; font-weight: 700;")
        self.title.setWordWrap(True)
        self.detail = QLabel("잠시 뒤 '띵띵' 소리가 납니다. 스피커나 헤드셋 소리를 켜 두세요.")
        self.detail.setWordWrap(True)
        self.capture_label = QLabel()
        self.capture_label.setWordWrap(True)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["출력 장치", "지금 상태"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAccessibleName("출력 장치 목록")
        self.tree.setMinimumHeight(140)
        self.tree.itemDoubleClicked.connect(
            lambda item, _c: self._play_on(item.data(0, Qt.ItemDataRole.UserRole))
        )
        hint = QLabel(
            "소리가 들리는 장치를 고르고 [▶ 들어 보기]를 누르세요. '● 지금 소리 남'은 실제로 소리가 나오고 있는 장치입니다."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {self.p.muted};")

        self.replay_btn = QPushButton("▶ 들어 보기")
        self.replay_btn.setAccessibleName("고른 장치로 띵 소리 다시 듣기")
        self.replay_btn.clicked.connect(self._replay_selected)
        self.recheck_btn = QPushButton("장치 다시 찾기")
        self.recheck_btn.clicked.connect(self._start_probe)
        tools = QHBoxLayout()
        tools.addWidget(self.replay_btn)
        tools.addWidget(self.recheck_btn)
        tools.addStretch(1)

        self.ask_check = QCheckBox("녹화할 때마다 소리 확인")
        self.ask_check.setChecked(True)
        self.ask_check.setToolTip(
            "끄면 바로 녹화합니다. 메인 창의 시스템 소리 장치는 그대로 쓰입니다."
        )

        self.no_btn = QPushButton("아니요, 안 들려요")
        self.no_btn.setAccessibleName("안 들려요. 다음 장치로 띵 소리 보내기")
        self.no_btn.clicked.connect(self._next_device)
        self.yes_btn = QPushButton("예, 들려요 · 녹화 시작")
        self.yes_btn.setDefault(True)
        self.yes_btn.clicked.connect(self._accept_current)
        cancel_btn = QPushButton("취소")
        cancel_btn.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addWidget(self.ask_check)
        buttons.addStretch(1)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(self.no_btn)
        buttons.addWidget(self.yes_btn)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.addWidget(self.title)
        layout.addWidget(self.detail)
        layout.addWidget(self.capture_label)
        layout.addWidget(self.tree)
        layout.addWidget(hint)
        layout.addLayout(tools)
        layout.addLayout(buttons)
        self._start_probe()

    # ── 작업 스레드 ──────────────────────────────────────────────────────────
    def _run(self, fn, signal) -> None:
        def work() -> None:
            try:
                signal.emit(fn())
            except Exception as exc:  # noqa: BLE001 - 사용자에게 원인을 보여 준다
                log.warning("소리 확인 실패", exc_info=True)
                signal.emit(str(exc))

        self._set_busy(True)
        threading.Thread(target=work, name="vcam-sound-check", daemon=True).start()

    def _start_probe(self) -> None:
        if self._busy:
            return
        self._run(self._probe, self._bridge.levels)

    def _play_on(self, device_id: str | None) -> None:
        if device_id is None or self._busy:
            return
        self._current = device_id
        self._select(device_id)
        self.title.setText("띵띵 소리를 내보내는 중…")
        self._run(lambda: self._play(device_id), self._bridge.chime)

    # ── 결과 ─────────────────────────────────────────────────────────────────
    @Slot(object)
    def _on_levels(self, result: object) -> None:
        self._set_busy(False)
        if isinstance(result, str) or not result:
            self.title.setText("소리 장치를 찾지 못했습니다")
            self.detail.setText(f"출력 장치 목록을 읽지 못했습니다. {result if isinstance(result, str) else ''}\n"
                                "소리 없이 녹화하려면 [예]를, 장치를 연결한 뒤 다시 하려면 [장치 다시 찾기]를 누르세요.")  # fmt: skip
            return
        self._levels = list(result)
        self.tree.clear()
        for lv in self._levels:
            name = f"{lv.name}  (Windows 기본)" if lv.is_default else lv.name
            item = QTreeWidgetItem([name, _level_text(lv)])
            item.setData(0, Qt.ItemDataRole.UserRole, lv.id)
            item.setToolTip(0, lv.name)
            if lv.error:
                item.setToolTip(1, lv.error)
            if lv.active:
                item.setForeground(1, self.palette().brush(self.palette().ColorRole.Link))
            self.tree.addTopLevelItem(item)
        self.tree.resizeColumnToContents(1)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, self.tree.header().ResizeMode.Stretch)
        if not self._current:
            self._play_on(self._initial_device())

    def _initial_device(self) -> str:
        ids = [lv.id for lv in self._levels]
        if self._saved in ids:
            return self._saved
        default = next((lv for lv in self._levels if lv.is_default), None)
        return default.id if default else ids[0]

    @Slot(object)
    def _on_chime(self, result: object) -> None:
        self._set_busy(False)
        if isinstance(result, str):
            result = ChimeResult(self._current, "", None, result)
        name = result.device_name or self._name(self._current)
        self.title.setText("띵띵 소리가 들렸나요?")
        self.detail.setText(
            f"방금 '{name}'(으)로 소리를 내보냈습니다.\n들렸다면 [예]를 누르세요. 이 장치의 소리를 녹음합니다."
        )
        if result.error:
            self.capture_label.setText(f"⚠ 이 장치로 소리를 내보내지 못했습니다: {result.error}")
            self.capture_label.setStyleSheet(f"color: {self.p.warn}; font-weight: 600;")
        elif result.captured:
            self.capture_label.setText("✓ vCAM이 이 장치의 소리를 녹음할 수 있습니다.")
            self.capture_label.setStyleSheet(f"color: {self.p.ok}; font-weight: 600;")
        else:
            self.capture_label.setText(
                "⚠ 소리를 내보냈지만 이 장치에서 녹음되지 않았습니다. 다른 장치를 골라 보세요."
            )
            self.capture_label.setStyleSheet(f"color: {self.p.warn}; font-weight: 600;")

    # ── 버튼 ─────────────────────────────────────────────────────────────────
    def _next_device(self) -> None:
        """안 들린다: 목록의 다음 장치로 띵 소리를 보낸다. 지금 소리가 나는 장치를 먼저 시도한다."""
        if not self._levels:
            return
        ids = [lv.id for lv in self._levels]
        active = [lv.id for lv in self._levels if lv.active and lv.id != self._current]
        if active:
            self._play_on(active[0])
            return
        i = ids.index(self._current) if self._current in ids else -1
        self._play_on(ids[(i + 1) % len(ids)])

    def _replay_selected(self) -> None:
        item = self.tree.currentItem()
        self._play_on(item.data(0, Qt.ItemDataRole.UserRole) if item else self._current)

    def _accept_current(self) -> None:
        item = self.tree.currentItem()
        device = item.data(0, Qt.ItemDataRole.UserRole) if item else self._current
        default = next((lv for lv in self._levels if lv.is_default), None)
        if not device:
            self.chosen_device_id = self._saved  # 장치 목록을 못 읽었다: 설정을 그대로 둔다
        elif default is not None and device == default.id:
            # 들린 장치가 Windows 기본 장치면 '기본 장치 따르기'로 저장한다: 모니터 절전으로 장치가 잠시 사라졌다
            # 돌아와도 vCAM이 따라간다(고정 ID로 두면 그 사이 다른 장치에 머물러 무음만 녹음할 수 있다).
            self.chosen_device_id = ""
        else:
            self.chosen_device_id = device
        self.ask_again = self.ask_check.isChecked()
        self.accept()

    # ── 도우미 ───────────────────────────────────────────────────────────────
    def _name(self, device_id: str) -> str:
        return next((lv.name for lv in self._levels if lv.id == device_id), "기본 장치")

    def _select(self, device_id: str) -> None:
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if item.data(0, Qt.ItemDataRole.UserRole) == device_id:
                self.tree.setCurrentItem(item)
                return

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for b in (self.replay_btn, self.recheck_btn, self.no_btn, self.yes_btn):
            b.setEnabled(not busy)
        self.tree.setEnabled(not busy)
