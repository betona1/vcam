"""폴더를 골라 그 안(하위 폴더 포함)의 영상 자막을 한꺼번에 만든다."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog

from vcam.services.media_library import FolderScan, scan_subtitle_sources
from vcam.ui import subtitle_folder_dialog as sfd
from vcam.ui.subtitle_dialog import format_took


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
    assert scan.in_subfolders() == (nested,)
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


@pytest.fixture
def scan(tmp_path):
    done, todo, deep_done, deep_todo = (tmp_path / "a.mp4", tmp_path / "b.mp4",
                                        tmp_path / "s" / "c.mp4", tmp_path / "s" / "d.mp4")  # fmt: skip
    return FolderScan((done, todo, deep_done, deep_todo), frozenset({done, deep_done}), False, tmp_path)


@pytest.mark.parametrize(
    ("subfolders", "skip", "expected"),
    [(True, True, ("b", "d")), (False, True, ("b",)), (True, False, ("a", "b", "c", "d")), (False, False, ("a", "b"))],
)
def test_dialog_checkboxes_pick_files(qtbot, scan, subfolders, skip, expected):
    dialog = sfd.SubtitleFolderDialog(scan)
    qtbot.addWidget(dialog)
    assert dialog.chk_subfolders.isChecked() and dialog.chk_skip.isChecked(), "기본: 하위 폴더 포함 + 이미 한 것 빼기"
    dialog.chk_subfolders.setChecked(subfolders)
    dialog.chk_skip.setChecked(skip)
    assert tuple(p.stem for p in dialog.selected()) == expected
    assert f"{len(expected)}개" in dialog.result_label.text()


def test_ok_disabled_when_nothing_left(qtbot, tmp_path):
    a = tmp_path / "a.mp4"
    dialog = sfd.SubtitleFolderDialog(FolderScan((a,), frozenset({a}), False, tmp_path))
    qtbot.addWidget(dialog)
    assert not dialog.buttons.button(dialog.buttons.StandardButton.Ok).isEnabled()
    assert dialog.chk_subfolders.isHidden(), "하위 폴더에 파일이 없으면 묻지 않는다"


def test_choose_targets(monkeypatch, scan, tmp_path):
    monkeypatch.setattr(sfd.SubtitleFolderDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    assert [p.stem for p in sfd.choose_subtitle_targets(None, scan)] == ["b", "d"]
    monkeypatch.setattr(sfd.SubtitleFolderDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    assert sfd.choose_subtitle_targets(None, scan) == ()
    monkeypatch.setattr(sfd.SubtitleFolderDialog, "exec", lambda self: pytest.fail("묻지 않아야 한다"))
    plain = FolderScan((tmp_path / "x.mp4",), frozenset(), False, tmp_path)
    assert sfd.choose_subtitle_targets(None, plain) == plain.files


def test_format_took():
    assert (format_took(42), format_took(185), format_took(3720)) == ("42초", "3분 05초", "1시간 02분")
