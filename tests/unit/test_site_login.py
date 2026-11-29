"""샤오홍슈 등 로그인 필요 사이트: 주소 판별, 쿠키 파일 저장·삭제, 오류 안내."""

from __future__ import annotations

import pytest

from vcam.download import engine, site_login
from vcam.download.site_login import XIAOHONGSHU, Cookie

NOTE_ID = "65dec82c0000000003035ec4"


@pytest.fixture(autouse=True)
def isolated_appdata(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


def test_site_for_url():
    assert site_login.site_for_url(f"https://www.xiaohongshu.com/explore/{NOTE_ID}") is XIAOHONGSHU
    assert site_login.site_for_url("http://xhslink.com/a/AbC") is XIAOHONGSHU
    assert site_login.site_for_url(f"https://www.rednote.com/explore/{NOTE_ID}") is XIAOHONGSHU
    assert site_login.site_for_url("https://www.youtube.com/watch?v=x") is None
    assert site_login.site_for_url("https://notxiaohongshu.com/explore/x") is None
    assert site_login.site_for_url("주소 아님") is None


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        (f"https://www.xiaohongshu.com/explore/{NOTE_ID}?xsec_token=T", "note"),
        (f"https://www.xiaohongshu.com/discovery/item/{NOTE_ID}", "note"),
        (f"https://www.xiaohongshu.com/search_result/{NOTE_ID}?xsec_token=T&xsec_source=", "note"),
        ("https://www.xiaohongshu.com/search_result?keyword=%E9%AD%94%E6%88%92", "listing"),
        ("https://www.xiaohongshu.com/explore", "listing"),
        ("https://www.xiaohongshu.com/user/profile/5c31698d0000000007018a31", "listing"),
        ("http://xhslink.com/a/AbC", "short"),
        (f"https://www.rednote.com/explore/{NOTE_ID}?xsec_token=T", "note"),
        ("https://www.rednote.com/search_result?keyword=x", "listing"),
        ("https://www.youtube.com/watch?v=x", "other"),
    ],
)
def test_xhs_url_kind(url, kind):
    assert site_login.xhs_url_kind(url) == kind


def test_note_url_normalized_for_yt_dlp_keeps_token():
    url = f"https://www.xiaohongshu.com/search_result/{NOTE_ID}?xsec_token=AB%3D&xsec_source=pc_search"
    out = site_login.xhs_note_download_url(url)
    assert out == f"https://www.xiaohongshu.com/explore/{NOTE_ID}?xsec_token=AB%3D&xsec_source=pc_search"
    assert site_login.xhs_has_token(out)
    assert not site_login.xhs_has_token(f"https://www.xiaohongshu.com/explore/{NOTE_ID}")
    listing = "https://www.xiaohongshu.com/search_result?keyword=x"
    assert site_login.xhs_note_download_url(listing) == listing
    # 해외 주소(rednote.com)도 yt-dlp가 아는 주소로 바꾼다
    red = f"https://www.rednote.com/search_result/{NOTE_ID}?xsec_token=T"
    assert site_login.xhs_note_download_url(red) == f"https://www.xiaohongshu.com/explore/{NOTE_ID}?xsec_token=T"


def test_save_login_keeps_only_site_cookies_and_yt_dlp_can_read_it():
    cookies = [
        Cookie(".xiaohongshu.com", "/", "web_session", "secret", secure=True, http_only=True, expires=2_000_000_000),
        Cookie("www.xiaohongshu.com", "/", "a1", "v1"),
        Cookie(".rednote.com", "/", "web_session", "red"),
        Cookie(".google.com", "/", "NID", "other-site"),
        Cookie(".evilxiaohongshu.com", "/", "x", "nope"),
    ]
    assert not site_login.has_login(XIAOHONGSHU)
    path = site_login.save_login(XIAOHONGSHU, cookies)
    assert path == site_login.cookie_file(XIAOHONGSHU) and site_login.has_login(XIAOHONGSHU)
    text = path.read_text(encoding="utf-8")
    assert "other-site" not in text and "nope" not in text
    assert text.isascii()  # 시스템 코드 페이지로 읽는 도구도 깨지지 않게
    from yt_dlp.cookies import YoutubeDLCookieJar

    jar = YoutubeDLCookieJar(str(path))
    jar.load()
    got = {(c.domain, c.name): c.value for c in jar}
    assert got == {
        (".xiaohongshu.com", "web_session"): "secret", ("www.xiaohongshu.com", "a1"): "v1",
        (".rednote.com", "web_session"): "red",
    }  # fmt: skip
    assert not list(path.parent.glob(".xiaohongshu-*"))  # 임시 파일이 남지 않는다
    site_login.clear_login(XIAOHONGSHU)
    assert not site_login.has_login(XIAOHONGSHU)
    site_login.clear_login(XIAOHONGSHU)  # 없어도 오류가 나지 않는다


def test_cookie_values_with_tabs_are_skipped():
    text = site_login.to_netscape([Cookie(".xiaohongshu.com", "/", "bad", "a\tb"), Cookie(".xiaohongshu.com", "/", "ok", "1")])
    assert "bad" not in text and "\tok\t1" in text


def test_xhs_errors_explain_login_and_listing():
    note = f"https://www.xiaohongshu.com/explore/{NOTE_ID}"
    msg = engine._friendly_error("ERROR: [XiaoHongShu] x: No video formats found!", note)
    assert msg == engine.XHS_NO_VIDEO_HINT and "로그인" in msg
    listing = "https://www.xiaohongshu.com/search_result?keyword=x"
    assert engine._friendly_error("ERROR: Unsupported URL: " + listing, listing) == engine.XHS_LISTING_HINT
    # 다른 사이트는 기존 안내 그대로
    assert "사진 게시물" in engine._friendly_error("No video formats found", "https://www.instagram.com/p/x")


def test_read_chromium_cookie_db(tmp_path):
    """QtWebEngine(Chromium) 프로필의 Cookies DB에서 로그인 쿠키를 읽는다 (암호화된 값은 건너뜀)."""
    import sqlite3

    db = tmp_path / "Cookies"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE cookies (host_key TEXT, path TEXT, name TEXT, value TEXT, encrypted_value BLOB,"
        " is_secure INT, is_httponly INT, expires_utc INT, is_persistent INT)"
    )
    chrome_2033 = (2_000_000_000 + 11_644_473_600) * 1_000_000
    conn.executemany(
        "INSERT INTO cookies VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (".rednote.com", "/", "web_session", "sess", b"", 1, 1, chrome_2033, 1),
            (".xiaohongshu.com", "/", "a1", "v", b"", 0, 0, 0, 0),
            (".xiaohongshu.com", "/", "enc", "", b"v10xxxx", 0, 0, 0, 0),
        ],
    )
    conn.commit()
    conn.close()
    cookies = site_login.read_chromium_cookies(db)
    by_name = {c.name: c for c in cookies}
    assert set(by_name) == {"web_session", "a1"}
    ws = by_name["web_session"]
    assert ws.domain == ".rednote.com" and ws.http_only and ws.secure and ws.expires == 2_000_000_000
    assert by_name["a1"].expires == 0
    assert site_login.is_logged_in(cookies, XIAOHONGSHU)
    assert not site_login.is_logged_in([by_name["a1"]], XIAOHONGSHU)
    # 로그인 쿠키가 없는 파일은 로그인으로 보지 않는다
    site_login.save_login(XIAOHONGSHU, [by_name["a1"]])
    assert not site_login.has_login(XIAOHONGSHU)
    site_login.save_login(XIAOHONGSHU, cookies)
    assert site_login.has_login(XIAOHONGSHU)
