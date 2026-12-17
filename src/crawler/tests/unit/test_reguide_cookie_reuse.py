import pytest

from package.parser.reguideParser import ReguideInvestmentParser


class _FakeResp:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    async def read(self) -> bytes:
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeSession:
    def __init__(self, responses: list[_FakeResp]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def get(self, url: str, **kwargs):
        self.calls.append({"url": url, "kwargs": kwargs})
        return self._responses.pop(0)


@pytest.mark.asyncio
async def test_reguide_reuses_waf_cookies_on_subsequent_requests(monkeypatch):
    ReguideInvestmentParser.clear_waf_cookies()
    parser = ReguideInvestmentParser()

    valid_html = b"<html><body>" + (b"x" * 300) + b"</body></html>"

    async def _fake_pw(url: str) -> bytes:
        ReguideInvestmentParser._store_waf_cookies(
            [
                {"name": "aws-waf-token", "value": "tok123", "domain": ".re-guide.jp"},
                {"name": "other", "value": "ignored", "domain": "example.com"},
            ]
        )
        return valid_html

    monkeypatch.setattr(ReguideInvestmentParser, "_reguide_fetch_with_playwright", staticmethod(_fake_pw))

    session = _FakeSession(
        [
            _FakeResp(202, b"<html>AwsWafIntegration</html>"),
            _FakeResp(200, valid_html),
        ]
    )

    body1 = await parser._getContent(session, "https://www.re-guide.jp/investment/list/")
    assert body1 == valid_html
    assert session.calls[0]["kwargs"].get("cookies") is None

    body2 = await parser._getContent(session, "https://www.re-guide.jp/investment/422437/")
    assert body2 == valid_html
    assert session.calls[1]["kwargs"].get("cookies") == {"aws-waf-token": "tok123"}

    ReguideInvestmentParser.clear_waf_cookies()
