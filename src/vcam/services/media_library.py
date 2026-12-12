"""작업 폴더의 최근 녹화·내려받기 목록과 썸네일."""

from __future__ import annotations

import hashlib
import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from vcam.domain.models import MediaInfo
from vcam.encoding.ffmpeg import FfmpegPaths, run
from vcam.encoding.validator import ValidationError, probe_media
from vcam.util.paths import cache_dir

log = logging.getLogger(__name__)

VIDEO_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov"}
AUDIO_SUFFIXES = {".mp3", ".m4a"}  # 인터넷 영상에서 소리만 내려받은 파일
LIBRARY_SUFFIXES = VIDEO_SUFFIXES | AUDIO_SUFFIXES
# 폴더째 자막 만들 때 찾는 파일(FFmpeg가 소리를 읽을 수 있는 흔한 형식)
SUBTITLE_SOURCE_SUFFIXES = LIBRARY_SUFFIXES | {".avi", ".m4v", ".ts", ".wav", ".flac", ".ogg", ".opus"}
FOLDER_SCAN_LIMIT = 1000  # 드라이브 전체를 고른 실수로 끝없이 찾지 않게
_LANG_SRT = re.compile(r"[a-z]{2,3}(?:-[a-z]{2,4})?(?: \(\d+\))?\.srt")  # ko.srt, zh-hans.srt, ko (2).srt


@dataclass(frozen=True)
class LibraryItem:
    path: Path
    media: MediaInfo | None
    thumbnail: Path | None
    modified: float


def list_recordings(directory: Path, limit: int = 30) -> list[Path]:
    if not directory.is_dir():
        return []
    files = [
        p for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in LIBRARY_SUFFIXES and not p.name.startswith(".")
    ]  # fmt: skip
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files[:limit]


def subtitle_names(directory: Path) -> set[str]:
    """폴더 안 자막 파일(.srt) 이름들(소문자). 목록에서 '자막 있음'을 표시할 때 쓴다."""
    try:
        return {p.name.lower() for p in directory.iterdir() if p.suffix.lower() == ".srt"}
    except OSError:
        return set()


def has_subtitle(path: Path, names: set[str]) -> bool:
    """`영상이름.<언어>.srt` (또는 `영상이름.srt`)가 같은 폴더에 있는지."""
    stem = path.stem.lower()
    return any(n == f"{stem}.srt" or (n.startswith(f"{stem}.") and _LANG_SRT.fullmatch(n[len(stem) + 1 :])) for n in names)


def natural_key(path: Path) -> tuple:
    """`2화`가 `14화`보다 먼저 오도록 숫자는 숫자로 비교한다."""
    parts = re.split(r"(\d+)", str(path).lower())
    return tuple((0, int(t), "") if t.isdigit() else (1, 0, t) for t in parts)


@dataclass(frozen=True)
class FolderScan:
    files: tuple[Path, ...]  # 자막을 만들 수 있는 파일 전부(이름 순)
    with_subtitles: frozenset[Path]  # 그중 자막(.srt)이 이미 있는 파일
    truncated: bool  # FOLDER_SCAN_LIMIT에서 찾기를 멈췄다
    root: Path | None = None  # 고른 폴더(하위 폴더 파일을 가려낼 때 쓴다)

    @property
    def without_subtitles(self) -> tuple[Path, ...]:
        return tuple(p for p in self.files if p not in self.with_subtitles)

    def in_subfolders(self) -> tuple[Path, ...]:
        """고른 폴더 바로 아래가 아니라 하위 폴더에 있는 파일."""
        return tuple(p for p in self.files if self.root is not None and p.parent != self.root)

    def select(self, include_subfolders: bool, skip_existing: bool) -> tuple[Path, ...]:
        """체크 상태에 맞는 대상 파일(이름 순)."""
        nested = set(self.in_subfolders())
        return tuple(
            p for p in self.files
            if (include_subfolders or p not in nested) and not (skip_existing and p in self.with_subtitles)
        )  # fmt: skip


def scan_subtitle_sources(folder: Path, recursive: bool = True, limit: int = FOLDER_SCAN_LIMIT) -> FolderScan:
    """폴더(와 하위 폴더) 안의 영상·소리 파일을 찾는다. 숨김 파일과 vCAM 임시 파일(.partial)은 뺀다.
    작업 스레드에서 부른다(네트워크 드라이브는 느릴 수 있다)."""
    found: list[Path] = []
    with_subs: set[Path] = set()
    truncated = False
    pending = [Path(folder)]
    while pending and not truncated:
        directory = pending.pop()
        try:
            entries = sorted(directory.iterdir(), key=natural_key)
        except OSError as exc:
            log.warning("폴더를 읽지 못했습니다: %s (%s)", directory.name, exc)
            continue
        names = {e.name.lower() for e in entries if e.suffix.lower() == ".srt"}
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                is_dir = entry.is_dir()
            except OSError:
                continue
            if is_dir:
                if recursive:
                    pending.append(entry)
            elif entry.suffix.lower() in SUBTITLE_SOURCE_SUFFIXES:
                if len(found) >= limit:
                    truncated = True
                    break
                found.append(entry)
                if has_subtitle(entry, names):
                    with_subs.add(entry)
    found.sort(key=natural_key)
    return FolderScan(tuple(found), frozenset(with_subs), truncated, Path(folder))


def thumbnail_for(ffmpeg: FfmpegPaths, path: Path, media: MediaInfo | None) -> Path | None:
    stat = path.stat()
    key = hashlib.sha1(f"{path}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()[:20]
    thumb = cache_dir() / f"thumb_{key}.jpg"
    if thumb.exists():
        return thumb
    at = min(1.0, (media.duration_s / 2) if media else 0.0)
    try:
        result = run(
            [str(ffmpeg.ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.2f}",
             "-i", str(path), "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", str(thumb)],
            timeout=20,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return None
    return thumb if result.returncode == 0 and thumb.exists() else None


def load_item(ffmpeg: FfmpegPaths | None, path: Path) -> LibraryItem:
    media = thumb = None
    if ffmpeg is not None and path.suffix.lower() not in AUDIO_SUFFIXES:
        try:
            media = probe_media(ffmpeg, path)
        except ValidationError as exc:
            log.info("미디어 정보를 읽지 못함: %s", exc)
        thumb = thumbnail_for(ffmpeg, path, media)
    return LibraryItem(path, media, thumb, path.stat().st_mtime)
