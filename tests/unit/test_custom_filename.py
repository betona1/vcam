"""녹화 전에 파일 이름을 직접 정한다. 비워 두면 기존 파일명 템플릿을 쓴다."""

from datetime import datetime

import pytest

from vcam.services.profile_service import ProfileService, Settings
from vcam.services.recording_controller import RecordingController
from vcam.ui import main_window as mw
from vcam.ui.theme import apply_theme

NOW = datetime(2026, 11, 30, 14, 5, 9)


@pytest.fixture
def controller(qtbot, tmp_path):
    c = RecordingController(Settings(output_dir=str(tmp_path / "out")), probe_outputs=None)
    yield c
    c.shutdown()


def test_empty_name_uses_template(controller):
    assert controller.output_stem(NOW) == "vcam_2026-11-30_14-05-09"
    controller.set_custom_name("   ")
    assert controller.output_stem(NOW) == "vcam_2026-11-30_14-05-09"


def test_custom_name_is_used_and_sanitized(controller):
    controller.set_custom_name("  주간 회의: 3/4분기?  ")
    assert controller.output_stem(NOW) == "주간 회의_ 3_4분기_"
    controller.set_custom_name("CON")
    assert controller.output_stem(NOW) == "_CON", "Windows 예약 이름은 피한다"


@pytest.fixture
def window(qtbot, qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(mw.MainWindow, "_startup_checks", lambda self: None, raising=False)
    w = mw.MainWindow(ProfileService(tmp_path / "settings.json"), Settings(output_dir=str(tmp_path / "out")),
                      apply_theme(qapp, "light"))  # fmt: skip
    qtbot.addWidget(w)
    yield w
    w.controller.shutdown()


def test_name_field_feeds_controller(window):
    window.name_edit.setText("강의 1강")
    assert window.controller.custom_name == "강의 1강"
    window.name_edit.clear()
    assert window.controller.custom_name == ""
