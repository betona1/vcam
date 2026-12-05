"""폴더를 골라 그 안(하위 폴더 포함)의 영상 자막을 한꺼번에 만든다."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox

from vcam.services.media_library import FolderScan, scan_subtitle_sources
from vcam.ui import main_window as mw


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return path


def test_scan_finds_media_recursively_in_episode_order(tmp_path):
    ep2 = touch(tmp_path / "시리즈 2화.mp4")
    ep14 = touch(tmp_path / "시리즈 14화.mkv")
    nested = touch(tmp_path / "시즌2" / "1화.webm")
    audio = touch(tmp_path / "강의.m4a")
    for junk in ("메모.txt", ".숨김.mp4", "작업.partial", "시리즈 2화.ko.srt"):
        touch(tmp_path / junk)
    scan = scan_subtitle_sources(tmp_path)
    order = list(scan.files)
    assert order.index(ep2) < order.index(ep14), "2화가 14화보다 먼저"
    assert set(scan.files) == {ep2, ep14, nested, audio}
    assert scan.with_subtitles == {ep2}
    assert scan.without_subtitles == tuple(p for p in scan.files if p != ep2)
    assert not scan.truncated


def test_scan_can_stay_in_top_folder_and_stops_at_limit(tmp_path):
    for i in range(5):
        touch(tmp_path / f"{i}.mp4")
    touch(tmp_path / "sub" / "x.mp4")
    assert len(scan_subtitle_sources(tmp_path, recursive=False).files) == 5
    limited = scan_subtitle_sources(tmp_path, limit=3)
    assert len(limited.files) == 3 and limited.truncated


def test_missing_folder_gives_empty_result(tmp_path):
    assert scan_subtitle_sources(tmp_path / "없음").files == ()


@pytest.mark.parametrize(("pick", "expected"), [(0, "missing"), (1, "all"), (2, "none")])
def test_choose_targets_when_some_have_subtitles(qtbot, monkeypatch, tmp_path, pick, expected):
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    scan = FolderScan((a, b), frozenset({a}), False)

    def fake_exec(box):
        ordered = [btn for btn in box.buttons() if box.buttonRole(btn) == QMessageBox.ButtonRole.AcceptRole]
        ordered += [btn for btn in box.buttons() if box.buttonRole(btn) == QMessageBox.ButtonRole.RejectRole]
        ordered[pick].click()
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    result = mw.choose_subtitle_targets(None, scan)
    assert result == {"missing": (b,), "all": (a, b), "none": ()}[expected]


def test_no_question_when_nothing_has_subtitles(tmp_path, monkeypatch):
    monkeypatch.setattr(QMessageBox, "exec", lambda _box: pytest.fail("묻지 않아야 한다"))
    scan = FolderScan((tmp_path / "a.mp4",), frozenset(), False)
    assert mw.choose_subtitle_targets(None, scan) == scan.files
