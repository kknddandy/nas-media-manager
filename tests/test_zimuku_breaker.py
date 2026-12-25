import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from nas_media_manager import zimuku as zm
import pytest


@pytest.fixture(autouse=True)
def _restore_breaker():
    saved = dict(zm._BREAKER)
    yield
    zm._BREAKER.clear(); zm._BREAKER.update(saved)


class _FailSession:
    calls = 0
    def get(self, url, timeout=None, **kw):
        _FailSession.calls += 1
        raise zm.requests.exceptions.ConnectTimeout("simulated slow site")


def test_get_retries_once_then_breaker_24h():
    c = zm.ZimukuClient.__new__(zm.ZimukuClient)
    logs = []
    c.log = logs.append; c.s = _FailSession(); c.verify_max_try = 1; c._inited = False; c._breaker_logged = False
    t0 = time.monotonic()
    headers, body = c._get("https://zimuku.org/search?q=a")
    assert (headers, body) == ({}, None)
    assert _FailSession.calls == 2, "应只重试一次"
    assert time.monotonic() - t0 >= 5, "两次尝试之间应有 5s 停顿"
    assert zm._breaker_open()
    remaining = zm._BREAKER["down_until"] - time.monotonic()
    assert 86300 < remaining <= 86400, remaining  # 熔断 24 小时
    assert any("24 小时" in m for m in logs), logs
    # 熔断期间立即跳过，不再发请求
    c._get("https://zimuku.org/search?q=b")
    assert _FailSession.calls == 2
