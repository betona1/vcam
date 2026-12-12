"""RecordingController 전 구간: 상태 머신 → 작업 스레드 → FFmpeg → 검증된 MP4."""

from dataclasses import replace

import pytest

from vcam.audio import worker as worker_mod
from vcam.audio.base import AudioError, FakeAudioSource
from vcam.capture.region import list_monitors
from vcam.domain.models import CaptureSource, RecordingProfile, Rect
from vcam.domain.states import Command, RecordingState
from vcam.services.audio_service import AudioService
from vcam.services.profile_service import Settings
from vcam.services.recording_controller import RecordingController

pytestmark = [pytest.mark.integration, pytest.mark.smoke]


def fake_audio():
    return AudioService(lambda kind, _d: FakeAudioSource(channels=2 if kind == "system" else 1))


def make_controller(tmp_path, audio=None, mic=True, probe=None):
    settings = Settings(
        output_dir=str(tmp_path / "out"), countdown_s=1, capture_backend="mss",
        profile=RecordingProfile(fps=30, encoder_preference="x264", system_audio_enabled=True, microphone_enabled=mic),
    )  # fmt: skip
    c = RecordingController(settings, audio=audio or fake_audio(), probe_outputs=probe)
    primary = next(m for m in list_monitors() if m.is_primary)
    rect = Rect(primary.rect.left + 50, primary.rect.top + 50, 400, 300)
    c.set_source(CaptureSource("region", rect, "테스트 영역"))
    assert c.state is RecordingState.READY
    return c


@pytest.fixture
def controller(qtbot, tmp_path, ffmpeg):
    c = make_controller(tmp_path)
    yield c
    c.shutdown()


def test_record_pause_stop_saves_mp4(qtbot, controller, tmp_path):
    states = []
    controller.state_changed.connect(states.append)
    controller.start()
    assert controller.state is RecordingState.COUNTDOWN
    qtbot.waitUntil(lambda: controller.state is RecordingState.RECORDING, timeout=10_000)
    qtbot.wait(1500)
    controller.toggle_pause()
    assert controller.state is RecordingState.PAUSED
    qtbot.wait(1000)
    controller.toggle_pause()
    qtbot.wait(1000)
    with qtbot.waitSignal(controller.recording_saved, timeout=30_000) as saved:
        controller.stop()
    result = saved.args[0]
    assert controller.state is RecordingState.REVIEW
    assert result.path.exists() and result.path.suffix == ".mp4"
    assert (result.media.width, result.media.height) == (400, 300)
    assert 2.0 <= result.media.duration_s <= 3.0, "일시정지 1초는 결과에서 빠져야 한다"
    assert not result.recovered
    assert result.media.audio_codec == "aac", "시스템 소리 + 마이크가 합쳐져야 한다"
    assert abs(result.media.audio_duration_s - result.media.video_duration_s) < 0.1
    assert states[:3] == [RecordingState.COUNTDOWN, RecordingState.RECORDING, RecordingState.PAUSED]
    assert not list((tmp_path / "localappdata" / "vcam" / "sessions").iterdir()), "세션 임시 폴더는 정리돼야 한다"


def test_countdown_can_be_cancelled(qtbot, controller):
    controller.start()
    controller.toggle_start_stop()
    assert controller.state is RecordingState.READY
    qtbot.wait(1500)
    assert controller.state is RecordingState.READY


def test_capture_waits_until_countdown_circle_is_gone(qtbot, controller):
    """2026-12-12: 녹화 시작 직전 화면의 카운트다운 원이 영상 첫 장면에 찍혔다."""
    controller._prepared = object()  # 준비는 끝난 것으로 둔다(시작 시점만 본다)
    controller._fire(Command.START)
    controller._countdown_left = 1
    controller._countdown_cleared = False
    begun = []
    controller._begin_recording = lambda: begun.append(True)
    with qtbot.waitSignal(controller.countdown_tick) as tick:
        controller._on_countdown()
    assert tick.args == [0]
    assert begun == [], "원을 숨기라고 한 바로 그 순간에 캡처를 시작하면 안 된다"
    qtbot.waitUntil(lambda: begun == [True], timeout=2000)
    controller._prepared = None
    controller._fire(Command.CANCEL)


def test_invalid_command_is_ignored_not_crashing(controller):
    controller.toggle_pause()  # READY에서 일시정지는 무시된다
    controller.stop()
    assert controller.state is RecordingState.READY


