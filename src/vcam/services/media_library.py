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
