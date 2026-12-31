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

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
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
REPLY_CAP = 2000
SINCE_SKEW_S = 5
SOURCE = "outlaw_webhook"
PLACEHOLDER = "[answered by Outlaw]"
HISTORY_MAX = 3
_TOPIC_OK = re.compile(r"^[A-Za-z0-9_-]{32,64}$")
_TOPIC_FILE = "outlaw_reply_topic"
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MD_LINK = re.compile(r"\[(.*?)\]\(.*?\)")
_SIG_TAG = re.compile(r"^sig-[0-9a-f]{64}$")
_RECENT_REPLIES: dict[str, list[str]] = {}
_DELIVERED: dict[str, set[str]] = {}
_ROUTED: dict[str, list[dict[str, str]]] = {}
_ACL_DONE: set[str] = set()
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_WIN_PATH = re.compile(r"\b[A-Za-z]:\\[^\s\"']+")
_UNC_PATH = re.compile(r"\\\\[^\\\s\"']+\\[^\s\"']+")
_POSIX_PATH = re.compile(r"(?:/home/|/Users/)[^\s\"']+")
_ACL_SCRIPT = (
    "$p = $env:OUTLAW_ACL_PATH; "
    "$vals = @((Get-Acl -LiteralPath $p).Access | "
    "ForEach-Object { [string]$_.IdentityReference.Value }); "
    "ConvertTo-Json -InputObject $vals -Compress"
)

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


def webhook_https(url: str | None = None) -> bool:
    parsed = urlparse(url if url is not None else webhook_url())
    return parsed.scheme == "https" and bool(parsed.netloc)


def webhook_configured() -> bool:
    url = webhook_url()
    token = webhook_token()
    if not url or not token:
        return False
    if not webhook_https(url):
        logger.warning(
            "Outlaw webhook URL must be https (%s); using the local brain",
            safe_url(url),
        )
        return False
    return True


def active() -> bool:
    """Feature on and fully configured. Otherwise upstream brain path."""
    return route_enabled() and webhook_configured()


def safe_url(url: str) -> str:
    """Scheme and host only, for logs and errors."""
    parsed = urlparse(url or "")
    if parsed.scheme and parsed.hostname:
        return f"{parsed.scheme}://{parsed.hostname}"
    return "[hidden-url]"


def _stored_topic() -> str:
    try:
        return (get_config_dir() / _TOPIC_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def redact_secret(text: str) -> str:
    """Hide the webhook token, reply topic, and webhook URL path in logs/errors."""
    out = text or ""
    token = webhook_token()
    if token:
        out = out.replace(token, "[hidden]")
    topic = _stored_topic()
    if topic:
        out = out.replace(topic, "[hidden-topic]")
        out = out.replace(f"{NTFY_BASE}/{topic}", f"{NTFY_BASE}/[hidden-topic]")
    url = webhook_url()
    if url:
        out = out.replace(url, safe_url(url))
    try:
        from ultron.server.ultron_safety import redact

        out = redact(out)
    except Exception:
        pass
    return out


def _icacls(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["icacls", *args],
        check=False,
        capture_output=True,
        shell=False,
        text=True,
    )


def _windows_principal() -> str:
    """DOMAIN\\user from the environment, else the current token user."""
    domain = (os.environ.get("USERDOMAIN") or "").strip()
    user = (os.environ.get("USERNAME") or "").strip()
    if domain and user:
        return f"{domain}\\{user}"
    try:
        who = subprocess.run(
            ["whoami"],
            check=False,
            capture_output=True,
            shell=False,
            text=True,
        )
    except Exception as exc:
        logger.warning(
            "Could not read the current Windows user: %s",
            redact_secret(str(exc)),
        )
        return ""
    name = (who.stdout or "").strip()
    if who.returncode == 0 and name:
        return name
    logger.warning(
        "Could not read the current Windows user: %s",
        redact_secret(who.stderr or "whoami failed"),
    )
    return ""


def _identities_from_acl_json(payload: str) -> list[str]:
    """Read Get-Acl JSON. A lone identity is a JSON string, not an array."""
    raw = (payload or "").strip()
    if not raw or raw == "null":
        return []
    data = json.loads(raw)
    if isinstance(data, str):
        return [data] if data else []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("ACL JSON was not a list of identities")
    found: list[str] = []
    for item in data:
        if isinstance(item, str) and item:
            found.append(item)
        elif isinstance(item, dict):
            ident = item.get("IdentityReference") or item.get("value") or ""
            if isinstance(ident, dict):
                ident = ident.get("Value") or ""
            if ident:
                found.append(str(ident))
    return found


def _acl_identities(path) -> list[str]:
    env = os.environ.copy()
    env["OUTLAW_ACL_PATH"] = str(path)
    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            _ACL_SCRIPT,
        ],
        check=False,
        capture_output=True,
        shell=False,
        text=True,
        env=env,
    )
    if result.returncode != 0:
        detail = result.stderr or result.stdout or "Get-Acl failed"
        raise RuntimeError(detail)
    return _identities_from_acl_json(result.stdout or "")


