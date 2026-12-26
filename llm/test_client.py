"""Tests for llm/client.py. No real network and no real API key."""

from __future__ import annotations

import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from llm import client

FAKE_KEY = "test-key-not-real"


def _reply(text="ok"):
    resp = MagicMock()
    resp.read.return_value = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
    resp.__enter__.return_value = resp
    return resp


def _http(code):
    return urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(b""))


def _no_sleep(_):
    pass


def test_no_key_returns_none_without_request(monkeypatch):
    with patch("urllib.request.urlopen") as m:
        assert client.complete("hi") is None
        m.assert_not_called()


def test_empty_prompt_returns_none(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    assert client.complete("   ") is None


def test_local_url_needs_no_key(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_BASE_URL", "http://localhost:11434/v1")
    with patch("urllib.request.urlopen", return_value=_reply("hello")):
        assert client.complete("hi") == "hello"


def test_success_and_request_shape(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    with patch("urllib.request.urlopen", return_value=_reply("answer")) as m:
        assert client.complete("q", system="be brief") == "answer"
    req = m.call_args[0][0]
    body = json.loads(req.data)
    assert body["messages"][0] == {"role": "system", "content": "be brief"}
    assert body["messages"][1]["content"] == "q"
    assert body["temperature"] == 0
    assert req.get_header("Authorization") == "Bearer " + FAKE_KEY


def test_retries_on_503_then_succeeds(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    delays = []
    with patch("urllib.request.urlopen", side_effect=[_http(503), _http(429), _reply("late")]):
        assert client.complete("q", retries=2, backoff=1.0, sleep=delays.append) == "late"
    assert delays == [1.0, 2.0]


def test_gives_up_after_retries(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    with patch("urllib.request.urlopen", side_effect=_http(500)) as m:
        assert client.complete("q", retries=2, sleep=_no_sleep) is None
        assert m.call_count == 3


def test_no_retry_on_401(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    with patch("urllib.request.urlopen", side_effect=_http(401)) as m:
        assert client.complete("q", sleep=_no_sleep) is None
        assert m.call_count == 1


def test_retries_on_timeout(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    with patch("urllib.request.urlopen", side_effect=[TimeoutError(), _reply("ok")]):
        assert client.complete("q", sleep=_no_sleep) == "ok"


def test_malformed_reply_not_retried(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    bad = MagicMock()
    bad.read.return_value = b"not json"
    bad.__enter__.return_value = bad
    with patch("urllib.request.urlopen", return_value=bad) as m:
        assert client.complete("q", sleep=_no_sleep) is None
        assert m.call_count == 1


def test_cache_hit_makes_no_second_request(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    with patch("urllib.request.urlopen", return_value=_reply("cached")) as m:
        assert client.complete("same") == "cached"
        assert client.complete("same") == "cached"
        assert m.call_count == 1


def test_failures_are_not_cached(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    with patch("urllib.request.urlopen", side_effect=_http(500)):
        assert client.complete("q", retries=0) is None
    with patch("urllib.request.urlopen", return_value=_reply("fine")):
        assert client.complete("q") == "fine"


def test_cache_key_depends_on_model_and_prompt(monkeypatch):
    a = client.cache_key("b", "m1", None, "p", 10)
    assert a != client.cache_key("b", "m2", None, "p", 10)
    assert a != client.cache_key("b", "m1", None, "p2", 10)
    assert a != client.cache_key("b", "m1", "sys", "p", 10)


def test_no_cache_flag(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    monkeypatch.setenv("VERIPILOT_LLM_NO_CACHE", "1")
    with patch("urllib.request.urlopen", return_value=_reply("x")) as m:
        client.complete("same")
        client.complete("same")
        assert m.call_count == 2


def test_key_never_in_cache_or_output(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    with patch("urllib.request.urlopen", return_value=_reply("fine")):
        client.complete("q")
    out = capsys.readouterr()
    assert FAKE_KEY not in out.out + out.err
    for f in (tmp_path / "cache").glob("*.json"):
        assert FAKE_KEY not in f.read_text()


def test_load_dotenv_does_not_override(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("# c\nVERIPILOT_LLM_MODEL=from-file\nVERIPILOT_LLM_API_KEY='k1'\n")
    monkeypatch.setenv("VERIPILOT_LLM_MODEL", "from-shell")
    client.load_dotenv(str(env))
    assert client.os.environ["VERIPILOT_LLM_MODEL"] == "from-shell"
    assert client.os.environ["VERIPILOT_LLM_API_KEY"] == "k1"
    monkeypatch.delenv("VERIPILOT_LLM_API_KEY")


def test_load_dotenv_missing_file_is_fine():
    client.load_dotenv("does-not-exist.env")


def test_retry_after_header_is_honoured_and_capped(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)

    def http(code, wait):
        return urllib.error.HTTPError("http://x", code, "err", {"retry-after": wait}, io.BytesIO(b""))

    delays = []
    with patch("urllib.request.urlopen", side_effect=[http(429, "13"), http(429, "30"), _reply("ok")]):
        assert client.complete("q", sleep=delays.append) == "ok"
    assert delays == [14.0, client.MAX_WAIT]


def _http_body(code, body, wait=None):
    hdr = {"retry-after": wait} if wait else {}
    return urllib.error.HTTPError("http://x", code, "err", hdr, io.BytesIO(body.encode()))


def test_daily_quota_stops_at_once_and_says_why(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    body = "Rate limit reached ... on requests per day (RPD): Limit 100, Used 100"
    with patch("urllib.request.urlopen", side_effect=[_http_body(429, body)]) as m:
        assert client.complete("q", sleep=_no_sleep) is None
    assert m.call_count == 1 and client.quota_hit
    assert "HTTP 429" in client.last_error and "quota" in client.failure_note()
    assert FAKE_KEY not in client.failure_note()


def test_a_very_long_retry_after_stops_instead_of_waiting(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    with patch("urllib.request.urlopen", side_effect=[_http_body(429, "slow down", "500")]) as m:
        assert client.complete("q", sleep=_no_sleep) is None
    assert m.call_count == 1 and client.quota_hit


def test_last_error_names_the_cause_and_clears_on_success(monkeypatch):
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", FAKE_KEY)
    with patch("urllib.request.urlopen", side_effect=[_http_body(401, "bad key")]):
        assert client.complete("q", sleep=_no_sleep) is None
    assert client.last_error.startswith("HTTP 401") and not client.quota_hit
    with patch("urllib.request.urlopen", return_value=_reply("ok")):
        assert client.complete("q", use_cache=False) == "ok"
    assert client.last_error == ""


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_complete_reads_key_from_dotenv(monkeypatch, tmp_path, encoding):
    # set then delete, so monkeypatch removes what load_dotenv puts in os.environ
    monkeypatch.setenv("VERIPILOT_LLM_API_KEY", "x")
    monkeypatch.delenv("VERIPILOT_LLM_API_KEY")
    (tmp_path / ".env").write_text(f"VERIPILOT_LLM_API_KEY={FAKE_KEY}\n", encoding=encoding)
    with patch("urllib.request.urlopen", return_value=_reply("ok")) as m:
        assert client.complete("q") == "ok"
    assert m.call_args[0][0].get_header("Authorization") == "Bearer " + FAKE_KEY


def test_unreadable_dotenv_returns_none(tmp_path):
    (tmp_path / ".env").write_text("VERIPILOT_LLM_API_KEY=k\n", encoding="utf-16")
    with patch("urllib.request.urlopen") as m:
        assert client.complete("q") is None
        m.assert_not_called()
