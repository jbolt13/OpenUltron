"""Optional Outlaw brain routing: local PC commands stay here, else a webhook.

Gated by ``OUTLAW_ROUTE=1`` (default off). When the webhook URL or token is
missing, the existing local/cloud brain is used unchanged.

Decision (see docs/outlaw-makeover.md):
1. Instant-command match -> local.
2. Pilot request while Pilot is available -> local.
3. Quick local-model probe with tools: a local PC/desktop/browser/media tool
   call -> local (the existing brain then runs it).
4. Otherwise POST the captain webhook and speak the ntfy reply.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlparse

import httpx

from ultron.core.paths import get_config_dir

logger = logging.getLogger(__name__)

FILLER = "On it."
TIMEOUT_S = 90.0
FILLER_AFTER_S = 2.0
APOLOGY = "Sorry, I couldn't get an answer in time."
NTFY_BASE = "https://ntfy.sh"
_TOPIC_OK = re.compile(r"^[A-Za-z0-9_-]{32,64}$")
_TOPIC_FILE = "outlaw_reply_topic"

# Tools that act on this PC. A probe that returns one of these stays local.
LOCAL_TOOLS = frozenset(
    {
        "open_app",
        "close_app",
        "open_website",
        "system_status",
        "clean_temp_files",
        "startup_apps",
        "set_startup_app",
        "media_control",
        "set_brightness",
        "find_files",
        "open_file",
        "move_file",
        "read_clipboard",
        "lock_pc",
        "power",
        "read_screen",
        "desktop_elements",
        "desktop_click",
        "desktop_point",
        "desktop_scroll",
        "desktop_drag",
        "desktop_type",
        "desktop_keys",
        "browser_open",
        "browser_read",
        "browser_click",
        "browser_type",
        "browser_key",
        "browser_devtools",
        "remember",
        "forget",
        "recall",
        "set_reminder",
        "list_reminders",
        "cancel_reminder",
        "look",
        "pilot",
    }
)

_LOCAL_PHRASE = re.compile(
    r"\b(open|close|launch|quit|volume|mute|unmute|pause|play|skip|next track|"
    r"brightness|lock (the )?(pc|computer)|screenshot|pilot)\b",
    re.I,
)


def _truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def route_enabled() -> bool:
    return _truthy("OUTLAW_ROUTE")


def _keys_file() -> dict[str, str]:
    path = get_config_dir() / "cloud-keys.env"
    keys: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return keys
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        val = v.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        keys[k.strip()] = val
    return keys


def webhook_url() -> str:
    return (
        os.environ.get("OUTLAW_WEBHOOK_URL", "").strip()
        or _keys_file().get("OUTLAW_WEBHOOK_URL", "").strip()
    )


def webhook_token() -> str:
    return (
        os.environ.get("OUTLAW_WEBHOOK_TOKEN", "").strip()
        or _keys_file().get("OUTLAW_WEBHOOK_TOKEN", "").strip()
    )


def webhook_configured() -> bool:
    return bool(webhook_url() and webhook_token())


def active() -> bool:
    """Feature on and fully configured. Otherwise upstream brain path."""
    return route_enabled() and webhook_configured()


def redact_secret(text: str) -> str:
    """Hide the webhook token in logs and error strings."""
    out = text or ""
    token = webhook_token()
    if token:
        out = out.replace(token, "[hidden]")
    try:
        from ultron.server.ultron_safety import redact

        out = redact(out)
    except Exception:
        pass
    return out


def reply_topic() -> str:
    """One topic per install, stored with user-only permissions."""
    home = get_config_dir()
    home.mkdir(parents=True, exist_ok=True)
    path = home / _TOPIC_FILE
    try:
        existing = path.read_text(encoding="utf-8").strip()
        if _TOPIC_OK.match(existing):
            return existing
    except OSError:
        pass
    topic = secrets.token_urlsafe(36)
    topic = re.sub(r"[^A-Za-z0-9_-]", "A", topic)[:48]
    if len(topic) < 32:
        topic = (topic + secrets.token_hex(16))[:48]
    path.write_text(topic + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
        os.chmod(home, 0o700)
    except OSError:
        pass
    return topic


def decide(
    said: str,
    *,
    instant: bool = False,
    pilot: bool = False,
    tool_names: list[str] | None = None,
    configured: bool | None = None,
    enabled: bool | None = None,
) -> str:
    """Return ``local`` or ``webhook``. Pure enough to unit-test."""
    if enabled is None:
        enabled = route_enabled()
    if configured is None:
        configured = webhook_configured()
    if not enabled or not configured:
        return "local"
    if instant or pilot:
        return "local"
    if tool_names:
        if any(n in LOCAL_TOOLS for n in tool_names):
            return "local"
        return "webhook"
    if _LOCAL_PHRASE.search(said or ""):
        return "local"
    return "webhook"


def probe_tool_names(said: str) -> list[str]:
    """Ask the current brain which tools it wants for this request."""
    from ultron.server import ultron_brain as brain

    try:
        msg = brain._chat(
            [
                {
                    "role": "system",
                    "content": (
                        "You route one user request. If it is a local PC action "
                        "(open/close an app, volume, media, files, screen, desktop "
                        "or browser control, Pilot, reminders, memory), call the "
                        "matching tool. If it is a general question or a task those "
                        "tools cannot do, do not call a tool: reply with FORWARD."
                    ),
                },
                {"role": "user", "content": said},
            ],
            tools=True,
        )
    except Exception as exc:
        logger.warning("Outlaw local probe failed: %s", redact_secret(str(exc)))
        return []
    names: list[str] = []
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") if isinstance(call, dict) else None
        name = ""
        if isinstance(fn, dict):
            name = str(fn.get("name") or "")
        elif isinstance(call, dict):
            name = str(call.get("name") or "")
        if name:
            names.append(name)
    if not names:
        names.extend(
            c.get("function", {}).get("name", "")
            for c in brain._text_tool_calls(msg.get("content") or "")
            if isinstance(c, dict)
        )
        names = [n for n in names if n]
    return names


def _ntfy_messages(topic: str, timeout: float) -> Iterator[dict[str, Any]]:
    url = f"{NTFY_BASE}/{topic}/json"
    deadline = time.monotonic() + timeout
    with httpx.stream(
        "GET",
        url,
        timeout=httpx.Timeout(timeout, connect=10.0, read=timeout),
    ) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if time.monotonic() > deadline:
                return
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                yield data


def ask(
    text: str,
    *,
    timeout: float = TIMEOUT_S,
    filler_after: float = FILLER_AFTER_S,
    on_filler: Callable[[], None] | None = None,
    subscribe: Callable[[str, float], Iterator[dict[str, Any]]] | None = None,
    post: Callable[..., Any] | None = None,
) -> str:
    """POST the webhook and wait for the matching ntfy reply."""
    url = webhook_url()
    token = webhook_token()
    if not url or not token:
        raise RuntimeError("Outlaw webhook is not configured")
    parsed = urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise RuntimeError("Outlaw webhook URL is invalid")

    topic = reply_topic()
    request_id = str(uuid.uuid4())
    body = {
        "kind": "ultron_ask",
        "request_id": request_id,
        "text": text,
        "reply_topic": topic,
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    got: dict[str, str] = {}
    error: list[str] = []
    ready = threading.Event()
    done = threading.Event()

    def listen() -> None:
        try:
            stream = (subscribe or _ntfy_messages)(topic, timeout)
            ready.set()
            for msg in stream:
                title = str(msg.get("title") or "")
                if title != request_id:
                    continue
                if msg.get("event") not in (None, "message"):
                    continue
                reply = str(msg.get("message") or "").strip()
                if reply:
                    got["text"] = reply
                    return
        except Exception as exc:
            error.append(redact_secret(str(exc)))
        finally:
            ready.set()
            done.set()

    worker = threading.Thread(target=listen, daemon=True, name="outlaw-ntfy")
    worker.start()
    if not ready.wait(timeout=min(10.0, timeout)):
        raise RuntimeError("Outlaw reply channel did not start")

    poster = post or httpx.post
    try:
        resp = poster(url, json=body, headers=headers, timeout=30.0)
        if hasattr(resp, "raise_for_status"):
            resp.raise_for_status()
    except Exception as exc:
        raise RuntimeError(redact_secret(f"Outlaw webhook failed: {exc}")) from None

    started = time.monotonic()
    filler_sent = False
    while time.monotonic() - started < timeout:
        if got.get("text"):
            return got["text"]
        if done.is_set() and not got.get("text"):
            break
        if (
            not filler_sent
            and on_filler is not None
            and time.monotonic() - started >= filler_after
        ):
            filler_sent = True
            on_filler()
        time.sleep(0.05)
    if got.get("text"):
        return got["text"]
    if error:
        logger.warning("Outlaw ntfy wait failed: %s", error[0])
    return APOLOGY


def speak_answer(text: str) -> Iterator[str]:
    """Yield a filler if the webhook is slow, then the spoken reply."""
    chunks: list[str] = []
    filler_needed = threading.Event()
    finished = threading.Event()
    result: dict[str, str] = {}

    def on_filler() -> None:
        filler_needed.set()

    def run() -> None:
        try:
            result["text"] = ask(text, on_filler=on_filler)
        except Exception as exc:
            logger.warning("Outlaw webhook ask failed: %s", redact_secret(str(exc)))
            result["text"] = APOLOGY
        finally:
            finished.set()

    threading.Thread(target=run, daemon=True, name="outlaw-ask").start()
    while not finished.wait(timeout=0.05):
        if filler_needed.is_set() and "filler" not in result:
            result["filler"] = "1"
            yield FILLER + " "
    if filler_needed.is_set() and "filler" not in result:
        yield FILLER + " "
    yield result.get("text") or APOLOGY
    del chunks