def test_missing_ffmpeg_reports_korean_error(qtbot, controller, monkeypatch):
    monkeypatch.setattr("vcam.services.recording_controller.find_ffmpeg", lambda _p=None: None)
    with qtbot.waitSignal(controller.error_raised) as err:
        controller.start()
    assert err.args[0].code == "ffmpeg_missing"
    assert "FFmpeg" in err.args[0].message
    assert controller.state is RecordingState.READY


def test_real_system_audio_loopback(qtbot, tmp_path, ffmpeg):
    """실제 WASAPI 루프백(기본 출력 장치)으로 3초 녹화한다. 소리가 없으면 무음 트랙이 들어간다."""
    c = make_controller(tmp_path, audio=AudioService(), mic=False)
    try:
        if c.audio.wait_ready(5):
            pytest.skip("이 PC에서 시스템 소리 장치를 열 수 없습니다")
        c.start()
        qtbot.waitUntil(lambda: c.state is RecordingState.RECORDING, timeout=10_000)
        qtbot.wait(3000)
        with qtbot.waitSignal(c.recording_saved, timeout=30_000) as saved:
            c.stop()
        media = saved.args[0].media
        assert media.audio_codec == "aac"
        assert abs(media.audio_duration_s - media.video_duration_s) < 0.1
    finally:
        c.shutdown()


def test_finalize_exception_does_not_hang_ui(qtbot, controller, monkeypatch):
    """마무리 중 예기치 않은 오류(예: 디스크 가득 참)가 나도 '저장 중'에 멈추지 않는다."""
    errors = []
    controller.error_raised.connect(errors.append)
    controller.start()
    qtbot.waitUntil(lambda: controller.state is RecordingState.RECORDING, timeout=10_000)
    qtbot.wait(800)

    def boom(_duration):
        raise OSError("디스크 가득 참(테스트)")

    monkeypatch.setattr(controller.audio, "end_recording", boom)
    controller.stop()
    qtbot.waitUntil(lambda: controller.state is RecordingState.ERROR, timeout=30_000)
    assert errors and errors[-1].code == "save_failed"


def test_pause_immediately_after_start_is_honored(qtbot, controller):
    controller.start()
    qtbot.waitUntil(lambda: controller.state is RecordingState.RECORDING, timeout=10_000)
    controller.toggle_pause()  # 캡처가 아직 열리는 중일 수 있다
    assert controller.state is RecordingState.PAUSED
    qtbot.wait(1200)
    assert controller._pipeline.metrics().frames_written <= 2, "일시정지 중에는 프레임이 쌓이면 안 된다"
    controller.toggle_pause()
    qtbot.wait(1000)
    with qtbot.waitSignal(controller.recording_saved, timeout=30_000) as saved:
        controller.stop()
    assert 0.6 <= saved.args[0].media.duration_s <= 1.5


def test_shutdown_during_finalize_saves_once(qtbot, controller, tmp_path):
    controller.start()
    qtbot.waitUntil(lambda: controller.state is RecordingState.RECORDING, timeout=10_000)
    qtbot.wait(1000)
    controller.stop()
    assert controller.state is RecordingState.FINALIZING
    controller.shutdown()  # 앱 종료: 저장이 끝나기를 기다려야 하고 두 번 저장하면 안 된다
    files = list((tmp_path / "out").glob("*.mp4"))
    assert len(files) == 1, files
    assert not list((tmp_path / "out").glob(".*vcam-tmp*"))


def test_silent_system_audio_warns_during_recording_and_notes_result(qtbot, tmp_path, ffmpeg):
    """2026-11-09 회귀: 루프백이 소리가 지나가지 않는 장치에 붙어 3개 녹화가 모두 무음이었다.
    녹화 중 몇 초째 디지털 무음이면 사용자에게 알리고, 결과에도 표시한다."""
    silent = AudioService(lambda kind, _d: FakeAudioSource(channels=2, amplitude=0.0))
    c = make_controller(tmp_path, audio=silent, mic=False)
    c._silence.hold_s = 1.0  # 테스트를 짧게: 기본값 5초
    notices, metrics = [], []
    c.notice.connect(notices.append)
    c.metrics_changed.connect(metrics.append)
    try:
        c.start()
        qtbot.waitUntil(lambda: c.state is RecordingState.RECORDING, timeout=10_000)
        qtbot.waitUntil(lambda: any(m.audio_silent for m in metrics), timeout=6_000)
        assert any(n.startswith("시스템 소리가 몇 초째 전혀 잡히지 않습니다") for n in notices)
        assert metrics[0].audio_silent is False, "녹화 시작 직후에는 경고하지 않는다"
        with qtbot.waitSignal(c.recording_saved, timeout=30_000) as saved:
            c.stop()
        result = saved.args[0]
        assert any("소리가 전혀 잡히지 않은 구간" in n for n in result.notes)
        assert result.media.audio_codec == "aac", "무음이어도 트랙은 그대로 저장한다"
    finally:
        c.shutdown()


