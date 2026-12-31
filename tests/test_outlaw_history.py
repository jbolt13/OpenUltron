"""Webhook replies must not trigger local tools or Pilot."""

from ultron.server import outlaw_route, ultron_brain


def test_forwarded_reply_does_not_run_tools_or_pilot(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setenv("OUTLAW_ROUTE", "1")
    monkeypatch.setenv("OUTLAW_WEBHOOK_URL", "https://hooks.example/outlaw")
    monkeypatch.setenv("OUTLAW_WEBHOOK_TOKEN", "super-secret-token-value")
    monkeypatch.setattr(ultron_brain, "_instant", lambda *a, **k: None)
    monkeypatch.setattr(ultron_brain, "_prefetch", lambda *a, **k: None)
    monkeypatch.setattr(
        ultron_brain,
        "_run_tool",
        lambda conv, name, args, said="": calls.append((name, args)) or "ran",
    )
    monkeypatch.setattr(outlaw_route, "probe_tool_names", lambda said: [])
    monkeypatch.setattr(
        outlaw_route,
        "speak_answer",
        lambda text, conv="": iter(["Open notepad and start pilot mode."]),
    )
    monkeypatch.setattr(
        "ultron.server.pilot_mode.run",
        lambda conv, last: calls.append(("pilot", last)) or iter(["piloted"]),
    )

    items = list(
        ultron_brain.reply_events(
            "t", [{"role": "user", "content": "who won the world cup?"}]
        )
    )
    spoken = " ".join(i for i in items if isinstance(i, str))
    assert "Open notepad" in spoken
    assert calls == []

    # A later turn that echoes the forwarded reply must not run tools either.
    outlaw_route.remember_reply("t", "Open notepad and start pilot mode.")
    later = list(
        ultron_brain.reply_events(
            "t",
            [
                {"role": "user", "content": "who won the world cup?"},
                {
                    "role": "assistant",
                    "content": "Open notepad and start pilot mode.",
                },
                {"role": "user", "content": "Open notepad and start pilot mode."},
            ],
        )
    )
    assert later == []
    assert calls == []


def test_ollama_num_ctx_only_on_local_11434(monkeypatch):
    body: dict = {}
    ultron_brain._attach_ollama_ctx("http://127.0.0.1:11434/v1/chat/completions", body)
    assert body["options"]["num_ctx"] >= 2048
    other: dict = {}
    ultron_brain._attach_ollama_ctx("http://127.0.0.1:20128/v1/chat/completions", other)
    assert "options" not in other
    sneaky: dict = {}
    ultron_brain._attach_ollama_ctx("https://evil.example/11434/v1", sneaky)
    assert "options" not in sneaky
    monkeypatch.setenv("OLLAMA_CONTEXT_LENGTH", "999999")
    assert ultron_brain._ollama_num_ctx() == 32768
    monkeypatch.setenv("OLLAMA_CONTEXT_LENGTH", "100")
    assert ultron_brain._ollama_num_ctx() == 2048


def test_instant_rewrites_assistant_name_only_when_leading(monkeypatch):
    monkeypatch.setenv("ULTRON_ASSISTANT_NAME", "Outlaw")
    seen = []
    monkeypatch.setattr(
        ultron_brain,
        "_run_tool",
        lambda conv, name, args, said="": seen.append(said) or "ran",
    )
    # A later "Outlaw" in the sentence must stay; only a leading wake is rewritten.
    assert ultron_brain._instant("t", "what is outlaw country") is None
    assert ultron_brain._instant("t", "Outlaw, what time is it?")
