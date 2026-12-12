"""녹화 목록: 체크박스로 여러 파일을 골라 자막을 한꺼번에 만들고, 목록 폴더를 바꾸고 기억한다."""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from vcam.services.media_library import has_subtitle, subtitle_names
from vcam.services.profile_service import ProfileService, Settings
from vcam.ui import main_window as mw
from vcam.ui.theme import apply_theme
from vcam.ui.widgets.recent_recordings import (
    RecentRecordings,
    SelectionBar,
    remember_recent_dir,
)


@pytest.fixture
def palette(qapp):
    return apply_theme(qapp, "light")


def _fill(lst: RecentRecordings, paths, srt=()):
    lst._generation += 1
    lst._on_listed(lst._generation, [(Path(p), 1000, Path(p).name in srt) for p in paths])


def test_check_select_all_and_targets(qtbot, palette):
    lst = RecentRecordings(palette)
    qtbot.addWidget(lst)
    bar = SelectionBar(lst, palette)
    qtbot.addWidget(bar)
    _fill(lst, ["C:/v/a.mp4", "C:/v/b.mp4", "C:/v/c.mp4"])
    assert lst.checked_paths() == [] and not bar.subs_btn.isEnabled()
    lst.item(1).setCheckState(Qt.CheckState.Checked)
    assert lst.checked_paths() == [Path("C:/v/b.mp4")]
    assert bar.subs_btn.isEnabled() and "1개" in bar.subs_btn.text()
    bar.all_check.click()
    assert len(lst.checked_paths()) == 3 and bar.all_check.isChecked() and "3개" in bar.subs_btn.text()
    bar.all_check.click()
    assert lst.checked_paths() == []
    lst.setCurrentRow(2)
    assert lst.target_paths() == [Path("C:/v/c.mp4")], "체크가 없으면 고른 한 개"


def test_batch_button_emits_all_checked(qtbot, palette):
    lst = RecentRecordings(palette)
    qtbot.addWidget(lst)
    bar = SelectionBar(lst, palette)
    qtbot.addWidget(bar)
    _fill(lst, [f"C:/v/{i}.mp4" for i in range(20)])
    got = []
    lst.subtitles_requested.connect(got.append)
    lst.set_all_checked(True)
    bar.subs_btn.click()
    assert len(got) == 1 and len(got[0]) == 20


def test_checks_survive_refresh_and_only_without_subtitles(qtbot, palette):
    lst = RecentRecordings(palette)
    qtbot.addWidget(lst)
    _fill(lst, ["C:/v/a.mp4", "C:/v/b.mp4"], srt={"a.mp4"})
    assert "자막 있음" in lst.item(0).text() and "자막 있음" not in lst.item(1).text()
    lst.check_without_subtitles()
    assert lst.checked_paths() == [Path("C:/v/b.mp4")]
    _fill(lst, ["C:/v/new.mp4", "C:/v/a.mp4", "C:/v/b.mp4"])
    assert lst.checked_paths() == [Path("C:/v/b.mp4")], "새로 고쳐도 체크는 유지"


def test_space_toggles_check(qtbot, palette):
    lst = RecentRecordings(palette)
    qtbot.addWidget(lst)
    _fill(lst, ["C:/v/a.mp4"])
    lst.setCurrentRow(0)
    qtbot.keyClick(lst, Qt.Key.Key_Space)
    assert lst.checked_count == 1
    qtbot.keyClick(lst, Qt.Key.Key_Space)
    assert lst.checked_count == 0


def test_has_subtitle_matches_language_tags_only(tmp_path):
    for name in ("lec.ko.srt", "talk.srt", "x.b.ko.srt", "y.zh-hans (2).srt"):
        (tmp_path / name).write_text("")
    names = subtitle_names(tmp_path)
    assert has_subtitle(tmp_path / "lec.mp4", names)
    assert has_subtitle(tmp_path / "talk.mkv", names)
    assert has_subtitle(tmp_path / "y.mp4", names)
    assert not has_subtitle(tmp_path / "x.mp4", names), "x.b.mp4의 자막을 x.mp4의 것으로 보지 않는다"
    assert not has_subtitle(tmp_path / "other.mp4", names)


