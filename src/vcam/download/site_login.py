"""로그인이 필요한 영상 사이트(샤오홍슈 등): 주소 판별, 저장한 로그인 쿠키 파일 관리.

vCAM 안의 로그인 창(ui/site_login_dialog.py)에서 사용자가 직접 로그인하면 그 사이트의 쿠키만
%LOCALAPPDATA%\\vcam\\cookies\\<사이트>.txt (Netscape 형식)로 저장하고, 그 사이트 주소를 받을 때만
yt-dlp에 넘긴다. 다른 곳으로 보내지 않는다. Qt에 의존하지 않는 순수 모듈이라 단위 테스트한다.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from vcam.util.paths import app_data_dir

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SiteInfo:
    key: str  # 쿠키 파일 이름
    name: str  # 사용자에게 보이는 이름
    home_url: str  # 로그인 창이 처음 여는 주소
    hosts: tuple[str, ...]  # 이 사이트로 보는 호스트 (하위 도메인 포함)
    cookie_domains: tuple[str, ...]  # 저장할 쿠키의 도메인 (하위 도메인 포함)
    login_required: bool  # 로그인 없이는 영상을 거의 못 받는 사이트
    login_cookie: str = ""  # 로그인하면 생기는 쿠키 이름 (있으면 로그인된 것으로 본다)


XIAOHONGSHU = SiteInfo(
    key="xiaohongshu",
    name="샤오홍슈(小红书)",
    home_url="https://www.xiaohongshu.com/explore",
    # 해외(한국 등) IP에서는 xiaohongshu.com이 같은 서비스의 해외 주소 rednote.com으로 넘어간다 (토큰은 유지).
    hosts=("xiaohongshu.com", "rednote.com", "xhslink.com"),
    cookie_domains=("xiaohongshu.com", "rednote.com"),
    login_required=True,
    login_cookie="web_session",
)
SITES = (XIAOHONGSHU,)

# 주소 종류: note(영상·게시물 하나) | short(공유용 짧은 주소) | listing(검색·탐색·프로필 등 목록) | other
_XHS_NOTE_RE = re.compile(r"^/(?:explore|discovery/item|search_result)/([0-9a-f]{24})/?$")


@dataclass(frozen=True)
class Cookie:
    domain: str
    path: str
    name: str
    value: str
    secure: bool = False
    http_only: bool = False
    expires: int = 0  # 유닉스 초. 0이면 세션 쿠키


def _host(url: str) -> str:
    try:
        return (urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        return ""


def _host_matches(host: str, domain: str) -> bool:
    domain = domain.lstrip(".").lower()
    return host == domain or host.endswith("." + domain)


def site_for_url(url: str) -> SiteInfo | None:
    host = _host(url)
    if not host:
        return None
    return next((s for s in SITES if any(_host_matches(host, h) for h in s.hosts)), None)


def xhs_url_kind(url: str) -> str:
    """샤오홍슈 주소가 받을 수 있는 게시물인지, 검색 결과 같은 목록인지."""
    host = _host(url)
    if _host_matches(host, "xhslink.com"):
        return "short"
    if not (_host_matches(host, "xiaohongshu.com") or _host_matches(host, "rednote.com")):
        return "other"
    return "note" if _XHS_NOTE_RE.match(urlsplit(url).path) else "listing"


def xhs_note_download_url(url: str) -> str:
    """게시물 주소를 yt-dlp가 아는 www.xiaohongshu.com/explore/<id> 형태로 바꾼다. xsec_token은 그대로 둔다.

    검색 결과에서 연 게시물은 /search_result/<id>?xsec_token=… 모양이고, 해외에서는 rednote.com 주소라 yt-dlp가 모른다.
    (yt-dlp가 접속하면 다시 rednote.com으로 넘어가며, 저장한 rednote.com 쿠키가 그대로 쓰인다.)
    """
    parts = urlsplit(url.strip())
    match = _XHS_NOTE_RE.match(parts.path)
    if not match:
        return url
    query = f"?{parts.query}" if parts.query else ""
    return f"https://www.xiaohongshu.com/explore/{match.group(1)}{query}"


def xhs_has_token(url: str) -> bool:
    return bool(parse_qs(urlsplit(url).query).get("xsec_token"))


# ── 쿠키 파일 ───────────────────────────────────────────────────────────────


def cookies_dir() -> Path:
    path = app_data_dir() / "cookies"
    path.mkdir(exist_ok=True)
    return path


def cookie_file(site: SiteInfo) -> Path:
    return cookies_dir() / f"{site.key}.txt"


def has_login(site: SiteInfo) -> bool:
    path = cookie_file(site)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if site.login_cookie:
        return f"\t{site.login_cookie}\t" in text
    return bool(text.strip())


def is_logged_in(cookies: list[Cookie], site: SiteInfo) -> bool:
    return any(c.name == site.login_cookie and c.value for c in site_cookies(cookies, site))


_CHROME_EPOCH_OFFSET_S = 11_644_473_600  # 1601-01-01 → 1970-01-01


def read_chromium_cookies(db_path: Path) -> list[Cookie]:
    """내장 브라우저(QtWebEngine = Chromium) 프로필의 Cookies DB를 읽는다.

    브라우저 프로필이 열려 있는 동안에는 잠겨 있으므로, 로그인 창의 프로필을 닫은 뒤에 부른다.
    QtWebEngine은 Windows에서 쿠키 값을 암호화하지 않고 value 열에 둔다. 암호화된 값은 건너뛴다.
    """
    uri = "file:" + str(db_path).replace("\\", "/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=1.0)
    try:
        rows = conn.execute(
            "SELECT host_key, path, name, value, is_secure, is_httponly, expires_utc, is_persistent FROM cookies"
        ).fetchall()
    finally:
        conn.close()
    cookies = []
    for host, path, name, value, secure, http_only, expires_utc, persistent in rows:
        if not value:
            continue  # 암호화된 값(encrypted_value)만 있는 쿠키
        expires = int(expires_utc) // 1_000_000 - _CHROME_EPOCH_OFFSET_S if persistent and expires_utc else 0
        cookies.append(Cookie(host, path or "/", name, value, bool(secure), bool(http_only), max(0, expires)))
    return cookies


def site_cookies(cookies: list[Cookie], site: SiteInfo) -> list[Cookie]:
    """이 사이트 도메인의 쿠키만 남긴다 (같은 이름·도메인·경로는 마지막 값)."""
    picked: dict[tuple[str, str, str], Cookie] = {}
    for c in cookies:
        host = c.domain.lstrip(".").lower()
        if any(_host_matches(host, d) for d in site.cookie_domains):
            picked[(c.domain.lower(), c.path, c.name)] = c
    return list(picked.values())


def to_netscape(cookies: list[Cookie]) -> str:
    """yt-dlp·curl이 읽는 Netscape cookies.txt 형식."""
    lines = ["# Netscape HTTP Cookie File", "# Saved by the vCAM site login window. Do not share this file.", ""]
    for c in sorted(cookies, key=lambda c: (c.domain, c.path, c.name)):
        if not c.name or any(ch in c.name + c.value + c.domain for ch in "\t\r\n"):
            continue
        domain = c.domain  # 하위 도메인까지 쓰는 쿠키는 '.'으로 시작한다 (Qt·브라우저 공통)
        prefix = "#HttpOnly_" if c.http_only else ""
        lines.append("\t".join([
            prefix + domain, "TRUE" if domain.startswith(".") else "FALSE", c.path or "/",
            "TRUE" if c.secure else "FALSE", str(max(0, int(c.expires))), c.name, c.value,
        ]))  # fmt: skip
    return "\n".join(lines) + "\n"


def save_login(site: SiteInfo, cookies: list[Cookie]) -> Path:
    """사이트 쿠키를 임시 파일에 쓴 뒤 바꿔 넣는다 (yt-dlp가 읽는 도중 반쯤 쓴 파일을 보지 않게)."""
    target = cookie_file(site)
    text = to_netscape(site_cookies(cookies, site))
    fd, tmp = tempfile.mkstemp(prefix=f".{site.key}-", suffix=".txt", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, target)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        raise
    log.info("%s 로그인 쿠키 저장 (%d개)", site.key, text.count("\n") - 3)
    return target


def clear_login(site: SiteInfo) -> None:
    cookie_file(site).unlink(missing_ok=True)
    log.info("%s 로그인 쿠키 삭제", site.key)
