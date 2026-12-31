"""Outlaw router decision and webhook client (mocked HTTP + ntfy)."""

from __future__ import annotations

import threading
import time

import pytest

from ultron.server import outlaw_route as r


@pytest.fixture
def configured(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("OUTLAW_ROUTE", "1")
    monkeypatch.setenv("OUTLAW_WEBHOOK_URL", "https://hooks.example/outlaw")
    monkeypatch.setenv("OUTLAW_WEBHOOK_TOKEN", "super-secret-token-value")
    return tmp_path


def test_route_off_by_default(monkeypatch):
    monkeypatch.delenv("OUTLAW_ROUTE", raising=False)
    monkeypatch.setenv("OUTLAW_WEBHOOK_URL", "https://hooks.example/outlaw")
    monkeypatch.setenv("OUTLAW_WEBHOOK_TOKEN", "tokentokentoken")
    assert r.decide("what is the capital of France") == "local"
    assert not r.active()


def test_missing_webhook_falls_back_to_local(monkeypatch):
    monkeypatch.setenv("OUTLAW_ROUTE", "1")
    monkeypatch.delenv("OUTLAW_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("OUTLAW_WEBHOOK_TOKEN", raising=False)
    assert r.decide("explain gravity", enabled=True, configured=False) == "local"


def test_instant_and_pilot_stay_local():
    assert (
        r.decide("what time is it", instant=True, enabled=True, configured=True)
        == "local"
    )
    assert (
        r.decide("click the button", pilot=True, enabled=True, configured=True)
        == "local"
    )


def test_local_tool_probe_stays_local():
    assert (
        r.decide(
            "open chrome",
            tool_names=["open_app"],
            enabled=True,
            configured=True,
        )
        == "local"
    )
    assert (
        r.decide(
            "turn the volume down",
            tool_names=["media_control"],
            enabled=True,
            configured=True,
        )
        == "local"
    )


def test_general_question_forwards():
    assert (
        r.decide(
            "who won the world cup in 2018",
            tool_names=[],
            enabled=True,
            configured=True,
        )
        == "webhook"
    )
    assert (
        r.decide(
            "search the news",
            tool_names=["web_search"],
            enabled=True,
            configured=True,
        )
        == "webhook"
    )


def test_reply_topic_is_stable_and_private(configured):
    a = r.reply_topic()
    b = r.reply_topic()
    assert a == b
    assert 32 <= len(a) <= 64
    path = configured / "outlaw_reply_topic"
    assert path.read_text(encoding="utf-8").strip() == a
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_webhook_matches_title_and_ignores_other_messages(configured):
    posted = {}
    ready = threading.Event()

    def subscribe(topic, timeout):
        yield {"event": "open", "topic": topic}
        yield {"event": "message", "title": "someone-else", "message": "nope"}
        ready.wait(2)
        yield {
            "event": "message",
            "title": posted["body"]["request_id"],
            "message": "Paris is the capital.",
        }

    def post(url, json, headers, timeout):
        posted["url"] = url
        posted["body"] = json
        posted["headers"] = headers
        ready.set()

        class _Ok:
            def raise_for_status(self):
                return None

        return _Ok()

    text = r.ask(
        "capital of France?",
        timeout=2,
        filler_after=10,
        subscribe=subscribe,
        post=post,
    )
    assert text == "Paris is the capital."
    assert posted["url"] == "https://hooks.example/outlaw"
    assert posted["body"]["kind"] == "ultron_ask"
    assert posted["body"]["text"] == "capital of France?"
    assert posted["headers"]["Authorization"] == "Bearer super-secret-token-value"
    assert 32 <= len(posted["body"]["reply_topic"]) <= 64


def test_webhook_timeout_speaks_apology(configured):
    def subscribe(topic, timeout):
        yield {"event": "message", "title": "other", "message": "ignored"}
        time.sleep(0.2)

    def post(url, json, headers, timeout):
        class _Ok:
            def raise_for_status(self):
                return None

        return _Ok()

    text = r.ask("hello", timeout=0.3, filler_after=10, subscribe=subscribe, post=post)
    assert text == r.APOLOGY


def test_filler_fires_once_after_delay(configured):
    hits = []
    posted = {}
    ready = threading.Event()

    def subscribe(topic, timeout):
        ready.wait(2)
        time.sleep(0.25)
        yield {
            "event": "message",
            "title": posted["id"],
            "message": "Done.",
        }

    def post(url, json, headers, timeout):
        posted["id"] = json["request_id"]
        ready.set()

        class _Ok:
            def raise_for_status(self):
                return None

        return _Ok()

    text = r.ask(
        "slow question",
        timeout=2,
        filler_after=0.05,
        on_filler=lambda: hits.append(time.monotonic()),
        subscribe=subscribe,
        post=post,
    )
    assert text == "Done."
    assert len(hits) == 1


def test_secret_redacted_in_errors(configured):
    def subscribe(topic, timeout):
        yield from ()

    def post(url, json, headers, timeout):
        raise RuntimeError("Bearer super-secret-token-value rejected")

    with pytest.raises(RuntimeError) as err:
        r.ask("hi", timeout=1, subscribe=subscribe, post=post)
    assert "super-secret-token-value" not in str(err.value)
    assert "[hidden]" in str(err.value)


def test_speak_answer_yields_filler_then_reply(configured, monkeypatch):
    def fake_ask(text, on_filler=None, **_kw):
        time.sleep(0.08)
        if on_filler:
            on_filler()
        time.sleep(0.02)
        return "All set."

    monkeypatch.setattr(r, "ask", fake_ask)
    chunks = list(r.speak_answer("do the thing"))
    assert chunks[0].startswith("On it.")
    assert chunks[-1] == "All set."