def test_remember_recent_dir_dedupes_and_limits():
    recent = remember_recent_dir((r"C:\A", r"D:\B"), r"c:\a\\")
    assert recent[0] == r"c:\a\\" and len(recent) == 2
    assert len(remember_recent_dir(tuple(f"C:/{i}" for i in range(20)), "Z:/")) == 8


@pytest.fixture
def make_window(qtbot, qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(mw.MainWindow, "_startup_checks", lambda self: None, raising=False)
    windows = []

    def make(settings: Settings, store: ProfileService):
        w = mw.MainWindow(store, settings, apply_theme(qapp, "light"))
        qtbot.addWidget(w)
        windows.append(w)
        return w

    yield make
    for w in windows:
        w.controller.shutdown()


def test_folder_change_and_remember_persist(make_window, tmp_path):
    out, other, third = tmp_path / "out", tmp_path / "lectures", tmp_path / "third"
    for d in (out, other, third):
        d.mkdir()
    store = ProfileService(tmp_path / "settings.json")
    w = make_window(Settings(output_dir=str(out)), store)
    assert w.library_dir == out and not w.folder_bar.home_btn.isEnabled()

    w.set_library_dir(other)
    assert w.library_dir == other and w.settings.output_dir == str(out), "녹화 저장 위치는 그대로"
    assert w.folder_bar.home_btn.isEnabled() and w.settings.library_recent_dirs[0] == str(other)
    assert not store.load().library_remember, "기억하지 않으면 다음 실행은 작업 폴더"

    w.folder_bar.pin_btn.click()
    saved = store.load()
    assert saved.library_remember and saved.library_dir == str(other)
    w.set_library_dir(third)
    assert store.load().library_dir == str(third), "기억 중에 폴더를 바꾸면 바꾼 폴더를 기억"

    w2 = make_window(store.load(), store)
    assert w2.library_dir == third and w2.folder_bar.pin_btn.isChecked()

    w2.folder_bar.pin_btn.click()
    w3 = make_window(store.load(), store)
    assert w3.library_dir == out


def test_viewing_work_folder_follows_output_dir_change(make_window, tmp_path):
    from dataclasses import replace

    out, new_out = tmp_path / "out", tmp_path / "out2"
    out.mkdir()
    new_out.mkdir()
    w = make_window(Settings(output_dir=str(out)), ProfileService(tmp_path / "settings.json"))
    w._save_settings(replace(w.settings, output_dir=str(new_out)))
    assert w.library_dir == new_out


def test_play_button_plays_selected_file(qtbot, palette, monkeypatch):
    """2026-12-12: 목록에서 한 번 눌러도 아무 반응이 없었다(재생은 두 번 클릭만). 재생 버튼을 둔다."""
    from vcam.ui.widgets import recent_recordings as rr

    opened = []
    monkeypatch.setattr(rr.os, "startfile", lambda p: opened.append(Path(p)), raising=False)
    lst = RecentRecordings(palette)
    qtbot.addWidget(lst)
    bar = SelectionBar(lst, palette)
    qtbot.addWidget(bar)
    _fill(lst, ["C:/v/a.mp4", "C:/v/b.mp4"])
    assert not bar.play_btn.isEnabled()
    lst.setCurrentRow(1)
    assert bar.play_btn.isEnabled()
    bar.play_btn.click()
    assert opened == [Path("C:/v/b.mp4")]
    assert "두 번 클릭" in lst.item(0).toolTip()


def test_play_failure_is_reported_not_silent(qtbot, palette, monkeypatch):
    from vcam.ui.widgets import recent_recordings as rr

    def fail(_p):
        raise OSError(2, "지정된 파일을 찾을 수 없습니다")

    warned = []
    monkeypatch.setattr(rr.os, "startfile", fail, raising=False)
    monkeypatch.setattr(rr.QMessageBox, "warning", lambda *a, **_k: warned.append(a[1]))
    lst = RecentRecordings(palette)
    qtbot.addWidget(lst)
    _fill(lst, ["C:/v/a.mp4"])
    assert lst.play(lst.item(0)) is False
    assert warned == ["재생할 수 없습니다"]
