"""녹화 전 소리 확인 엔진과 녹화 중 장치 바꾸기.

2026-11-12 회귀: 출력 장치가 4개(모니터 HDMI 3개 + 광출력)인 PC에서 모니터 절전·수동 선택 때문에 vCAM이
소리가 나지 않는 장치를 녹음해 10번 넘게 소리 없는 영상이 만들어졌다.
"""

import time

import numpy as np

from vcam.audio.base import SAMPLE_RATE, FakeAudioSource
from vcam.audio.sound_check import (
    ACTIVE_OUTPUT_DB,
    CHIME_CAPTURED_DB,
    SILENT_DB,
    ChimeResult,
    OutputLevel,
    make_chime,
    peak_db,
    pick_active,
)
from vcam.audio.worker import AudioWorker, WorkerStatus
from vcam.services.audio_service import AudioService


def test_chime_is_short_stereo_and_audible_without_clipping():
    chime = make_chime()
    assert chime.ndim == 2 and chime.shape[1] == 2
    assert 0.3 < len(chime) / SAMPLE_RATE < 1.0
    assert -20.0 < peak_db(chime) < -3.0
    assert abs(chime[0, 0]) < 0.01 and abs(chime[-1, 0]) < 0.01, "딸깍 소리가 나지 않게 시작과 끝은 조용해야 한다"


def test_peak_db_of_digital_silence_is_floor():
    assert peak_db(np.zeros((480, 2), np.float32)) == SILENT_DB
    assert peak_db(None) == SILENT_DB
    assert isinstance(peak_db(np.full((10, 2), 0.5, np.float32)), float)


def test_pick_active_prefers_loudest_other_device():
    levels = [
        OutputLevel("optical", "광출력", False, SILENT_DB),
        OutputLevel("aaa", "AAA", True, -40.0),
        OutputLevel("lg", "LG", False, -25.0),
        OutputLevel("broken", "열 수 없음", False, None, "E_FAIL"),
    ]
    assert pick_active(levels).id == "lg"
    assert pick_active(levels, exclude_id="lg").id == "aaa"
    assert pick_active([OutputLevel("x", "x", False, ACTIVE_OUTPUT_DB - 1)]) is None


def test_chime_result_captured_threshold():
    assert ChimeResult("a", "A", CHIME_CAPTURED_DB + 1).captured
    assert not ChimeResult("a", "A", SILENT_DB).captured
    assert not ChimeResult("a", "A", None, "재생 실패").captured


def test_worker_retarget_keeps_running_and_opens_new_device():
    opened: list[str] = []
    target = {"id": "optical"}

    def factory_for(device_id):
        def make():
            opened.append(device_id)
            src = FakeAudioSource(channels=2)
            src.device_name = device_id
            return src

        return make

    worker = AudioWorker("system", factory_for(target["id"]))
    worker.start()
    try:
        assert worker.wait_opened(2.0)
        worker.retarget(factory_for("monitor"))
        deadline = time.monotonic() + 3.0
        while worker.device_name != "monitor" and time.monotonic() < deadline:
            time.sleep(0.02)
        assert worker.device_name == "monitor"
        assert worker.status is WorkerStatus.OK
        assert opened == ["optical", "monitor"]
    finally:
        worker.stop()


def test_audio_service_switch_device_is_not_undone_by_configure():
    opened: list[str] = []

    def factory(kind, device_id):
        opened.append(device_id)
        return FakeAudioSource(channels=2)

    from vcam.services.audio_service import AudioConfig

    svc = AudioService(factory)
    try:
        svc.configure(AudioConfig(system_device="optical"))
        assert svc.worker("system").wait_opened(2.0)
        worker = svc.worker("system")
        assert svc.switch_device("system", "monitor")
        deadline = time.monotonic() + 3.0
        while opened[-1] != "monitor" and time.monotonic() < deadline:
            time.sleep(0.02)
        assert opened[-1] == "monitor"
        svc.configure(AudioConfig(system_device="monitor"))  # 설정에 저장한 뒤 다시 적용해도 스레드를 새로 만들지 않는다
        assert svc.worker("system") is worker
    finally:
        svc.shutdown()