def test_silent_device_switches_to_the_output_that_is_actually_playing(qtbot, tmp_path, ffmpeg):
    """2026-11-12 회귀: 출력 장치가 4개인 PC에서 vCAM이 무음 장치(광출력)를 녹음하는 동안 소리는 모니터(AAA)로 나가
    10번 넘게 소리 없는 영상이 만들어졌다. 녹음 중인 장치가 무음이고 다른 장치에서 소리가 나면 그 장치로 바꿔 이어서 녹음한다."""
    from vcam.audio.sound_check import OutputLevel

    opened: list[str] = []

    def factory(kind, device_id):
        opened.append(device_id)
        return FakeAudioSource(channels=2, amplitude=0.3 if device_id == "monitor" else 0.0)

    probe_calls = []

    def probe():
        probe_calls.append(1)
        return [
            OutputLevel("optical", "광출력", False, -120.0),
            OutputLevel("monitor", "모니터 스피커", True, -18.0),
        ]

    c = make_controller(tmp_path, audio=AudioService(factory), mic=False, probe=probe)
    c._silence.hold_s = 1.0
    switched, notices = [], []
    c.audio_device_switched.connect(lambda kind, dev: switched.append((kind, dev)))
    c.notice.connect(notices.append)
    try:
        c.start()
        qtbot.waitUntil(lambda: c.state is RecordingState.RECORDING, timeout=10_000)
        qtbot.waitUntil(lambda: bool(switched), timeout=8_000)
        assert switched == [("system", "monitor")]
        assert c.settings.system_audio_device == "monitor"
        assert any("모니터 스피커" in n and "바꿔 녹음" in n for n in notices)
        qtbot.waitUntil(lambda: opened[-1] == "monitor", timeout=3_000)
        qtbot.wait(1500)
        with qtbot.waitSignal(c.recording_saved, timeout=30_000) as saved:
            c.stop()
        result = saved.args[0]
        assert any("모니터 스피커" in n for n in result.notes)
        assert result.media.audio_codec == "aac"
        assert len(probe_calls) == 1, "무음 구간마다 한 번만 찾아본다"
    finally:
        c.shutdown()


def test_audible_system_audio_never_warns(qtbot, controller):
    controller._silence.hold_s = 0.5
    metrics = []
    controller.metrics_changed.connect(metrics.append)
    controller.start()
    qtbot.waitUntil(lambda: controller.state is RecordingState.RECORDING, timeout=10_000)
    qtbot.wait(1500)
    with qtbot.waitSignal(controller.recording_saved, timeout=30_000) as saved:
        controller.stop()
    assert metrics and not any(m.audio_silent for m in metrics)
    assert not any("소리가 전혀 잡히지 않은 구간" in n for n in saved.args[0].notes)


def _static_screen(monkeypatch, moving=False):
    from vcam.capture.base import FakeCaptureBackend
    from vcam.services import recording_controller as rc

    def opener(_pref, rect):
        backend = FakeCaptureBackend(moving=moving)
        backend.open(rect)
        return backend

    monkeypatch.setattr(rc, "open_capture_backend", opener)


def _record_idle(qtbot, tmp_path, monkeypatch, *, moving, amplitude, wait_ms=None):
    _static_screen(monkeypatch, moving=moving)
    audio = AudioService(lambda kind, _d: FakeAudioSource(channels=2, amplitude=amplitude))
    c = make_controller(tmp_path, audio=audio, mic=False)
    c.update_settings(replace(c.settings, auto_stop_idle=True, auto_stop_idle_s=2))
    return c


def test_auto_stop_when_screen_and_sound_are_still(qtbot, tmp_path, ffmpeg, monkeypatch):
    c = _record_idle(qtbot, tmp_path, monkeypatch, moving=False, amplitude=0.0)
    metrics, notices = [], []
    c.metrics_changed.connect(metrics.append)
    c.notice.connect(notices.append)
    try:
        with qtbot.waitSignal(c.recording_saved, timeout=30_000) as saved:
            c.start()  # stop()을 부르지 않아도 스스로 끝나야 한다
        result = saved.args[0]
        assert any("자동으로 녹화를 마쳤습니다" in n for n in result.notes)
        assert any("자동으로 마칩니다" in n for n in notices)
        assert any(m.idle_stop_in_s is not None for m in metrics), "끝나기 전 남은 시간을 보여 준다"
        assert 1.5 <= result.media.duration_s <= 6.0
    finally:
        c.shutdown()


