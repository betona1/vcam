"""사이트 로그인 창: QtWebEngine으로 실제로 만들어지는지, 담기·닫을 때 쿠키 저장과 신호 (네트워크 없이 about:blank)."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("PySide6.QtWebEngineWidgets")

from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402

from vcam.download import site_login  # noqa: E402
from vcam.download.site_login import Cookie  # noqa: E402
from vcam.ui import site_login_dialog as sld  # noqa: E402
from vcam.ui.theme import apply_theme  # noqa: E402

NOTE = "https://www.rednote.com/search_result/65dec82c0000000003035ec4?xsec_token=T"
NOTE_DL = "https://www.xiaohongshu.com/explore/65dec82c0000000003035ec4?xsec_token=T"


def make(qtbot, qapp):
    d = sld.SiteLoginDialog(site_login.XIAOHONGSHU, apply_theme(qapp, "dark"), "about:blank")
    qtbot.addWidget(d)
    return d


def test_basket_and_buttons(qtbot, qapp, monkeypatch):
    d = make(qtbot, qapp)
    assert not d.logged_in and "로그인 전" in d.lbl_status.text()
    assert not d.btn_this.isEnabled() and d.btn_done.text() == "로그인 저장하고 닫기"
    d._on_login_state(True)
    assert d.logged_in and "로그인됨" in d.lbl_status.text()
    d._on_login_state(None)  # 페이지 준비 전 응답은 무시
    assert d.logged_in
    monkeypatch.setattr(d.view, "url", lambda: QUrl(NOTE))
    d._update_buttons()
    assert d.btn_this.isEnabled() and not d.btn_page.isEnabled()
    d.add_current()
    d.add_current()  # 같은 영상은 한 번만
    assert d.basket == [NOTE_DL] and d.btn_done.text() == "담은 1개 받기"
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.StandardButton.Yes)
    other = NOTE.replace("65dec82c", "65dec82d")
    d._on_page_notes(json.dumps([{"url": NOTE, "video": True}, {"url": other, "video": True}, {"url": "x", "video": False}]))
    assert "2개" in asked[0]  # 사진 게시물은 빼고 묻는다
    assert d.basket == [NOTE_DL, NOTE_DL.replace("65dec82c", "65dec82d")]


def test_close_saves_login_from_cookie_db_then_emits(qtbot, qapp, monkeypatch):
    d = make(qtbot, qapp)
    cookies = [Cookie(".rednote.com", "/", "web_session", "s", http_only=True), Cookie(".google.com", "/", "NID", "x")]
    monkeypatch.setattr(sld, "read_cookies", lambda db: cookies)
    d._add([NOTE])
    with qtbot.waitSignal(d.session_finished, timeout=10000) as sig:
        d.close()
    assert sig.args == [True, [NOTE_DL]]
    text = site_login.cookie_file(site_login.XIAOHONGSHU).read_text(encoding="utf-8")
    assert "web_session" in text and "NID" not in text
    assert site_login.has_login(site_login.XIAOHONGSHU)


def test_close_without_login_clears_old_login(qtbot, qapp, monkeypatch):
    site_login.save_login(site_login.XIAOHONGSHU, [Cookie(".xiaohongshu.com", "/", "web_session", "old")])
    d = make(qtbot, qapp)
    monkeypatch.setattr(sld, "read_cookies", lambda db: [Cookie(".xiaohongshu.com", "/", "a1", "v")])
    with qtbot.waitSignal(d.session_finished, timeout=10000) as sig:
        d.close()
    assert sig.args == [False, []] and not site_login.has_login(site_login.XIAOHONGSHU)
