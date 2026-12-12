"""폴더째 자막 만들기: 하위 폴더 포함 여부와 이미 자막이 있는 파일을 뺄지 고르는 작은 창."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QLabel, QVBoxLayout, QWidget

from vcam.services.media_library import FolderScan


class SubtitleFolderDialog(QDialog):
    def __init__(self, scan: FolderScan, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.scan = scan
        self.setWindowTitle("폴더 자막 만들기")
        self.setMinimumWidth(400)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        nested = len(scan.in_subfolders())
        top = len(scan.files) - nested
        existing = len(scan.with_subtitles)
        root = scan.root.name if scan.root is not None and scan.root.name else str(scan.root or "")
        summary = f"'{root}' 폴더에 영상·소리 파일 {top}개"
        if nested:
            summary += f", 하위 폴더에 {nested}개"
        summary += "가 있습니다."
        if existing:
            summary += f"\n그중 {existing}개는 이미 자막(.srt)이 있습니다."
        self.summary = QLabel(summary)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.chk_subfolders = QCheckBox(f"하위 폴더까지 포함 ({nested}개)")
        self.chk_subfolders.setChecked(True)
        self.chk_subfolders.setVisible(nested > 0)
        self.chk_skip = QCheckBox(f"이미 자막이 있는 파일은 빼기 ({existing}개)")
        self.chk_skip.setChecked(True)
        self.chk_skip.setToolTip("빼지 않고 다시 만들어도 기존 자막은 덮어쓰지 않고 '이름 (2).srt'로 저장합니다.")
        self.chk_skip.setVisible(existing > 0)
        for chk in (self.chk_subfolders, self.chk_skip):
            chk.toggled.connect(self._update)
            layout.addWidget(chk)

        self.result_label = QLabel()
        self.result_label.setProperty("role", "value")
        layout.addWidget(self.result_label)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("취소")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self._update()

    def selected(self) -> tuple[Path, ...]:
        return self.scan.select(self.chk_subfolders.isChecked(), self.chk_skip.isChecked())

    def _update(self) -> None:
        count = len(self.selected())
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok.setEnabled(count > 0)
        ok.setText(f"{count}개 자막 만들기" if count else "자막 만들기")
        self.result_label.setText(f"→ {count}개 자막을 만듭니다. (이름 순, 하나씩 차례로)" if count else "→ 새로 만들 파일이 없습니다.")


def choose_subtitle_targets(parent: QWidget | None, scan: FolderScan) -> tuple[Path, ...]:
    """하위 폴더나 이미 자막이 있는 파일이 있으면 창을 띄워 고르게 한다. 둘 다 없으면 묻지 않고 전부. 취소하면 빈 튜플."""
    if not scan.in_subfolders() and not scan.with_subtitles:
        return scan.files
    dialog = SubtitleFolderDialog(scan, parent)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return ()
    return dialog.selected()