def _restrict_user_file(path) -> None:
    """Best-effort owner-only access. chmod is a no-op on Windows."""
    key = str(path)
    if key in _ACL_DONE:
        return
    try:
        if sys.platform == "win32":
            principal = _windows_principal()
            if not principal:
                logger.warning("Could not restrict %s: no Windows user", path.name)
                return
            for args in (
                [str(path), "/inheritance:r"],
                [str(path), "/grant:r", f"{principal}:F"],
            ):
                result = _icacls(args)
                if result.returncode != 0:
                    detail = result.stderr or result.stdout or "icacls failed"
                    logger.warning(
                        "Could not restrict %s: %s",
                        path.name,
                        redact_secret(detail),
                    )
                    return
            try:
                identities = _acl_identities(path)
            except Exception as exc:
                logger.warning(
                    "Could not list ACLs for %s: %s",
                    path.name,
                    redact_secret(str(exc)),
                )
                return
            for other in identities:
                if other.casefold() == principal.casefold():
                    continue
                removed = _icacls([str(path), "/remove", other])
                if removed.returncode != 0:
                    detail = removed.stderr or removed.stdout or "icacls failed"
                    logger.warning(
                        "Could not remove an extra ACL on %s: %s",
                        path.name,
                        redact_secret(detail),
                    )
                    return
            _ACL_DONE.add(key)
        else:
            os.chmod(path, 0o600)
            _ACL_DONE.add(key)
    except Exception as exc:
        logger.warning("Could not restrict %s: %s", path.name, redact_secret(str(exc)))


def reply_topic() -> str:
    """One topic per install, stored with user-only permissions."""
    home = get_config_dir()
    home.mkdir(parents=True, exist_ok=True)
    path = home / _TOPIC_FILE
    try:
        existing = path.read_text(encoding="utf-8").strip()
        if _TOPIC_OK.match(existing):
            _restrict_user_file(path)
            keys = home / "cloud-keys.env"
            if keys.is_file():
                _restrict_user_file(keys)
            return existing
    except OSError:
        pass
    topic = secrets.token_urlsafe(36)
    topic = re.sub(r"[^A-Za-z0-9_-]", "A", topic)[:48]
    if len(topic) < 32:
        topic = (topic + secrets.token_hex(16))[:48]
    path.write_text(topic + "\n", encoding="utf-8")
    _restrict_user_file(path)
    keys = home / "cloud-keys.env"
    if keys.is_file():
        _restrict_user_file(keys)
    try:
        if sys.platform != "win32":
            os.chmod(home, 0o700)
    except OSError:
        pass
    return topic


def reply_signature(request_id: str, message: str, token: str | None = None) -> str:
    """Lowercase HMAC-SHA256 hex of request_id + newline + message."""
    key = (token if token is not None else webhook_token()).encode("utf-8")
    payload = f"{request_id}\n{message}".encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def _tags(msg: dict[str, Any]) -> list[str]:
    raw = msg.get("tags") or []
    if isinstance(raw, str):
        return [p.strip() for p in raw.split(",") if p.strip()]
    if isinstance(raw, list):
        return [str(t) for t in raw]
    return []


def signature_ok(msg: dict[str, Any], request_id: str, message: str) -> bool:
    expected = f"sig-{reply_signature(request_id, message)}"
    for tag in _tags(msg):
        if not _SIG_TAG.fullmatch(tag):
            continue
        if hmac.compare_digest(tag.encode("ascii"), expected.encode("ascii")):
            return True
    return False


