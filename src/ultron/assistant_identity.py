"""Configurable assistant name, wake-word aliases, and Outlaw HUD defaults.

Upstream stays "Ultron" unless ``ULTRON_ASSISTANT_NAME`` is set. Wake matching
is built at call time so keys loaded from cloud-keys.env after import still
apply. "Ultron" remains an accepted wake alias when the assistant is renamed.
"""

from __future__ import annotations

import os
import re

DEFAULT_NAME = "Ultron"

# Speech-to-text spellings of "Ultron" (desktop + HUD).
_ULTRON_ALIASES = (
    "ultron",
    "ultrons",
    "iron tron",
    "irontron",
    "iron throne",
    "ultran",
    "ultrin",
    "altron",
    "alltron",
    "all tron",
    "ul tron",
    "ultra on",
    "ultraon",
    "old ron",
    "ultrón",
)

# Whisper often mishears "Outlaw".
_OUTLAW_ALIASES = (
    "outlaw",
    "outlaws",
    "out law",
    "out-law",
    "outlow",
    "out low",
    "out law's",
)


def assistant_name() -> str:
    """Display / spoken name. Default Ultron so upstream behaviour is unchanged."""
    raw = os.environ.get("ULTRON_ASSISTANT_NAME", "").strip()
    return raw or DEFAULT_NAME


def is_outlaw() -> bool:
    return assistant_name().casefold() == "outlaw"


def _extra_aliases() -> list[str]:
    raw = os.environ.get("ULTRON_WAKE_ALIASES", "")
    return [p.strip() for p in raw.split(",") if p.strip()]


def wake_aliases() -> list[str]:
    """Wake phrases accepted for the current assistant name, longest first."""
    name = assistant_name()
    aliases: list[str] = []
    seen: set[str] = set()

    def add(phrase: str) -> None:
        key = re.sub(r"[\s\-]+", " ", phrase).strip().casefold()
        if key and key not in seen:
            seen.add(key)
            aliases.append(phrase.strip())

    add(name)
    if name.casefold() != "ultron":
        for a in _ULTRON_ALIASES:
            add(a)
    else:
        for a in _ULTRON_ALIASES:
            add(a)
    if name.casefold() == "outlaw" or any(
        a.casefold() == "outlaw" for a in _extra_aliases()
    ):
        for a in _OUTLAW_ALIASES:
            add(a)
    elif name.casefold() not in ("ultron",):
        add(name)
        add(name + "s")
        if " " not in name and len(name) > 3:
            add(name[:3] + " " + name[3:])
    for a in _extra_aliases():
        add(a)
    aliases.sort(key=lambda s: len(s), reverse=True)
    return aliases


def _alias_piece(alias: str) -> str:
    parts = [re.escape(p) for p in re.split(r"[\s\-]+", alias) if p]
    return r"[\s\-]+".join(parts)


def _alias_regex() -> str:
    parts = [_alias_piece(alias) for alias in wake_aliases()]
    return "(?:" + "|".join(parts) + ")"


def wake_any() -> re.Pattern[str]:
    """Wake word anywhere in a burst (desktop tiny.en check)."""
    return re.compile(r"\b" + _alias_regex() + r"\b", re.I)


def wake_prefix() -> re.Pattern[str]:
    """Leading wake word, optionally after hey/hi/ok."""
    return re.compile(
        r"^\W*(hey|hi|he|okay|ok)?\W*" + _alias_regex() + r"\b\W*",
        re.I,
    )


def wake_search() -> re.Pattern[str]:
    """HUD: wake word as a whole word in the heard sentence."""
    return re.compile(r"\b" + _alias_regex() + r"\b", re.I)


def strip_wake(text: str) -> str:
    return wake_prefix().sub("", text or "").strip()


def brand_letters(name: str | None = None) -> str:
    letters = (name or assistant_name()).upper()
    return "·".join(ch for ch in letters if ch.isalnum())


def hud_accent() -> str:
    raw = os.environ.get("ULTRON_HUD_ACCENT", "").strip().lower()
    if raw:
        return raw
    return "violet" if is_outlaw() else "ultron"


def kokoro_voice() -> str:
    raw = os.environ.get("ULTRON_KOKORO_VOICE", "").strip()
    if raw:
        return raw
    return "bm_lewis" if is_outlaw() else "bm_george"


def speech_voice_id(configured: str = "") -> str:
    """Kokoro voice: env, then Outlaw default, then the SpeechConfig value."""
    raw = os.environ.get("ULTRON_KOKORO_VOICE", "").strip()
    if raw:
        return raw
    if is_outlaw() and (not configured or configured == "bm_george"):
        return "bm_lewis"
    return configured or "bm_george"


def identity_payload() -> dict[str, object]:
    """Fields the HUD reads from /v1/ultron/health. No secrets."""
    return {
        "assistant_name": assistant_name(),
        "wake_aliases": wake_aliases(),
        "hud_accent": hud_accent(),
        "kokoro_voice": kokoro_voice(),
        "brand": brand_letters(),
    }
