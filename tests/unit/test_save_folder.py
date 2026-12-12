"""녹화 저장 폴더(작업 폴더)가 몰래 바뀌지 않는다.
2026-12-09: 녹화 목록 폴더를 '2번째시그널'로 바꿨는데, 편집기에서 고른 폴더가 작업 폴더를 바꿔 녹화가 엉뚱한 폴더에 저장됐다."""

from pathlib import Path

import pytest

from vcam.domain.states import RecordingState
from vcam.services.profile_service import ProfileService, Settings
from vcam.ui import main_window as mw
from vcam.ui.theme import apply_theme


@pytest.fixture
def window(qtbot, qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(mw.MainWindow, "_startup_checks", lambda self: None, raising=False)
    out = tmp_path / "out"
    out.mkdir()
    w = mw.MainWindow(ProfileService(tmp_path / "settings.json"), Settings(output_dir=str(out)), apply_theme(qapp, "light"))
    qtbot.addWidget(w)
    yield w
    w.controller.shutdown()


@pytest.fixture
def other(tmp_path) -> Path:
    path = tmp_path / "2번째시그널"
    path.mkdir()
    return path


def test_editor_folder_does_not_change_recording_folder(window, tmp_path):
    out = window.settings.output_dir
    window._on_editor_output_dir(str(tmp_path / "편집결과"))
    assert window.settings.output_dir == out
    assert window.settings.editor_output_dir == str(tmp_path / "편집결과")


@pytest.mark.parametrize("answer", [True, False])
def test_choosing_list_folder_asks_to_save_there(window, other, monkeypatch, answer):
    asked = []
    monkeypatch.setattr(mw, "ask_save_here", lambda _p, folder, _cur: asked.append(folder) or answer)
    out = window.settings.output_dir
    window._on_library_folder_chosen(str(other))
    assert window.library_dir == other
    assert asked == [other]
    assert window.settings.output_dir == (str(other) if answer else out)


def test_no_question_when_list_folder_is_save_folder(window, monkeypatch):
    monkeypatch.setattr(mw, "ask_save_here", lambda *_a: pytest.fail("같은 폴더면 묻지 않는다"))
    window._on_library_folder_chosen(window.settings.output_dir)


def test_no_change_while_recording(window, other, monkeypatch):
    out = window.settings.output_dir
    with monkeypatch.context() as m:  # 창을 닫기 전에 되돌린다(닫을 때 '녹화 중 종료' 확인 창이 뜨지 않게)
        m.setattr(mw, "ask_save_here", lambda *_a: pytest.fail("녹화 중에는 묻지 않는다"))
        m.setattr(type(window.controller), "is_busy", property(lambda _self: True))
        window._on_library_folder_chosen(str(other))
    assert window.settings.output_dir == out


def test_countdown_shows_save_location(window):
    window._on_state(RecordingState.COUNTDOWN)
    assert window.settings.output_dir in window.statusBar().currentMessage()


def test_recording_icon_can_be_turned_off(window):
    """2026-12-12: 화면 가운데 위 동그라미(녹화 아이콘)를 아예 안 띄우고 싶다."""
    window.bar_check.setChecked(False)
    assert window.settings.show_recording_bar is False
    window._on_state(RecordingState.RECORDING)
    assert not window.bar.isVisible()
    window._on_state(RecordingState.IDLE)
