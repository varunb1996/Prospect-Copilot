import pytest
import requests

from prospect_copilot.cache import FileCache
from prospect_copilot.discover import (
    SERPER_URL,
    Searcher,
    SearchBlockedError,
    parse_serper,
    serper_params,
)

ORGANIC = {
    "organic": [
        {"title": "HCG Hospitals | Cancer Care", "link": "https://www.hcghospitals.com/", "snippet": "India's largest..."},
        {"title": "No link here"},
    ]
}


class FakeResponse:
    def __init__(self, status, payload=None, text=""):
        self.status_code = status
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


@pytest.fixture
def calls(monkeypatch):
    """Patch requests.post; tests push responses onto calls['replies']."""
    state = {"replies": [], "sent": []}

    def fake_post(url, headers=None, json=None, timeout=None):
        state["sent"].append({"url": url, "headers": headers, "json": json})
        return state["replies"].pop(0)

    monkeypatch.setattr(requests, "post", fake_post)
    return state


def serper(tmp_path):
    return Searcher(serper_key="test-key", retry_wait_s=0, min_interval_s=0, cache=FileCache("search", root=tmp_path))


def test_serper_params_map_regions():
    assert serper_params("q", "in-en", 15) == {"q": "q", "num": 20, "gl": "in", "hl": "en"}
    assert serper_params("q", "uk-en", 10)["gl"] == "gb"
    assert "gl" not in serper_params("q", "wt-wt", 10)


def test_parse_serper_matches_ddgs_shape():
    assert parse_serper(ORGANIC) == [
        {"href": "https://www.hcghospitals.com/", "title": "HCG Hospitals | Cancer Care", "body": "India's largest..."}
    ]
    assert parse_serper({}) == []


def test_key_switches_provider(tmp_path):
    assert serper(tmp_path).backends == "serper"
    assert Searcher(serper_key="", cache=FileCache("search", root=tmp_path)).backends != "serper"


def test_serper_search_sends_key_and_country(tmp_path, calls):
    calls["replies"].append(FakeResponse(200, ORGANIC))
    out = serper(tmp_path).search("hospital group India", "in-en", 10)
    assert out[0]["href"] == "https://www.hcghospitals.com/"
    sent = calls["sent"][0]
    assert sent["url"] == SERPER_URL
    assert sent["headers"]["X-API-KEY"] == "test-key"
    assert sent["json"]["gl"] == "in"


def test_bad_key_stops_immediately_with_clear_message(tmp_path, calls):
    calls["replies"].append(FakeResponse(401, text="Unauthorized"))
    with pytest.raises(SearchBlockedError, match="rejected the API key"):
        serper(tmp_path).search("q", "in-en", 10)
    assert len(calls["sent"]) == 1  # no pointless retry


def test_out_of_credits_stops_immediately(tmp_path, calls):
    calls["replies"].append(FakeResponse(400, text='{"message":"Not enough credits"}'))
    with pytest.raises(SearchBlockedError, match="out of credits"):
        serper(tmp_path).search("q", "in-en", 10)


def test_repeated_serper_failures_mention_serper(tmp_path, calls):
    s = serper(tmp_path)
    calls["replies"].extend(FakeResponse(500) for _ in range(20))
    with pytest.raises(SearchBlockedError, match="Serper"):
        for i in range(10):
            s.search(f"q{i}", "in-en", 10)
