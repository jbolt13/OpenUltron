"""Assistant name, wake aliases, and Outlaw HUD defaults."""

from ultron import assistant_identity as ident


def test_default_name_is_ultron(monkeypatch):
    monkeypatch.delenv("ULTRON_ASSISTANT_NAME", raising=False)
    assert ident.assistant_name() == "Ultron"
    assert ident.hud_accent() == "ultron"
    assert ident.kokoro_voice() == "bm_george"


def test_outlaw_name_and_defaults(monkeypatch):
    monkeypatch.setenv("ULTRON_ASSISTANT_NAME", "Outlaw")
    monkeypatch.delenv("ULTRON_HUD_ACCENT", raising=False)
    monkeypatch.delenv("ULTRON_KOKORO_VOICE", raising=False)
    assert ident.assistant_name() == "Outlaw"
    assert ident.is_outlaw()
    assert ident.hud_accent() == "violet"
    assert ident.kokoro_voice() == "bm_lewis"
    assert ident.brand_letters() == "O·U·T·L·A·W"


def test_hud_and_voice_env_override(monkeypatch):
    monkeypatch.setenv("ULTRON_ASSISTANT_NAME", "Outlaw")
    monkeypatch.setenv("ULTRON_HUD_ACCENT", "gold")
    monkeypatch.setenv("ULTRON_KOKORO_VOICE", "bm_george")
    assert ident.hud_accent() == "gold"
    assert ident.kokoro_voice() == "bm_george"


def test_wake_aliases_default_ultron(monkeypatch):
    monkeypatch.delenv("ULTRON_ASSISTANT_NAME", raising=False)
    wake = ident.wake_any()
    assert wake.search("Hey Ultron, time?")
    assert wake.search("Altron.")
    assert not wake.search("Ultraviolet light")
    assert not wake.search("Outlaw open chrome")


def test_wake_aliases_outlaw_variants_and_ultron(monkeypatch):
    monkeypatch.setenv("ULTRON_ASSISTANT_NAME", "Outlaw")
    wake = ident.wake_any()
    prefix = ident.wake_prefix()
    for heard in (
        "Outlaw",
        "out law open chrome",
        "Outlaws, volume up",
        "outlow please",
        "Hey Ultron, what's the time?",
    ):
        assert wake.search(heard), heard
    assert prefix.sub("", "Hey Outlaw, what's the time?").strip() == "what's the time?"
    assert prefix.sub("", "out law open notepad").strip() == "open notepad"
    assert not prefix.match("Ultraviolet light")
    assert ident.strip_wake("Outlaw open Spotify") == "open Spotify"


def test_extra_wake_aliases(monkeypatch):
    monkeypatch.setenv("ULTRON_ASSISTANT_NAME", "Outlaw")
    monkeypatch.setenv("ULTRON_WAKE_ALIASES", "cap, boss")
    wake = ident.wake_any()
    assert wake.search("hey cap")
    assert wake.search("boss, status")
