"""로그인이 필요한 영상 사이트(샤오홍슈 등)를 vCAM 안에서 여는 작은 브라우저 창.

사용자가 이 창에서 직접 로그인(QR 코드·전화번호)하고, 영상을 열어 '이 영상 담기'를 누르거나 검색 결과에서
'이 페이지 영상 모두 담기'를 누른 뒤 창을 닫으면(또는 '담은 영상 받기'), 그 사이트의 로그인 쿠키만
cookies.txt로 저장하고 담은 주소(xsec_token 포함)를 내려받기 창으로 넘긴다.

쿠키는 QWebEngineCookieStore 신호로 모으지 않는다. 그 신호는 로그인 요청(XHR)이 만든 쿠키(web_session 등)를
빠뜨리기 때문이다. 대신 창을 닫을 때 브라우저 프로필을 해제해 Cookies DB의 잠금을 풀고 DB에서 직접 읽는다.

비밀번호·인증 번호는 vCAM이 읽거나 저장하지 않는다. 사이트 페이지가 직접 처리한다.
QtWebEngine은 무거우므로 이 모듈은 창을 열 때만 import한다.
"""

from __future__ import annotations

import json
import logging
import sqlite3

from PySide6.QtCore import QTimer, QUrl, Signal
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from vcam.download import site_login
from vcam.download.site_login import SiteInfo
from vcam.ui import icons
from vcam.ui.tokens import Palette
from vcam.util.paths import app_data_dir

log = logging.getLogger(__name__)

PROFILE_NAME = "vcam-sites"
HARVEST_RETRIES = 30  # 창을 닫은 뒤 Cookies DB가 열릴 때까지 0.3초 간격으로 시도 (최대 약 9초)
# 로그인 여부: 샤오홍슈 페이지 상태(window.__INITIAL_STATE__.user.loggedIn, Vue ref 또는 값)
_LOGGED_IN_JS = """(() => {
  const l = window.__INITIAL_STATE__ && window.__INITIAL_STATE__.user && window.__INITIAL_STATE__.user.loggedIn;
  if (l === undefined || l === null) return null;
  if (typeof l === 'object') return !!(('_value' in l) ? l._value : l.value);
  return !!l;
})()"""

# 페이지에 보이는 게시물 링크 중 xsec_token이 붙은 것 (검색 결과·탐색·프로필 공통)
_NOTES_JS = r"""(() => {
  const out = [], seen = new Set();
  for (const a of document.querySelectorAll('a[href]')) {
    let u; try { u = new URL(a.href, location.href); } catch (e) { continue; }
    const m = u.pathname.match(/^\/(?:explore|search_result|discovery\/item)\/([0-9a-f]{24})/);
    if (!m || !u.searchParams.get('xsec_token') || seen.has(m[1])) continue;
    seen.add(m[1]);
    const card = a.closest('section') || a.parentElement;
    const title = card && card.querySelector('.title');
    out.push({url: u.href, video: !!(card && card.querySelector('.play-icon')),
              title: title ? title.innerText.trim() : ''});
  }
  return JSON.stringify(out);
})()"""

_live: set[SiteLoginDialog] = set()  # 닫힌 뒤 쿠키를 읽을 때까지 창 객체를 살려 둔다


def storage_dir():
    path = app_data_dir() / "webengine"
    path.mkdir(exist_ok=True)
    return path


def _new_profile() -> QWebEngineProfile:
    """로그인을 기억하는 영구 프로필 (%LOCALAPPDATA%\\vcam\\webengine). 창마다 만들고 닫을 때 해제한다."""
    storage = storage_dir()
    profile = QWebEngineProfile(PROFILE_NAME)
    profile.setPersistentStoragePath(str(storage))
    profile.setCachePath(str(storage / "cache"))
    # 세션 쿠키도 남겨야 다음에 다시 로그인하지 않는다
    profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
    return profile


class _Page(QWebEnginePage):
    """새 창(target=_blank)으로 여는 링크도 같은 창에서 연다."""

    def createWindow(self, _type):  # noqa: N802
        return self


