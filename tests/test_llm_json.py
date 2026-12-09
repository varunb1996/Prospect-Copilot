import pytest
from pydantic import BaseModel

from prospect_copilot.cache import FileCache
from prospect_copilot.llm import LLMClient, LLMJSONError, extract_json, parse_model


class Small(BaseModel):
    name: str
    score: int


@pytest.mark.parametrize(
    "text",
    [
        '{"name": "a", "score": 1}',
        '```json\n{"name": "a", "score": 1}\n```',
        'Sure! Here it is:\n{"name": "a", "score": 1}\nHope that helps.',
        '<think>{"draft": true}</think>{"name": "a", "score": 1}',
        '{"name": "a", "score": 1,}',
        '[{"name": "a", "score": 1}]',
        '{"name": "a {tricky} \\" brace", "score": 1}',
    ],
)
def test_extract_and_validate(text):
    obj = parse_model(text, Small)
    assert obj.score == 1


@pytest.mark.parametrize("text", [None, "", "no json here", "{broken"])
def test_extract_json_failures(text):
    with pytest.raises(ValueError):
        extract_json(text)


def test_lenient_model_accepts_nulls():
    from prospect_copilot.llm import LLMModel

    class M(LLMModel):
        name: str = ""
        tags: list[str] = []
        n: int

    m = parse_model('{"name": null, "tags": null, "n": 3}', M)
    assert m.name == "" and m.tags == [] and m.n == 3


def test_schema_mismatch_raises_value_error():
    with pytest.raises(ValueError, match="schema"):
        parse_model('{"name": "a"}', Small)


class FakeClient(LLMClient):
    """LLMClient with canned replies instead of network calls."""

    def __init__(self, replies, tmp_path):
        super().__init__(model="fake:free", fallbacks=[], api_key="x", cache=FileCache("llm", root=tmp_path))
        self.replies = list(replies)
        self.sent = []

    def _call_model(self, model, messages, json_mode, temperature, max_tokens):
        self.sent.append(messages)
        self.calls += 1
        return self.replies.pop(0)


def test_retry_once_on_invalid_json(tmp_path):
    c = FakeClient(["not json", '{"name": "ok", "score": 5}'], tmp_path)
    out = c.complete_json([{"role": "user", "content": "hi"}], Small)
    assert out.name == "ok" and c.calls == 2
    assert "invalid" in c.sent[1][-1]["content"].lower()


def test_gives_up_after_one_retry(tmp_path):
    c = FakeClient(["nope", "still nope", '{"name": "x", "score": 1}'], tmp_path)
    with pytest.raises(LLMJSONError):
        c.complete_json([{"role": "user", "content": "hi"}], Small)
    assert c.calls == 2


def test_responses_are_cached(tmp_path):
    msgs = [{"role": "user", "content": "cache me"}]
    c = FakeClient(['{"name": "a", "score": 1}'], tmp_path)
    c.complete_json(msgs, Small)
    c2 = FakeClient([], tmp_path)  # no replies: must hit cache
    assert c2.complete_json(msgs, Small).name == "a"
    assert c2.calls == 0 and c2.cache_hits == 1
