"""Client for Compania de Apă Someș (Cluj water) through the MyCAS web account.

MyCAS (mycas.casomes.ro) is a server-rendered site: the login is a plain form
(``email``/``password`` plus the page's CSRF ``_token``, no captcha) that sets
a session cookie, and the account pages are HTML tables. This client reads the
locations, invoices and self-reading pages and leaves the parsing to
``parsers.py``. Read-only: the self-reading form is never submitted.
"""

from __future__ import annotations

import asyncio
import logging
import re
from html import unescape
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

from .parsers import html_tables

_LOGGER = logging.getLogger(__name__)

BASE = "https://mycas.casomes.ro"
URL_LOGIN = f"{BASE}/login"
URL_LOCATIONS = f"{BASE}/cont/locatii"
URL_INVOICES = f"{BASE}/cont/facturi"
URL_READINGS = f"{BASE}/cont/autocitire"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ro-RO,ro;q=0.9,en;q=0.8",
}

_RE_TOKEN = re.compile(r'name="_token"\s+value="([^"]+)"|value="([^"]+)"\s+name="_token"')


class CasomesError(Exception):
    """Communication problem."""


class CasomesAuthError(CasomesError):
    """Login rejected."""


class _LoggedOut(CasomesError):
    pass


def _is_logged_in(url: str, html: str) -> bool:
    return "/login" not in url and "/logout" in html


class CasomesClient:
    def __init__(self, session: ClientSession, username: str, password: str) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._lock = asyncio.Lock()
        self._timeout = ClientTimeout(total=30)
        self._logged_in = False

    async def _fetch(self, method: str, url: str, **kwargs: Any) -> tuple[int, str, str]:
        try:
            async with self._session.request(
                method, url, headers=HEADERS, timeout=self._timeout, **kwargs
            ) as resp:
                return resp.status, str(resp.url), await resp.text(errors="replace")
        except (TimeoutError, ClientError) as err:
            raise CasomesError(f"Network error calling {url}: {err}") from err

    async def login(self) -> None:
        async with self._lock:
            await self._login_locked()

    async def _login_locked(self) -> None:
        for _attempt in (1, 2):
            status, _url, html = await self._fetch("GET", URL_LOGIN)
            if status >= 500:
                raise CasomesError(f"Login page unavailable (HTTP {status})")
            match = _RE_TOKEN.search(html)
            if not match:
                if "/logout" in html:  # already logged in
                    self._logged_in = True
                    return
                raise CasomesError("Login page without a form token")
            token = unescape(match.group(1) or match.group(2))
            status, url, html = await self._fetch(
                "POST",
                URL_LOGIN,
                data={"_token": token, "email": self._username, "password": self._password},
            )
            if status == 419:  # CSRF token expired between the two requests
                continue
            if status >= 500:
                raise CasomesError(f"Login failed (HTTP {status})")
            if _is_logged_in(url, html):
                self._logged_in = True
                return
            raise CasomesAuthError("MyCAS rejected the e-mail or password")
        raise CasomesError("Login form kept expiring")

    async def _page(self, url: str) -> str:
        if not self._logged_in:
            await self.login()
        for attempt in (1, 2):
            status, final_url, html = await self._fetch("GET", url)
            if "/login" in final_url or "/logout" not in html:
                if attempt == 1:
                    self._logged_in = False
                    await self.login()
                    continue
                raise CasomesAuthError("MyCAS session could not be restored")
            if status != 200:
                raise CasomesError(f"HTTP {status} for {url}")
            return html
        raise CasomesError(f"Could not load {url}")

    async def get_locations(self) -> list[dict[str, str]]:
        """Rows of the "locations in the account" table (header -> text)."""
        tables = html_tables(await self._page(URL_LOCATIONS))
        for table in tables:
            if "Cod partener" in table["headers"]:
                return table["rows"]
        for table in tables:
            if "Cont contract" in table["headers"]:
                return table["rows"]
        return []

    async def fetch_account(self) -> dict[str, Any]:
        """Raw invoices and self-reading rows (all locations of the login)."""
        invoices = html_tables(await self._page(URL_INVOICES))
        readings = html_tables(await self._page(URL_READINGS))
        return {
            "invoices": next(
                (t["rows"] for t in invoices if any("factura" in h.lower() for h in t["headers"])
                 and "Data scadenta" in t["headers"]),
                [],
            ),
            "readings": next(
                (t["rows"] for t in readings if "Interval citire" in t["headers"]), []
            ),
        }
