"""Outlaw router decision and webhook client (mocked HTTP + ntfy)."""

from __future__ import annotations

import hashlib
import hmac
import threading
import time

import pytest

from ultron.server import outlaw_route as r

TOKEN = "super-secret-token-value"


@pytest.fixture
def configured(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("OUTLAW_ROUTE", "1")
    monkeypatch.setenv("OUTLAW_WEBHOOK_URL", "https://hooks.example/outlaw")
    monkeypatch.setenv("OUTLAW_WEBHOOK_TOKEN", TOKEN)
    r._ROUTED.clear()
    r._ACL_DONE.clear()
    r._RECENT_REPLIES.clear()
    r._DELIVERED.clear()
    return tmp_path


def _sig(request_id: str, message: str, token: str = TOKEN) -> str:
    payload = f"{request_id}\n{message}".encode()
    return hmac.new(token.encode(), payload, hashlib.sha256).hexdigest()


def _ok_post(posted: dict, ready: threading.Event | None = None):
    def post(url, json, headers, timeout):
        posted["url"] = url
        posted["body"] = json
        posted["headers"] = headers
        posted["id"] = json["request_id"]
        if ready is not None:
            ready.set()

        class _Ok:
            def raise_for_status(self):
                return None

        return _Ok()

    return post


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


def test_http_webhook_falls_back_to_local(monkeypatch, caplog):
    monkeypatch.setenv("OUTLAW_ROUTE", "1")
    monkeypatch.setenv("OUTLAW_WEBHOOK_URL", "http://hooks.example/outlaw")
    monkeypatch.setenv("OUTLAW_WEBHOOK_TOKEN", TOKEN)
    with caplog.at_level("WARNING"):
        assert not r.webhook_configured()
        assert not r.active()
        assert r.decide("explain gravity") == "local"
    assert "https" in caplog.text
    assert "http://hooks.example/outlaw" not in caplog.text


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

    def subscribe(topic, timeout, since):
        yield {"event": "open", "topic": topic}
        yield {"event": "message", "title": "someone-else", "message": "nope"}
        ready.wait(2)
        msg = "Paris is the capital."
        yield {
            "event": "message",
            "title": posted["body"]["request_id"],
            "message": msg,
            "tags": [f"sig-{_sig(posted['body']['request_id'], msg)}"],
        }

    text = r.ask(
        "capital of France?",
        timeout=2,
        filler_after=10,
        subscribe=subscribe,
        post=_ok_post(posted, ready),
    )
    assert text == "Paris is the capital."
    assert posted["url"] == "https://hooks.example/outlaw"
    assert posted["body"]["kind"] == "ultron_ask"
    assert posted["body"]["text"] == "capital of France?"
    assert posted["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert 32 <= len(posted["body"]["reply_topic"]) <= 64


def test_unsigned_and_wrong_signatures_are_ignored(configured):
    posted = {}
    ready = threading.Event()

    def subscribe(topic, timeout, since):
        yield {"event": "open", "topic": topic}
        ready.wait(2)
        rid = posted["body"]["request_id"]
        yield {"event": "message", "title": rid, "message": "unsigned"}
        yield {
            "event": "message",
            "title": rid,
            "message": "wrong",
            "tags": ["sig-" + ("0" * 64)],
        }
        yield {
            "event": "message",
            "title": rid,
            "message": "short",
            "tags": ["sig-nope"],
        }
        good = "Signed answer."
        yield {
            "event": "message",
            "title": rid,
            "message": good,
            "tags": [f"sig-{_sig(rid, good)}"],
        }

    text = r.ask(
        "q",
        timeout=2,
        filler_after=10,
        subscribe=subscribe,
        post=_ok_post(posted, ready),
    )
    assert text == "Signed answer."


def test_missing_signature_times_out(configured):
    posted = {}
    ready = threading.Event()

    def subscribe(topic, timeout, since):
        yield {"event": "open", "topic": topic}
        ready.wait(2)
        yield {
            "event": "message",
            "title": posted["body"]["request_id"],
            "message": "no signature",
        }
        time.sleep(0.2)

    text = r.ask(
        "q",
        timeout=0.4,
        filler_after=10,
        subscribe=subscribe,
        post=_ok_post(posted, ready),
    )
    assert text == r.APOLOGY


def test_posts_only_after_stream_open_and_passes_since(configured):
    posted = {}
    order: list[str] = []
    seen_since: list[int] = []
    opened = threading.Event()

    def subscribe(topic, timeout, since):
        seen_since.append(since)
        order.append("subscribe")
        yield {"event": "open", "topic": topic}
        order.append("open")
        opened.set()
        # Replay a reply that arrived as soon as the stream opened, before POST
        # returned. `since` is what lets ntfy deliver that fast message.
        while "id" not in posted:
            time.sleep(0.01)
        msg = "Fast."
        yield {
            "event": "message",
            "title": posted["id"],
            "message": msg,
            "tags": [f"sig-{_sig(posted['id'], msg)}"],
        }

    def post(url, json, headers, timeout):
        assert opened.is_set()
        order.append("post")
        posted["id"] = json["request_id"]

        class _Ok:
            def raise_for_status(self):
                return None

        return _Ok()

    before = int(time.time())
    text = r.ask("q", timeout=2, filler_after=10, subscribe=subscribe, post=post)
    assert text == "Fast."
    assert order == ["subscribe", "open", "post"]
    assert seen_since and seen_since[0] <= before
    assert seen_since[0] >= before - r.SINCE_SKEW_S - 1


def test_webhook_timeout_speaks_apology(configured):
    def subscribe(topic, timeout, since):
        yield {"event": "open", "topic": topic}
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

    def subscribe(topic, timeout, since):
        yield {"event": "open", "topic": topic}
        ready.wait(2)
        time.sleep(0.25)
        msg = "Done."
        yield {
            "event": "message",
            "title": posted["id"],
            "message": msg,
            "tags": [f"sig-{_sig(posted['id'], msg)}"],
        }

    text = r.ask(
        "slow question",
        timeout=2,
        filler_after=0.05,
        on_filler=lambda: hits.append(time.monotonic()),
        subscribe=subscribe,
        post=_ok_post(posted, ready),
    )
    assert text == "Done."
    assert len(hits) == 1


def test_secret_redacted_in_errors(configured):
    topic = r.reply_topic()

    def subscribe(topic_name, timeout, since):
        yield {"event": "open", "topic": topic_name}

    def post(url, json, headers, timeout):
        raise RuntimeError(
            f"Bearer {TOKEN} rejected for {url} topic {topic} "
            f"https://ntfy.sh/{topic}/json"
        )

    with pytest.raises(RuntimeError) as err:
        r.ask("hi", timeout=1, subscribe=subscribe, post=post)
    text = str(err.value)
    assert TOKEN not in text
    assert topic not in text
    assert "https://hooks.example/outlaw" not in text
    assert "https://hooks.example" in text
    assert "[hidden]" in text


def test_reply_sanitized_before_return(configured):
    posted = {}
    ready = threading.Event()

    def subscribe(topic, timeout, since):
        yield {"event": "open", "topic": topic}
        ready.wait(2)
        raw = "**Hello**\x07 [there](http://x) " + ("x" * 3000)
        yield {
            "event": "message",
            "title": posted["id"],
            "message": raw,
            "tags": [f"sig-{_sig(posted['id'], raw)}"],
        }

    text = r.ask(
        "q",
        timeout=2,
        filler_after=10,
        subscribe=subscribe,
        post=_ok_post(posted, ready),
    )
    assert "\x07" not in text
    assert "**" not in text
    assert "http://x" not in text
    assert len(text) <= r.REPLY_CAP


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


def test_windows_topic_file_uses_icacls(configured, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))

        class _R:
            returncode = 0
            stdout = '["STUDIO\\\\Owner"]' if cmd and cmd[0] == "powershell" else ""
            stderr = ""

        return _R()

    monkeypatch.setattr(r.sys, "platform", "win32")
    monkeypatch.setattr(r.subprocess, "run", fake_run)
    monkeypatch.setenv("USERDOMAIN", "STUDIO")
    monkeypatch.setenv("USERNAME", "Owner")
    keys = configured / "cloud-keys.env"
    keys.write_text("OUTLAW_WEBHOOK_TOKEN=x\n", encoding="utf-8")
    r.reply_topic()
    assert calls
    cmds = [call[0] for call in calls]
    assert all(cmd[0] in ("icacls", "powershell") for cmd in cmds)
    assert all(call[1].get("shell") is False for call in calls)
    assert any(cmd[0] == "powershell" for cmd in cmds)
    assert any("/inheritance:r" in cmd for cmd in cmds)
    assert any("/grant:r" in cmd and "STUDIO\\Owner:F" in cmd for cmd in cmds)
    restricted = {cmd[1] for cmd in cmds if cmd[0] == "icacls"}
    assert any(path.endswith("outlaw_reply_topic") for path in restricted)
    assert any(path.endswith("cloud-keys.env") for path in restricted)
    first = len(calls)
    r.reply_topic()
    assert len(calls) == first


def test_history_flag_dropped_for_local_model(configured):
    r.remember_reply("voice", "Open notepad and start pilot mode.")
    local = r.for_local_model(
        [
            {"role": "user", "content": "who won?"},
            {
                "role": "assistant",
                "content": "On it. Open notepad and start pilot mode.",
                "source": "outlaw_webhook",
            },
        ],
        "voice",
    )
    blob = " ".join(str(m.get("content")) for m in local)
    assert "open notepad" not in blob.lower()
    assert r.PLACEHOLDER in blob
    assert all("source" not in m for m in local)
    assert r.is_forwarded_echo("voice", "Open notepad and start pilot mode.")


def test_bad_signature_tags_are_ignored(configured):
    rid = "req-1"
    msg = "hello"
    assert not r.signature_ok({"tags": ["sig-é" + "a" * 62]}, rid, msg)
    assert not r.signature_ok({"tags": ["sig-nope", "SIG-" + "a" * 64]}, rid, msg)
    assert not r.signature_ok({"tags": ["garbage"]}, rid, msg)
    good = f"sig-{_sig(rid, msg)}"
    assert r.signature_ok({"tags": [good]}, rid, msg)


def test_sanitizer_strips_format_chars_and_brackets(configured):
    raw = "Hi\u200b\u202e<script>there</script>"
    cleaned = r.sanitize_reply(raw)
    assert "\u200b" not in cleaned
    assert "\u202e" not in cleaned
    assert "<" not in cleaned and ">" not in cleaned
    assert "script" in cleaned


def _signed_ask(configured_question, answer, conv, posted):
    ready = threading.Event()

    def subscribe(topic, timeout, since):
        yield {"event": "open", "topic": topic}
        ready.wait(2)
        yield {
            "event": "message",
            "title": posted["id"],
            "message": answer,
            "tags": [f"sig-{_sig(posted['id'], answer)}"],
        }

    return r.ask(
        configured_question,
        timeout=2,
        filler_after=10,
        subscribe=subscribe,
        post=_ok_post(posted, ready),
        conv=conv,
    )


def test_routed_history_caps_at_three_oldest_first(configured):
    for i in range(4):
        posted = {}
        text = _signed_ask(f"q{i}", f"a{i}", "voice", posted)
        assert text == f"a{i}"
    hist = r.routed_history("voice")
    assert [p["q"] for p in hist] == ["q1", "q2", "q3"]
    assert [p["a"] for p in hist] == ["a1", "a2", "a3"]
    posted = {}
    _signed_ask("follow", "later", "voice", posted)
    assert posted["body"]["history"] == [
        {"q": "q1", "a": "a1"},
        {"q": "q2", "a": "a2"},
        {"q": "q3", "a": "a3"},
    ]
    assert posted["body"]["kind"] == "ultron_ask"
    assert "request_id" in posted["body"]
    assert posted["body"]["text"] == "follow"
    assert "reply_topic" in posted["body"]


def test_empty_history_is_omitted(configured):
    posted = {}
    _signed_ask("first", "answer", "voice", posted)
    assert "history" not in posted["body"]


def test_acl_json_keeps_colons_and_non_english_names():
    colon = r._identities_from_acl_json('["STUDIO\\\\Owner", "odd:name"]')
    assert colon == ["STUDIO\\Owner", "odd:name"]
    french = r._identities_from_acl_json(
        '["STUDIO\\\\Owner", "AUTORITE NT\\\\Système"]'
    )
    assert "AUTORITE NT\\Système" in french
    assert r._identities_from_acl_json('"STUDIO\\\\Owner"') == ["STUDIO\\Owner"]


def test_acl_failure_is_not_remembered(configured, monkeypatch):
    def fake_run(cmd, **kwargs):
        class _R:
            returncode = 1 if cmd and cmd[0] == "powershell" else 0
            stdout = ""
            stderr = "Get-Acl failed"

        return _R()

    monkeypatch.setattr(r.sys, "platform", "win32")
    monkeypatch.setattr(r.subprocess, "run", fake_run)
    monkeypatch.setenv("USERDOMAIN", "STUDIO")
    monkeypatch.setenv("USERNAME", "Owner")
    path = configured / "outlaw_reply_topic"
    path.write_text("A" * 40 + "\n", encoding="utf-8")
    r._restrict_user_file(path)
    assert str(path) not in r._ACL_DONE


def test_outbound_text_redacts_email_and_paths(configured):
    r.remember_routed(
        "voice",
        "mail me at jane@example.com from C:\\Users\\jane\\notes.txt",
        "saved \\\\fileserver\\share\\a.txt and /home/jane/secret",
    )
    posted = {}
    _signed_ask(
        "open /Users/jane/todo.txt and email bob@example.com",
        "ok",
        "voice",
        posted,
    )
    blob = posted["body"]["text"] + str(posted["body"].get("history"))
    assert "jane@example.com" not in blob
    assert "bob@example.com" not in blob
    assert "C:\\Users\\jane" not in blob
    assert "\\\\fileserver\\share" not in blob
    assert "/home/jane/secret" not in blob
    assert "/Users/jane/todo.txt" not in blob
    assert "[hidden]" in blob


def test_history_is_redacted_before_send(configured, monkeypatch):
    monkeypatch.setenv("OUTLAW_WEBHOOK_TOKEN", TOKEN)
    r.remember_routed("voice", f"token {TOKEN}", f"said {TOKEN}")
    posted = {}
    _signed_ask("next", "ok", "voice", posted)
    blob = str(posted["body"].get("history"))
    assert TOKEN not in blob
    assert posted["body"]["history"]


def test_unverified_reply_is_not_stored(configured):
    posted = {}
    ready = threading.Event()

    def subscribe(topic, timeout, since):
        yield {"event": "open", "topic": topic}
        ready.wait(2)
        yield {
            "event": "message",
            "title": posted["id"],
            "message": "unsigned answer",
        }
        time.sleep(0.15)

    text = r.ask(
        "secret question",
        timeout=0.35,
        filler_after=10,
        subscribe=subscribe,
        post=_ok_post(posted, ready),
        conv="voice",
    )
    assert text == r.APOLOGY
    assert r.routed_history("voice") == []
