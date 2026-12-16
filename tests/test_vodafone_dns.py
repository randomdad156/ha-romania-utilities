"""Vodafone client: a failed DNS lookup in Home Assistant's resolver falls back
to the system resolver (seen live: c-ares "answer with no data")."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.client_reqrep import ConnectionKey  # noqa: E402

_PATH = Path(__file__).parents[1] / "custom_components/romania_utilities/vodafone_api.py"
_spec = importlib.util.spec_from_file_location("ru_vodafone_api", _PATH)
vf = importlib.util.module_from_spec(_spec)
sys.modules["ru_vodafone_api"] = vf
_spec.loader.exec_module(vf)


def _dns_error() -> Exception:
    key = ConnectionKey("authprime.vodafone.ro", 443, True, True, None, None, None)
    return aiohttp.ClientConnectorDNSError(key, OSError("DNS server returned answer with no data"))


class _Resp:
    status = 200

    async def json(self, content_type=None):
        return [{"entityClass": "BAN"}]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, fail: bool) -> None:
        self.fail, self.calls = fail, 0

    def request(self, *args, **kwargs):
        self.calls += 1
        if self.fail:
            raise _dns_error()
        return _Resp()

    async def close(self):
        pass


def test_dns_failure_switches_to_system_resolver(monkeypatch):
    ha_session, own = _Session(fail=True), _Session(fail=False)
    monkeypatch.setattr(vf, "ClientSession", lambda **kw: own)
    monkeypatch.setattr(vf, "TCPConnector", lambda **kw: None)
    client = vf.VodafoneClient(ha_session, {"access_token": "a", "refresh_token": "r", "refreshed_at": 9e12})

    async def run():
        roles = await client.get_roles()
        again = await client.get_roles()  # stays on the fallback session
        await client.close()
        return roles, again

    roles, again = asyncio.run(run())
    assert roles == again == [{"entityClass": "BAN"}]
    assert ha_session.calls == 1 and own.calls == 2


def test_dns_failure_on_both_resolvers_is_a_vodafone_error(monkeypatch):
    monkeypatch.setattr(vf, "ClientSession", lambda **kw: _Session(fail=True))
    monkeypatch.setattr(vf, "TCPConnector", lambda **kw: None)
    client = vf.VodafoneClient(_Session(fail=True), {"access_token": "a", "refresh_token": "r", "refreshed_at": 9e12})
    with pytest.raises(vf.VodafoneError):
        asyncio.run(client.get_roles())
