"""2026-11-12 회귀: '소리 없음' 경고음이 시스템 소리 녹음에 다시 잡혀 8초마다 경고음 → 소리 감지 → 무음 → 경고음이
되풀이됐다. 경고음이 영상에 녹음되고, 소리가 계속 난다고 보아 30초 자동 종료도 일어나지 않았다.
무음 경고는 소리를 내지 않고 녹화 바를 펼쳐 알린다."""

import pytest

from vcam.domain.models import RecordingMetrics
from vcam.services.profile_service import ProfileService, Settings
from vcam.ui import main_window as mw
from vcam.ui.theme import apply_theme


@pytest.fixture
def window(qtbot, qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(mw.MainWindow, "_startup_checks", lambda self: None, raising=False)
    settings = Settings(output_dir=str(tmp_path / "out"))
    w = mw.MainWindow(ProfileService(tmp_path / "settings.json"), settings, apply_theme(qapp, "light"))
    qtbot.addWidget(w)
    yield w
    w.controller.shutdown()


def test_silence_warning_never_beeps(window, monkeypatch):
    beeps = []
    monkeypatch.setattr(mw, "_alert_beep", lambda: beeps.append(1))
    revealed = []
    monkeypatch.setattr(window.bar, "reveal", lambda ms=6000: revealed.append(ms))
    for _ in range(3):
        window._on_metrics(RecordingMetrics(elapsed_ns=10**9, audio_silent=True))
        window._on_metrics(RecordingMetrics(elapsed_ns=10**9, audio_silent=False))
    assert beeps == [], "경고음은 시스템 소리 녹음에 다시 잡혀 되먹임을 만든다"
    assert len(revealed) == 3, "무음 경고마다 녹화 바를 펼쳐 알린다"


def test_auto_stop_countdown_reveals_bar_once(window, monkeypatch):
    revealed = []
    monkeypatch.setattr(window.bar, "reveal", lambda ms=6000: revealed.append(ms))
    for left in (10.0, 9.0, 8.0):
        window._on_metrics(RecordingMetrics(elapsed_ns=10**9, idle_stop_in_s=left))
    assert len(revealed) == 1 and revealed[0] >= 10_000
