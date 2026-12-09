import time

import pytest

from prospect_copilot.cache import FileCache
from prospect_copilot.config import load_config
from prospect_copilot.discover import Searcher, SearchBlockedError, discover


class FakeSearcher(Searcher):
    """Searcher whose engine replies come from a list: a list of results, or an Exception."""

    def __init__(self, replies, tmp_path, **kw):
        super().__init__(backends="fake", min_interval_s=0, retry_wait_s=0, serper_key="",
                         cache=FileCache("search", root=tmp_path), **kw)
        self.replies = list(replies)
        self.engine_calls = 0

    def _raw_search(self, query, region, max_results):
        self.engine_calls += 1
        r = self.replies.pop(0) if self.replies else RuntimeError("error sending request for url")
        if isinstance(r, Exception):
            raise r
        return r


HIT = [{"href": "https://www.hcghospitals.com/", "title": "HCG Hospitals | Cancer Care", "body": ""}]


def test_blocked_search_fails_fast(tmp_path):
    s = FakeSearcher([], tmp_path, max_consecutive=4)
    start = time.time()
    with pytest.raises(SearchBlockedError):
        for i in range(10):
            s.search(f"q{i}", "in-en", 10)
    assert s.live_queries == 4                   # stopped after 4 failed queries in a row
    assert s.engine_calls == 8                   # each failed query is tried twice, no more
    assert time.time() - start < 2


def test_failures_are_not_cached_but_results_are(tmp_path):
    s = FakeSearcher([RuntimeError("blocked"), RuntimeError("blocked"), HIT], tmp_path)
    assert s.search("q", "in-en", 10) == []      # both attempts failed
    assert s.search("q", "in-en", 10) == HIT     # not served from cache: searched again
    calls = s.engine_calls
    assert s.search("q", "in-en", 10) == HIT     # now cached
    assert s.engine_calls == calls


def test_mostly_failing_trips_the_breaker(tmp_path):
    # good, bad, bad, good, bad, bad, bad... never 4 in a row, but the failure ratio gets too high
    replies = [HIT, Exception("x"), Exception("x"), Exception("x"), Exception("x"), HIT,
               Exception("x"), Exception("x"), Exception("x"), Exception("x"), Exception("x"), Exception("x")]
    s = FakeSearcher(replies, tmp_path, max_consecutive=99, min_sample=5, max_bad_ratio=0.7)
    with pytest.raises(SearchBlockedError):
        for i in range(10):
            s.search(f"q{i}", "in-en", 10)


def test_discover_keeps_what_it_found_and_reports_blocking(tmp_path):
    cfg = load_config()
    s = FakeSearcher([HIT], tmp_path, max_consecutive=3)
    found, stats = discover(cfg, limit_per_segment=3, searcher=s)   # no LLM: heuristics only
    assert stats.get("search_blocked") is True
    assert [c.domain for c in found] == ["hcghospitals.com"]
    assert s.live_queries < 10                   # stopped early instead of running every query