def sanitize_reply(text: str) -> str:
    """Cap length and strip controls, format chars, brackets, and markdown."""
    cleaned = _CTRL.sub("", text or "")
    cleaned = cleaned.replace("<think>", "").replace("</think>", "")
    cleaned = "".join(
        ch for ch in cleaned if ch not in "<>" and unicodedata.category(ch) != "Cf"
    )
    cleaned = _MD_LINK.sub(r"\1", cleaned)
    cleaned = re.sub(r"[*_#`>~]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:REPLY_CAP]


def ingest_reply(raw: str) -> dict[str, str]:
    """Verified webhook text, flagged before any spoken filler is added."""
    return {"text": sanitize_reply(raw), "source": SOURCE}


def flagged(msg: dict[str, Any] | None) -> bool:
    return bool(msg) and msg.get("source") == SOURCE


def normalize_reply(text: str) -> str:
    """Compare replies after whitespace, case, and a leading filler."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    cleaned = re.sub(r"(?i)^on it\.\s*", "", cleaned).strip()
    return cleaned.casefold()


def delivered_reply(conv: str, text: str) -> bool:
    key = normalize_reply(text)
    return bool(key) and key in _DELIVERED.get(conv, set())


def for_local_model(
    messages: list[dict[str, Any]], conv: str = ""
) -> list[dict[str, Any]]:
    """Drop webhook replies from local tool-model context.

    A client ``source`` tag can add the flag. It cannot clear a reply the
    server already delivered after HMAC verification.
    """
    out: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content") if isinstance(msg.get("content"), str) else ""
        remembered = msg.get("role") == "assistant" and delivered_reply(conv, content)
        if flagged(msg) or remembered:
            out.append({"role": msg.get("role") or "assistant", "content": PLACEHOLDER})
        else:
            copied = {k: v for k, v in msg.items() if k != "source"}
            out.append(copied)
    return out


def remember_reply(conv: str, text: str) -> None:
    bucket = _RECENT_REPLIES.setdefault(conv, [])
    bucket.append(text)
    _RECENT_REPLIES[conv] = bucket[-8:]
    key = normalize_reply(text)
    if conv and key:
        _DELIVERED.setdefault(conv, set()).add(key)


def is_forwarded_echo(conv: str, said: str) -> bool:
    """True when the user message exactly repeats a recent webhook reply."""
    heard = (said or "").strip()
    return bool(heard) and heard in _RECENT_REPLIES.get(conv, [])


def _clip(text: str) -> str:
    try:
        from ultron.server.ultron_safety import HIDDEN, redact

        text = redact(text or "")
    except Exception:
        HIDDEN = "[hidden]"
        text = text or ""
    text = redact_secret(text)
    text = _EMAIL.sub(HIDDEN, text)
    text = _UNC_PATH.sub(HIDDEN, text)
    text = _WIN_PATH.sub(HIDDEN, text)
    text = _POSIX_PATH.sub(HIDDEN, text)
    return text[:REPLY_CAP]


def remember_routed(conv: str, question: str, answer: str) -> None:
    """Keep the last verified routed pairs for this session only."""
    if not conv or not question or not answer:
        return
    bucket = _ROUTED.setdefault(conv, [])
    bucket.append({"q": question, "a": answer})
    _ROUTED[conv] = bucket[-HISTORY_MAX:]


def routed_history(conv: str) -> list[dict[str, str]]:
    """Oldest-first webhook history, redacted and capped. Empty means omit."""
    out: list[dict[str, str]] = []
    for pair in _ROUTED.get(conv, []):
        q, a = _clip(pair.get("q", "")), _clip(pair.get("a", ""))
        if q and a:
            out.append({"q": q, "a": a})
    return out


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


def _ntfy_messages(
    topic: str, timeout: float, since: int | None = None
) -> Iterator[dict[str, Any]]:
    url = f"{NTFY_BASE}/{topic}/json"
    if since is not None:
        url = f"{url}?since={int(since)}"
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
    subscribe: Callable[..., Iterator[dict[str, Any]]] | None = None,
    post: Callable[..., Any] | None = None,
    conv: str = "",
) -> str:
    """POST the webhook and wait for the matching signed ntfy reply."""
    url = webhook_url()
    token = webhook_token()
    if not url or not token:
        raise RuntimeError("Outlaw webhook is not configured")
    if not webhook_https(url):
        raise RuntimeError(
            redact_secret(f"Outlaw webhook URL must be https ({safe_url(url)})")
        )

    topic = reply_topic()
    request_id = str(uuid.uuid4())
    since = int(time.time()) - SINCE_SKEW_S
    body: dict[str, Any] = {
        "kind": "ultron_ask",
        "request_id": request_id,
        "text": _clip(text),
        "reply_topic": topic,
    }
    history = routed_history(conv)
    if history:
        body["history"] = history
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
            stream = (subscribe or _ntfy_messages)(topic, timeout, since)
            for msg in stream:
                if msg.get("event") == "open":
                    ready.set()
                    continue
                if not ready.is_set():
                    # Ignore anything that arrives before the stream is open.
                    continue
                title = str(msg.get("title") or "")
                if title != request_id:
                    continue
                if msg.get("event") not in (None, "message"):
                    continue
                raw = str(msg.get("message") or "")
                if not signature_ok(msg, request_id, raw):
                    logger.info("Ignored unsigned or mis-signed Outlaw reply")
                    continue
                ingested = ingest_reply(raw)
                reply = ingested["text"]
                if reply:
                    got["text"] = reply
                    got["source"] = ingested["source"]
                    return
        except Exception as exc:
            error.append(redact_secret(str(exc)))
        finally:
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
            remember_routed(conv, text, got["text"])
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
        remember_routed(conv, text, got["text"])
        return got["text"]
    if error:
        logger.warning("Outlaw ntfy wait failed: %s", error[0])
    return APOLOGY


def speak_answer(text: str, conv: str = "") -> Iterator[Any]:
    """Yield a filler if the webhook is slow, then the spoken reply."""
    filler_needed = threading.Event()
    finished = threading.Event()
    result: dict[str, str] = {}

    def on_filler() -> None:
        filler_needed.set()

    def run() -> None:
        try:
            result["text"] = ask(text, on_filler=on_filler, conv=conv)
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
    reply = result.get("text") or APOLOGY
    if reply and reply != APOLOGY:
        if conv:
            remember_reply(conv, reply)
        yield {"type": "source", "source": SOURCE}
    yield reply
