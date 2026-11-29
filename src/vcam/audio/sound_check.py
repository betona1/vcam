"""녹화 전 소리 확인과 '실제로 소리가 나는 출력 장치' 찾기 (Qt 비의존).

모니터 HDMI 소리처럼 출력 장치가 여럿인 PC에서는 vCAM이 녹음하는 장치와 사용자가 듣는 장치가
어긋나 무음만 녹음되는 일이 잦다(2026-11-12 조사: 모니터 절전 → 장치 무효화 0x88890004 →
다른 장치로 넘어가 그대로 무음 녹음). 그래서

* 녹화 전에 고른 장치로 '띵띵' 소리를 내보내고, 같은 장치의 루프백에 그 소리가 잡히는지 확인한다.
* 모든 출력 장치의 루프백을 동시에 잠깐 들어 보고, 지금 소리가 나는 장치를 찾는다.

모든 함수는 작업 스레드에서 호출한다(COM MTA). GUI 스레드에서 부르면 안 된다.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

import numpy as np

from vcam.audio.base import SAMPLE_RATE

log = logging.getLogger(__name__)

CHIME_CAPTURED_DB = -45.0  # 띵 소리를 내보낸 장치의 루프백 최고 음량이 이보다 크면 '잡혔다'
ACTIVE_OUTPUT_DB = -60.0  # 이보다 큰 소리가 들어오는 출력 장치는 '지금 소리가 나는 장치'
SILENT_DB = -120.0  # 완전 무음(0)을 dB로 나타낼 때 쓰는 값


@dataclass(frozen=True)
class OutputLevel:
    id: str
    name: str
    is_default: bool
    peak_db: float | None  # None = 이 장치는 열지 못함
    error: str = ""

    @property
    def active(self) -> bool:
        return self.peak_db is not None and self.peak_db > ACTIVE_OUTPUT_DB


@dataclass(frozen=True)
class ChimeResult:
    device_id: str
    device_name: str
    peak_db: float | None
    error: str = ""

    @property
    def captured(self) -> bool:
        return self.peak_db is not None and self.peak_db > CHIME_CAPTURED_DB


def make_chime(samplerate: int = SAMPLE_RATE, channels: int = 2) -> np.ndarray:
    """'띵띵' 두 음(높아지는 두 음). 시작·끝을 부드럽게 해 딸깍 소리가 나지 않게 한다. 모양 (frames, channels)."""
    parts = []
    for freq, length in ((880.0, 0.16), (1318.5, 0.26)):
        n = int(samplerate * length)
        t = np.arange(n) / samplerate
        envelope = np.minimum(1.0, t / 0.008) * np.exp(-t * 7.0)
        tone = np.sin(2 * np.pi * freq * t) + 0.25 * np.sin(2 * np.pi * freq * 2 * t)
        parts.append(0.32 * envelope * tone)
        parts.append(np.zeros(int(samplerate * 0.07)))
    mono = np.concatenate(parts).astype(np.float32)
    return np.repeat(mono[:, None], channels, axis=1)


def peak_db(block: np.ndarray | None) -> float:
    if block is None or block.size == 0:
        return SILENT_DB
    peak = float(np.max(np.abs(block)))
    return float(20.0 * np.log10(peak)) if peak > 1e-6 else SILENT_DB


def pick_active(levels: list[OutputLevel], exclude_id: str = "") -> OutputLevel | None:
    """지금 소리가 나는 출력 장치 가운데 가장 큰 것. exclude_id(지금 녹음 중인 장치)는 뺀다."""
    candidates = [lv for lv in levels if lv.active and lv.id != exclude_id]
    return max(candidates, key=lambda lv: lv.peak_db or SILENT_DB, default=None)


# ── Windows(WASAPI) ───────────────────────────────────────────────────────────


def _speaker(sc, device_id: str):
    from vcam.audio.wasapi_backend import _safe_default

    speaker = sc.get_speaker(device_id) if device_id else _safe_default(sc.default_speaker)
    if speaker is None:
        raise RuntimeError("출력 장치가 없습니다")
    return speaker


def _record_loopback(
    sc, speaker_id: str, seconds: float, ready: threading.Event | None = None
) -> np.ndarray:
    from vcam.audio.wasapi_backend import com_init_mta

    com_init_mta()
    mic = sc.get_microphone(speaker_id, include_loopback=True)
    with mic.recorder(samplerate=SAMPLE_RATE, channels=2) as rec:
        if ready is not None:
            ready.set()
        return np.asarray(rec.record(numframes=int(SAMPLE_RATE * seconds)), dtype=np.float32)


def probe_output_levels(seconds: float = 0.7) -> list[OutputLevel]:
    """모든 출력 장치의 루프백을 동시에 seconds초 들어 최고 음량을 잰다."""
    from vcam.audio.wasapi_backend import _safe_default, _soundcard, com_init_mta

    sc = _soundcard()
    com_init_mta()
    default = _safe_default(sc.default_speaker)
    speakers = list(sc.all_speakers())
    results: dict[str, OutputLevel] = {}

    def listen(spk) -> None:
        is_default = default is not None and spk.id == default.id
        try:
            data = _record_loopback(sc, spk.id, seconds)
            results[spk.id] = OutputLevel(spk.id, spk.name, is_default, peak_db(data))
        except Exception as exc:  # noqa: BLE001 - 장치마다 COM 오류가 다양하다. 그 장치만 '열지 못함'으로 표시
            results[spk.id] = OutputLevel(spk.id, spk.name, is_default, None, str(exc))

    threads = [
        threading.Thread(target=listen, args=(s,), name="vcam-output-probe", daemon=True)
        for s in speakers
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=seconds + 5.0)
    levels = [results[s.id] for s in speakers if s.id in results]
    log.info("출력 장치 소리 확인: %s", ", ".join(
        f"{lv.name}={'열지 못함' if lv.peak_db is None else f'{lv.peak_db:.0f}dB'}" for lv in levels))  # fmt: skip
    return levels


def play_chime(device_id: str) -> ChimeResult:
    """device_id(빈 문자열 = 기본 장치)로 '띵띵'을 내보내고, 그 장치의 루프백에 잡히는지 확인한다."""
    from vcam.audio.wasapi_backend import _soundcard, com_init_mta

    name = ""
    try:
        sc = _soundcard()
        com_init_mta()
        speaker = _speaker(sc, device_id)
        name = speaker.name
        chime = make_chime()
        box: dict = {}
        ready = threading.Event()

        def capture() -> None:
            try:
                box["data"] = _record_loopback(
                    sc, speaker.id, len(chime) / SAMPLE_RATE + 0.5, ready
                )
            except Exception as exc:  # noqa: BLE001
                box["error"] = exc
                ready.set()

        t = threading.Thread(target=capture, name="vcam-chime-capture", daemon=True)
        t.start()
        ready.wait(3.0)
        speaker.play(chime, samplerate=SAMPLE_RATE, channels=2)
        t.join(timeout=5.0)
        if "error" in box:
            raise box["error"]
        result = ChimeResult(speaker.id, name, peak_db(box.get("data")))
    except Exception as exc:  # noqa: BLE001 - 사용자에게 원인을 보여 준다
        log.warning("띵 소리 확인 실패 (%s): %s", name or device_id or "기본 장치", exc)
        return ChimeResult(device_id, name, None, str(exc))
    log.info(
        "띵 소리 확인: %s, 루프백 최고 %.0fdB (%s)",
        name,
        result.peak_db,
        "잡힘" if result.captured else "안 잡힘",
    )
    return result
