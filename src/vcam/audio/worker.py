"""오디오 소스 하나를 읽는 스레드. 녹화 전에는 음량 미터만, 녹화 중에는 PCM 기록까지 한다.

장치가 분리되면 1초 간격으로 몇 번 다시 열어 보고, 그래도 안 되면 FAILED로 알린 뒤 장치가 돌아오는지
WATCH_INTERVAL_S마다 한 번씩만 확인한다(바쁜 무한 재시도가 아니라 느린 감시). 모니터 HDMI 소리처럼
모니터 절전·입력 전환에 잠깐 사라졌다 돌아오는 장치를, 녹화 도중이라도 다시 이어서 녹음하기 위해서다. 기본 장치를 따르는 소스가
Windows 기본 장치 변경(AudioDeviceChanged)을 알리면 장애로 세지 않고 즉시 새 장치를 연다.
다시 여는 동안 빠진 구간은 AlignedPcmWriter가 무음으로 메운다.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from enum import StrEnum

from vcam.audio.base import AudioDeviceChanged, AudioError, AudioKind, AudioSource
from vcam.audio.meter import LevelMeter
from vcam.audio.track_writer import AlignedPcmWriter

log = logging.getLogger(__name__)

MAX_REOPEN_ATTEMPTS = 5
REOPEN_DELAY_S = 1.0
WATCH_INTERVAL_S = 5.0
STABLE_RESET_S = 30.0

SourceFactory = Callable[[], AudioSource]


class WorkerStatus(StrEnum):
    STARTING = "starting"
    OK = "ok"
    RECONNECTING = "reconnecting"
    FAILED = "failed"
    STOPPED = "stopped"


class AudioWorker:
    def __init__(self, kind: AudioKind, factory: SourceFactory) -> None:
        self.kind = kind
        self._factory = factory
        self.meter = LevelMeter()
        self._lock = threading.Lock()
        self._sink: AlignedPcmWriter | None = None
        self._stop = threading.Event()
        self._status = WorkerStatus.STARTING
        self._error = ""
        self.muted = False
        self.device_name = ""
        self.device_changes = 0  # 기본 장치를 따라 다시 연 횟수(진단·테스트용)
        self.device_id = ""  # 지금 열린 장치의 실제 ID(기본 장치를 따를 때도 그 장치의 ID)
        self._retarget = False
        self.samplerate = 0
        self.channels = 0
        self._opened = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"vcam-audio-{kind}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def wait_opened(self, timeout: float) -> bool:
        """장치가 열리거나 최종 실패할 때까지 기다린다. 열렸으면 True."""
        self._opened.wait(timeout)
        return self._status is WorkerStatus.OK

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        self._thread.join(timeout=timeout)

    @property
    def status(self) -> WorkerStatus:
        return self._status

    @property
    def error(self) -> str:
        return self._error

    def retarget(self, factory: SourceFactory) -> None:
        """다른 장치로 바꿔 연다. 녹화 중이어도 기록기는 그대로 붙어 있고, 바꾸는 사이 빈 구간은 무음으로 채운다."""
        with self._lock:
            self._factory = factory
            self._retarget = True

    def attach(self, sink: AlignedPcmWriter) -> None:
        with self._lock:
            self._sink = sink

    def detach(self) -> AlignedPcmWriter | None:
        with self._lock:
            sink, self._sink = self._sink, None
            return sink

    def _run(self) -> None:
        try:
            self._run_inner()
        except Exception as exc:  # noqa: BLE001 - 스레드 최상위
            log.exception("%s 오디오 스레드 예외", self.kind)
            self._error = str(exc)
            self.detach()
            self.meter.reset()
            self._status = WorkerStatus.FAILED
            self._opened.set()

    def _run_inner(self) -> None:
        attempts = 0
        while not self._stop.is_set():
            with self._lock:
                source = self._factory()
                self._retarget = False
            # 형식은 장치를 열기 전에도 정해져 있다: 장치가 없는 채 녹화를 시작해도 트랙을 만들어 둘 수 있다
            self.samplerate, self.channels = source.samplerate, source.channels
            try:
                source.open()
            except AudioError as exc:
                attempts += 1
                self._error = str(exc)
                if attempts >= MAX_REOPEN_ATTEMPTS:
                    if self._status is not WorkerStatus.FAILED:
                        log.error("%s 오디오 장치를 열 수 없습니다. %.0f초마다 다시 확인합니다: %s", self.kind, WATCH_INTERVAL_S, exc)
                    self._status = WorkerStatus.FAILED
                    self._opened.set()
                    self._stop.wait(WATCH_INTERVAL_S)
                    continue
                self._status = WorkerStatus.RECONNECTING
                self._stop.wait(REOPEN_DELAY_S)
                continue
            if self._status is WorkerStatus.FAILED:
                log.info("%s 오디오 장치가 돌아와 다시 열었습니다", self.kind)
                attempts = 0
            self.device_name = source.device_name
            self.device_id = getattr(source, "opened_id", "")
            self.samplerate, self.channels = source.samplerate, source.channels
            self._status = WorkerStatus.OK
            self._error = ""
            self._opened.set()
            opened_at = time.monotonic()
            try:
                self._pump(source)
            except AudioDeviceChanged as exc:
                # 장애가 아니다: 상태는 OK로 둔 채 곧바로 새 기본 장치를 연다. 열기에 실패하면 위의 재시도 경로를 탄다.
                log.info("%s 오디오 장치 변경, 다시 엽니다: %s", self.kind, exc)
                self.meter.reset()
                self.device_changes += 1
            except AudioError as exc:
                # 한동안 잘 동작했다면 새 장애로 보고 횟수를 초기화한다. 계속 실패하는 장치는 여전히 포기한다.
                if time.monotonic() - opened_at >= STABLE_RESET_S:
                    attempts = 0
                attempts += 1
                self._error = str(exc)
                log.warning("%s 오디오 장치 오류(%d/%d): %s", self.kind, attempts, MAX_REOPEN_ATTEMPTS, exc)
                self.meter.reset()
                if attempts >= MAX_REOPEN_ATTEMPTS:
                    log.error("%s 오디오 장치를 사용할 수 없습니다. %.0f초마다 다시 확인합니다", self.kind, WATCH_INTERVAL_S)
                    self._status = WorkerStatus.FAILED
                    self._stop.wait(WATCH_INTERVAL_S)
                else:
                    self._status = WorkerStatus.RECONNECTING
                    self._stop.wait(REOPEN_DELAY_S)
            finally:
                source.close()
        self._status = WorkerStatus.STOPPED

    def _pump(self, source: AudioSource) -> None:
        while not self._stop.is_set():
            if self._retarget:
                raise AudioDeviceChanged("다른 장치로 바꿉니다")
            block = source.read()
            if self.muted:
                block = block * 0.0
            self.meter.update(block)
            with self._lock:
                sink = self._sink
            if sink is not None:
                try:
                    sink.write(block)
                except OSError as exc:  # 디스크 가득 참 등: 이 트랙만 포기하고 녹화는 계속
                    log.error("%s 소리 기록 실패, 이 트랙은 무음으로 남습니다: %s", self.kind, exc)
                    self.detach()
                    self._error = f"소리를 기록하지 못했습니다: {exc}"
                    self._status = WorkerStatus.FAILED
