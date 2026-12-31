# Outlaw makeover

Optional, off-by-default switches that rename the assistant and, when enabled,
forward general questions to a captain webhook. Upstream defaults stay Ultron
with local/cloud brain routing unchanged.

## Environment

Put secrets in `cloud-keys.env` under `OPENJARVIS_HOME` (default `~/.openjarvis`).
Never commit real tokens.

| Variable | Default | Purpose |
|---|---|---|
| `ULTRON_ASSISTANT_NAME` | `Ultron` | HUD title/brand, spoken self-name, tray/orb label, wake word |
| `ULTRON_WAKE_ALIASES` | empty | Extra comma-separated wake phrases |
| `ULTRON_HUD_ACCENT` | `ultron` (`violet` when the name is Outlaw) | HUD theme swatch |
| `ULTRON_KOKORO_VOICE` | `bm_george` (`bm_lewis` when the name is Outlaw) | Local Kokoro voice |
| `OUTLAW_ROUTE` | unset / off | `1` enables webhook routing |
| `OUTLAW_WEBHOOK_URL` | empty | Captain webhook, e.g. `https://hooks.example/outlaw` |
| `OUTLAW_WEBHOOK_TOKEN` | empty | Bearer token; read from env or `cloud-keys.env` only |
| `OLLAMA_CONTEXT_LENGTH` | Ollama default | Server context window; set `16384` on a 16 GB GPU with the tool list |
| `ULTRON_NUM_CTX` | `8192` | Native `/api/chat` context; also sent as `options.num_ctx` on local Ollama `/v1` |

Wake aliases when the name is Outlaw: `Outlaw`, `outlaws`, `out law`, `out-law`,
`outlow`, plus `Ultron` and the existing Ultron mishearings.

## Routing (`OUTLAW_ROUTE=1`)

1. Instant commands (time, volume, media, open well-known apps, Pilot on/off, …) stay local.
2. An active Pilot request stays local.
3. A quick local-model probe with tools: if it returns a local PC/desktop/browser/media/memory tool, the existing brain runs it.
4. Otherwise the text is POSTed to `OUTLAW_WEBHOOK_URL` (https only) as
   `{"kind":"ultron_ask","request_id":"<uuid>","text":"...","reply_topic":"..."}`.
   When this session already has verified routed pairs, the body also includes
   optional `"history"`: up to 3 objects `{"q":"...","a":"..."}`, oldest first.
   That history is sent to Outlaw so a follow-up has the last routed turns.
   The server webhook client builds it from an in-memory ring (cleared on
   restart). Before send, `text` and each history string are redacted with the
   existing secret redaction, plus email addresses, Windows drive paths
   (`C:\...`), UNC paths (`\\server\...`), and POSIX paths under `/home/` or
   `/Users/`. Each string is capped at 2000 characters. The field is omitted
   when empty. History is not taken from the local model context.
   Subscribe to `https://ntfy.sh/<reply_topic>/json?since=<unix>` **before**
   posting, and wait for the stream `open` event. `since` is the request start
   minus a few seconds so a fast reply is not lost. One `reply_topic` is stored
   per install in `OPENJARVIS_HOME/outlaw_reply_topic` (mode 0600; on Windows,
   icacls owner-only, once per file).
5. The reply is plain text on that topic with `X-Title` = `request_id` and
   `X-Tags: sig-<hex>`, where hex is lowercase
   `HMAC-SHA256(key=OUTLAW_WEBHOOK_TOKEN, message=request_id + "\n" + message)`.
   In the ntfy JSON event the tag is `tags: ["sig-<hex>"]`. A tag is accepted
   only when it matches `^sig-[0-9a-f]{64}$`. Unsigned or mis-signed messages
   are ignored. The spoken reply is capped at 2000 characters; control
   characters, Unicode format characters, angle brackets, and markdown are
   stripped. Only an HMAC-verified reply is stored in the follow-up ring.
6. If the reply takes longer than about 2 s, speak `On it.` once. Time out at
   about 90 s with a short apology.
7. If the URL or token is missing, or the URL is not https, routing stays on
   the existing brain.

The webhook token, reply topic, and webhook URL path are never logged; errors
keep only the URL scheme and host.

A verified webhook reply is ingested as `{text, source: "outlaw_webhook"}`
before any filler is prepended. Desktop and HUD history store that `source`
field on the entry. The server also remembers the normalized text of each
HMAC-verified reply it delivered, per conversation. An assistant turn whose
text matches that record, including after an `On it.` filler prefix, is
treated as `outlaw_webhook` even if the client omitted `source`. A client
`source` tag can add the flag and cannot remove it. The HUD transcript can
still show the reply. Messages built for the local tool-capable model replace
a flagged entry with `[answered by Outlaw]`. Tool and Pilot calls are refused
when the latest user message is provenance-flagged or empty. A user message
that exactly repeats a recent webhook reply is ignored. Later user words are
trusted.

## Ollama `/v1` context

`ULTRON_PROVIDER=custom` talks to Ollama's OpenAI-compatible `/v1/chat/completions`.
Official Ollama docs say that path has no standard `num_ctx` field. Set
`OLLAMA_CONTEXT_LENGTH=16384` on the Ollama service so the tool list plus history
fit. This tree also attaches `options.num_ctx` (clamped to 2048–32768) only
when the chat URL host is `127.0.0.1`, `localhost`, or `::1` and the port is 11434.

## Example `cloud-keys.env` (placeholders)

```
ULTRON_ASSISTANT_NAME=Outlaw
ULTRON_PROVIDER=custom
ULTRON_API_BASE=http://127.0.0.1:11434/v1
ULTRON_BRAIN_MODEL=qwen3.5:9b
OUTLAW_ROUTE=1
OUTLAW_WEBHOOK_URL=https://hooks.example/outlaw
OUTLAW_WEBHOOK_TOKEN=replace-me
ULTRON_KOKORO_VOICE=bm_lewis
ULTRON_HUD_ACCENT=violet
OLLAMA_CONTEXT_LENGTH=16384
ULTRON_DISABLE_BUGBOUNTY=1
OPENJARVIS_NO_UPDATE_CHECK=1
```
