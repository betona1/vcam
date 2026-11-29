"""메인 화면의 '영역 표시' 토글: 바탕화면의 녹화 영역 테두리를 숨기고/보이고 설정에 저장한다."""

import pytest

from vcam.domain.models import CaptureSource, Rect
from vcam.services.profile_service import ProfileService, Settings
from vcam.ui import main_window as mw
from vcam.ui.theme import apply_theme


@pytest.fixture
def window(qtbot, qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(mw.MainWindow, "_startup_checks", lambda self: None, raising=False)
    store = ProfileService(tmp_path / "settings.json")
    w = mw.MainWindow(store, Settings(output_dir=str(tmp_path)), apply_theme(qapp, "light"))
    qtbot.addWidget(w)
    yield w, store
    w.guide.hide()
    w.controller.shutdown()


def test_toggle_hides_and_shows_region_frame(window):
    w, store = window
    w.controller.set_source(CaptureSource("region", Rect(100, 100, 640, 360), "선택 영역"))
    w._source_changed()
    w._show_guide(w.controller.source.rect)
    assert w.guide_btn.isVisibleTo(w) and w.guide_btn.isChecked() and w.guide.isVisible()
    assert w.guide_btn.text() == "영역 표시"

    w.guide_btn.click()  # 숨기기
    assert not w.guide.isVisible() and not w.act_guide.isChecked()
    assert w.guide_btn.text() == "영역 숨김" and store.load().show_guide_frame is False

    w.act_guide.trigger()  # 메뉴·Ctrl+G로 다시 보이기 → 버튼도 따라온다
    assert w.guide.isVisible() and w.guide_btn.isChecked() and store.load().show_guide_frame is True


def test_toggle_only_for_region_mode(window):
    w, _store = window
    w.controller.set_source(CaptureSource("display", Rect(0, 0, 1920, 1080), "모니터 1"))
    w._source_changed()
    assert not w.guide_btn.isVisibleTo(w)