@pytest.mark.parametrize(("moving", "amplitude"), [(True, 0.0), (False, 0.3)], ids=["moving-screen", "audible"])
def test_no_auto_stop_while_anything_changes(qtbot, tmp_path, ffmpeg, monkeypatch, moving, amplitude):
    c = _record_idle(qtbot, tmp_path, monkeypatch, moving=moving, amplitude=amplitude)
    try:
        c.start()
        qtbot.waitUntil(lambda: c.state is RecordingState.RECORDING, timeout=10_000)
        qtbot.wait(4000)
        assert c.state is RecordingState.RECORDING
        with qtbot.waitSignal(c.recording_saved, timeout=30_000) as saved:
            c.stop()
        assert not any("자동으로" in n for n in saved.args[0].notes)
    finally:
        c.shutdown()


def test_auto_stop_off_by_default(qtbot, tmp_path, ffmpeg, monkeypatch):
    _static_screen(monkeypatch)
    c = make_controller(tmp_path, audio=AudioService(lambda k, _d: FakeAudioSource(amplitude=0.0)), mic=False)
    assert c.settings.auto_stop_idle is False
    c.settings = replace(c.settings, auto_stop_idle_s=1)
    try:
        c.start()
        qtbot.waitUntil(lambda: c.state is RecordingState.RECORDING, timeout=10_000)
        qtbot.wait(3000)
        assert c.state is RecordingState.RECORDING
    finally:
        c.shutdown()


class _UnpluggedSource(FakeAudioSource):
    """장치가 사라진 상태(모니터 절전으로 HDMI 소리 장치가 없어짐). `back`을 켜면 다시 열린다."""

    back = False

    def open(self) -> None:
        if not type(self).back:
            raise AudioError("출력 장치가 없습니다")
        super().open()


def test_recording_starts_without_sound_device_and_picks_it_up_when_it_returns(qtbot, tmp_path, ffmpeg, monkeypatch):
    """2026-11-12 회귀: 녹화 전에 소리 장치가 끊겨 '포기' 상태가 되자, 장치가 돌아와도 17분 녹화가 소리 없이 저장됐다.
    장치 없이 시작해도 트랙을 만들어 두고, 녹음 안 됨을 알리며, 장치가 돌아오면 이어서 녹음한다."""
    monkeypatch.setattr(worker_mod, "REOPEN_DELAY_S", 0.01)
    monkeypatch.setattr(worker_mod, "WATCH_INTERVAL_S", 0.2)
    _UnpluggedSource.back = False
    c = make_controller(tmp_path, audio=AudioService(lambda _k, _d: _UnpluggedSource(channels=2)), mic=False)
    notices, metrics = [], []
    c.notice.connect(notices.append)
    c.metrics_changed.connect(metrics.append)
    try:
        c.start()
        qtbot.waitUntil(lambda: c.state is RecordingState.RECORDING, timeout=10_000)
        qtbot.waitUntil(lambda: any(m.audio_missing == ("시스템 소리",) for m in metrics), timeout=5_000)
        assert any("지금은 소리가 녹음되지 않습니다" in n for n in notices)
        qtbot.wait(5500)  # 결과 안내는 5초 이상 끊긴 구간부터
        _UnpluggedSource.back = True
        qtbot.waitUntil(lambda: metrics and metrics[-1].audio_missing == (), timeout=5_000)
        qtbot.wait(1500)
        with qtbot.waitSignal(c.recording_saved, timeout=30_000) as saved:
            c.stop()
        result = saved.args[0]
        assert result.media.audio_codec == "aac", "장치가 돌아온 뒤의 소리는 저장되어야 한다"
        assert any("소리 없이 저장했습니다" in n for n in result.notes), result.notes
    finally:
        c.shutdown()


def test_custom_name_becomes_file_name(qtbot, controller, tmp_path):
    controller.set_custom_name("주간 회의")
    for expected in ("주간 회의.mp4", "주간 회의 (2).mp4"):  # 같은 이름이면 덮어쓰지 않는다
        controller.start()
        qtbot.waitUntil(lambda: controller.state is RecordingState.RECORDING, timeout=10_000)
        qtbot.wait(800)
        with qtbot.waitSignal(controller.recording_saved, timeout=30_000) as saved:
            controller.stop()
        assert saved.args[0].path == tmp_path / "out" / expected