class SiteLoginDialog(QDialog):
    # 창을 닫고 쿠키를 저장한 뒤 한 번: (로그인 쿠키가 있는지, 담은 게시물 주소 list[str])
    session_finished = Signal(bool, object)

    def __init__(self, site: SiteInfo, palette_tokens: Palette, start_url: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.site = site
        self.p = palette_tokens
        self.setWindowTitle(f"{site.name} — 로그인·영상 고르기")
        self.resize(1180, 820)
        self._page_logged_in = False
        self._basket: list[str] = []
        self._closing = False
        self._logout = False
        self._profile = _new_profile()
        self._build()
        self._poll = QTimer(self, interval=1500)
        self._poll.timeout.connect(self._check_page)
        self._poll.start()
        _live.add(self)
        self.view.load(QUrl(start_url or site.home_url))

    # ── UI ────────────────────────────────────────────────────────────────
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        bar = QHBoxLayout()
        self.btn_back = QPushButton("← 뒤로")
        self.btn_back.setAccessibleName("이전 페이지")
        self.btn_reload = QPushButton(icons.icon("refresh", self.p.text), "")
        self.btn_reload.setToolTip("새로 고침")
        self.btn_reload.setAccessibleName("새로 고침")
        self.lbl_status = QLabel()
        self.lbl_status.setWordWrap(True)
        self.btn_this = QPushButton(icons.icon("plus", self.p.text), "이 영상 담기")
        self.btn_this.setToolTip("지금 열려 있는 게시물을 받을 목록에 담습니다.")
        self.btn_page = QPushButton(icons.icon("plus", self.p.text), "이 페이지 영상 모두 담기")
        self.btn_page.setToolTip("검색 결과 등 지금 화면에 보이는 영상 게시물을 모두 담습니다.\n아래로 스크롤하면 더 많이 보입니다.")
        self.btn_done = QPushButton(icons.icon("download", self.p.accent_text), "")
        self.btn_done.setProperty("role", "primary")
        self.btn_done.setToolTip("창을 닫고, 로그인을 저장한 뒤 담은 영상을 내려받기 시작합니다.")
        self.btn_logout = QPushButton(icons.icon("exit", self.p.text), "로그아웃")
        self.btn_logout.setToolTip("vCAM에 저장한 이 사이트의 로그인을 지웁니다.")
        for w in (self.btn_back, self.btn_reload):
            bar.addWidget(w)
        bar.addWidget(self.lbl_status, 1)
        for w in (self.btn_this, self.btn_page, self.btn_done, self.btn_logout):
            bar.addWidget(w)
        layout.addLayout(bar)
        note = QLabel(
            f"{self.site.name}는 로그인해야 영상을 받을 수 있습니다. 이 창에서 QR 코드나 전화번호로 직접 로그인하세요. "
            "창을 닫으면 로그인 쿠키를 이 PC(%LOCALAPPDATA%\\vcam\\cookies)에만 저장하고 이 사이트에서 받을 때만 씁니다. "
            "vCAM은 비밀번호나 인증 번호를 읽거나 저장하지 않습니다."
        )
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.view = QWebEngineView(self)
        self.view.setPage(_Page(self._profile, self.view))
        self.view.setAccessibleName(f"{self.site.name} 페이지")
        layout.addWidget(self.view, 1)
        self.btn_back.clicked.connect(self.view.back)
        self.btn_reload.clicked.connect(self.view.reload)
        self.btn_this.clicked.connect(self.add_current)
        self.btn_page.clicked.connect(self.add_page)
        self.btn_done.clicked.connect(self.close)
        self.btn_logout.clicked.connect(self.logout)
        self.view.urlChanged.connect(lambda _u: self._update_buttons())
        self.view.loadFinished.connect(lambda _ok: self._check_page())
        self._update_buttons()

    def _update_buttons(self) -> None:
        url = self.view.url().toString()
        kind = site_login.xhs_url_kind(url)
        self.btn_this.setEnabled(kind == "note" and site_login.xhs_has_token(url))
        self.btn_page.setEnabled(kind == "listing")
        self.btn_logout.setEnabled(self._page_logged_in or site_login.has_login(self.site))
        n = len(self._basket)
        self.btn_done.setText(f"담은 {n}개 받기" if n else "로그인 저장하고 닫기")
        if not self._page_logged_in:
            text = "로그인 전 — 페이지의 QR 코드나 전화번호로 로그인하세요."
        elif n:
            text = f"✔ 로그인됨 · 담은 영상 {n}개 — 더 담거나 '담은 {n}개 받기'를 누르세요 (창을 닫아도 받기 시작)."
        else:
            text = "✔ 로그인됨 — 영상을 열어 '이 영상 담기', 검색 결과에서 '이 페이지 영상 모두 담기'를 누르세요."
        self.lbl_status.setText(text)

    @property
    def logged_in(self) -> bool:
        """페이지가 알려 준 로그인 상태 (화면 안내용)."""
        return self._page_logged_in

    @property
    def basket(self) -> list[str]:
        return list(self._basket)

    def _check_page(self) -> None:
        if not self._closing and site_login.site_for_url(self.view.url().toString()) is self.site:
            self.view.page().runJavaScript(_LOGGED_IN_JS, 0, self._on_login_state)

    def _on_login_state(self, value) -> None:
        if value is None or self._closing:
            return  # 페이지가 아직 준비되지 않음
        self._page_logged_in = bool(value)
        self._update_buttons()

    # ── 영상 담기 ──────────────────────────────────────────────────────────
    def _add(self, urls: list[str]) -> int:
        added = 0
        for url in urls:
            url = site_login.xhs_note_download_url(url)
            if url not in self._basket:
                self._basket.append(url)
                added += 1
        self._update_buttons()
        return added

    def add_current(self) -> None:
        url = self.view.url().toString()
        if site_login.xhs_url_kind(url) == "note":
            self._add([url])

    def add_page(self) -> None:
        self.view.page().runJavaScript(_NOTES_JS, 0, self._on_page_notes)

    def _on_page_notes(self, raw) -> None:
        try:
            notes = json.loads(raw) if isinstance(raw, str) else []
        except ValueError:
            notes = []
        videos = [n for n in notes if n.get("video")]
        if not videos:
            QMessageBox.information(self, "영상 찾기", "이 화면에서 영상 게시물을 찾지 못했습니다. 로그인했는지, 검색 결과가 보이는지 확인해 주세요.")
            return
        sample = "\n".join("· " + (n.get("title") or "(제목 없음)")[:40] for n in videos[:8])
        more = f"\n… 외 {len(videos) - 8}개" if len(videos) > 8 else ""
        answer = QMessageBox.question(self, "영상 모두 담기", f"영상 게시물 {len(videos)}개를 담을까요?\n\n{sample}{more}")
        if answer == QMessageBox.StandardButton.Yes:
            self._add([n["url"] for n in videos])

    # ── 로그아웃 ───────────────────────────────────────────────────────────
    def logout(self) -> None:
        answer = QMessageBox.question(
            self, "로그아웃",
            f"vCAM에 저장한 {self.site.name} 로그인을 지울까요?\n다시 받으려면 이 창에서 다시 로그인해야 합니다.",
        )  # fmt: skip
        if answer != QMessageBox.StandardButton.Yes:
            return
        # 이 프로필은 로그인 창 전용이라 전부 지워도 다른 곳에 영향이 없다
        self._profile.cookieStore().deleteAllCookies()
        site_login.clear_login(self.site)
        self._logout = True
        self._page_logged_in = False
        self.view.reload()
        self._update_buttons()

    # ── 닫기: 프로필 해제 → Cookies DB 읽기 → 저장 → 신호 ──────────────────
    def closeEvent(self, event) -> None:  # noqa: N802
        event.accept()
        if self._closing:
            return
        self._closing = True
        self._poll.stop()
        profile = self._profile
        view = self.view
        # 페이지(뷰의 자식)를 먼저 지우고, 그다음 프로필을 지워야 Chromium이 쿠키를 기록하고 DB를 놓는다.
        # DB는 프로필이 해제될 때까지 잠겨 있으므로, 열릴 때까지 다시 시도하며 읽는다.
        view.destroyed.connect(lambda *_: profile.deleteLater())
        view.deleteLater()
        self._profile = None
        QTimer.singleShot(300, self._harvest)
        super().closeEvent(event)

    def _harvest(self, attempt: int = 0) -> None:
        db = storage_dir() / "Cookies"
        logged_in = site_login.has_login(self.site)
        try:
            cookies = read_cookies(db)
        except sqlite3.OperationalError as exc:
            if attempt < HARVEST_RETRIES:  # 프로필이 아직 DB를 놓지 않음
                QTimer.singleShot(300, lambda: self._harvest(attempt + 1))
                return
            log.warning("로그인 창의 쿠키를 읽지 못함: %s", exc)
            cookies = None
        if cookies is not None:
            logged_in = site_login.is_logged_in(cookies, self.site)
            try:
                if logged_in:
                    site_login.save_login(self.site, cookies)
                elif self._logout or site_login.has_login(self.site):
                    site_login.clear_login(self.site)  # 사이트에서 로그아웃했으면 저장한 것도 지운다
            except OSError as exc:
                log.warning("로그인 쿠키를 저장하지 못함: %s", exc)
        log.info("%s 로그인 창 닫음: 로그인 %s, 담은 영상 %d개", self.site.key, logged_in, len(self._basket))
        self.session_finished.emit(logged_in, list(self._basket))
        _live.discard(self)
        self.deleteLater()


def read_cookies(db) -> list[site_login.Cookie]:
    """테스트에서 바꿔 끼울 수 있게 모듈 함수로 둔다."""
    if not db.is_file():
        return []
    return site_login.read_chromium_cookies(db)
