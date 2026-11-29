"""녹화 전 소리 확인 창: 띵 소리 → 들리나요? → 안 들리면 다음 장치 → 들리는 장치를 저장."""

import pytest

from vcam.audio.sound_check import ChimeResult, OutputLevel
from vcam.ui.sound_check_dialog import SoundCheckDialog
from vcam.ui.tokens import DARK

LEVELS = [
    OutputLevel("aaa", "AAA(모니터)", True, -55.0),
    OutputLevel("lg", "LG ULTRAWIDE", False, -120.0),
    OutputLevel("optical", "Realtek Digital Output", False, -120.0),
]


@pytest.fixture
def played():
    return []


def make_dialog(qtbot, saved, played, levels=LEVELS):
    def play(device_id):
        played.append(device_id)
        return ChimeResult(device_id, next(lv.name for lv in levels if lv.id == device_id), -18.0)

    dlg = SoundCheckDialog(saved, DARK, probe=lambda: list(levels), play=play)
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: bool(played) and dlg.yes_btn.isEnabled(), timeout=3000)
    return dlg


def test_plays_chime_on_saved_device_first_and_accepts_it(qtbot, played):
    dlg = make_dialog(qtbot, "optical", played)
    assert played == ["optical"]
    assert "들렸나요" in dlg.title.text()
    assert "Realtek" in dlg.detail.text()
    assert dlg.capture_label.text().startswith("✓")
    dlg.yes_btn.click()
    assert dlg.result() == SoundCheckDialog.DialogCode.Accepted
    assert dlg.chosen_device_id == "optical"


def test_not_heard_moves_to_device_that_is_playing_and_saves_it(qtbot, played):
    """광출력이 저장돼 있지만 실제 소리는 AAA(모니터)에서 난다: '안 들려요'를 누르면 소리 나는 장치부터 들려준다."""
    dlg = make_dialog(qtbot, "optical", played)
    dlg.no_btn.click()
    qtbot.waitUntil(lambda: len(played) == 2 and dlg.yes_btn.isEnabled(), timeout=3000)
    assert played[-1] == "aaa"
    dlg.yes_btn.click()
    assert dlg.chosen_device_id == "", "들린 장치가 Windows 기본이면 '기본 장치 따르기'로 저장한다(모니터 절전 대비)"


def test_heard_non_default_device_is_saved_as_fixed(qtbot, played):
    dlg = make_dialog(qtbot, "aaa", played)
    dlg.no_btn.click()
    qtbot.waitUntil(lambda: len(played) == 2 and dlg.yes_btn.isEnabled(), timeout=3000)
    assert played[-1] == "lg"
    dlg.yes_btn.click()
    assert dlg.chosen_device_id == "lg"


def test_follow_default_is_kept_when_default_device_is_heard(qtbot, played):
    dlg = make_dialog(qtbot, "", played)
    assert played == ["aaa"], "기본 장치 따르기면 Windows 기본 장치로 들려준다"
    dlg.yes_btn.click()
    assert dlg.chosen_device_id == "", "모니터 절전 뒤에도 따라가도록 '기본 장치 따르기'를 유지한다"


def test_cycles_through_devices_when_nothing_is_playing(qtbot, played):
    quiet = [OutputLevel(lv.id, lv.name, lv.is_default, -120.0) for lv in LEVELS]
    dlg = make_dialog(qtbot, "aaa", played, quiet)
    for expected in ("lg", "optical", "aaa"):
        dlg.no_btn.click()
        qtbot.waitUntil(lambda e=expected: played[-1] == e and dlg.yes_btn.isEnabled(), timeout=3000)


def test_uncaptured_chime_warns(qtbot):
    dlg = SoundCheckDialog("lg", DARK, probe=lambda: list(LEVELS), play=lambda d: ChimeResult(d, "LG", -120.0))
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: "들렸나요" in dlg.title.text(), timeout=3000)
    assert dlg.capture_label.text().startswith("⚠")


def test_turning_off_ask_again(qtbot, played):
    dlg = make_dialog(qtbot, "aaa", played)
    dlg.ask_check.setChecked(False)
    dlg.yes_btn.click()
    assert dlg.ask_again is False
