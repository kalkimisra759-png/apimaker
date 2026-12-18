#!/usr/bin/env python3
"""
Telegram front-end for apimaker — long-polling mode.

Use this when the API has no public HTTPS URL (webhook mode in app/main.py
needs one). Polling needs no inbound port: this process calls the Telegram
Bot API getUpdates loop and turns chat commands into OpenCode jobs by
reusing app.main.create_and_dispatch (same GitHub dispatch + job store).

Open to all chats by default. Set TELEGRAM_ALLOWED_CHAT_IDS=123,456 in .env
to restrict to specific chat ids.

Run:  python3 telegram_bot_poller.py
Env:  loaded from ./.env if present (simple KEY=VAL parser), else process env.
      TELEGRAM_BOT_TOKEN (required), GITHUB_TOKEN/OWNER/REPO, etc. — see .env.example
"""
import os, sys, time

def _load_dotenv(path=".env"):
    if not os.path.exists(path): return
    for line in open(path):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

_load_dotenv()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx
import app.main as m          # handlers, store, tg_state, tg_send (reads env at import)
from app.main import JobIn, REPO_RE, MODEL_RE

TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
API = f"https://api.telegram.org/bot{TG_TOKEN}"
ALLOWED = {s for s in os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "").split(",") if s}  # empty = open to all


def tg_send(chat_id: str, text: str):
    if not TG_TOKEN: return
    payload = {"chat_id": chat_id, "text": text[:4000], "parse_mode": "Markdown"}
    r = httpx.post(f"{API}/sendMessage", json=payload, timeout=30)
    if not r.json().get("ok"):   # e.g. Markdown parse error — retry as plain text, and log it
        print(f"sendMessage rejected ({r.text[:200]}); retrying plain", flush=True)
        r = httpx.post(f"{API}/sendMessage",
                       json={"chat_id": chat_id, "text": text[:4000]}, timeout=30)
        print(f"plain retry ok={r.json().get('ok')}", flush=True)


def handle_message(chat_id: str, text: str, send=None):
    """One Telegram message -> reply via send(chat_id, text). Returns reply or None."""
    send = send or tg_send
    if ALLOWED and chat_id not in ALLOWED:
        return None
    if text.startswith(("/start", "/help")):
        return send(chat_id, "Remote OpenCode bot — open to everyone.\n"
                     "`/model provider/model` — pick the coding model\n"
                     "`/run owner/repo <task>` — start a GitHub Actions OpenCode job\n"
                     "`/status <job_id>` — check a job (branch + PR link when done)")
    if text.startswith("/model"):
        parts = text.split(None, 1)
        if len(parts) < 2:
            return send(chat_id, f"Current model: {m.tg_state.get(chat_id, m.DEFAULT_MODEL)}\nUsage: /model provider/model")
        cand = parts[1].strip()
        if cand == "provider/model":
            return send(chat_id, "That's the placeholder format, not a real model. "
                         "Use e.g. /model opencode/big-pickle (free), /model anthropic/claude-sonnet-4-5, /model google/gemini-2.5-pro")
        if MODEL_RE.match(cand):
            m.tg_state[chat_id] = cand
            return send(chat_id, f"Model set: {cand}")
        return send(chat_id, "Model must look like provider/model[#variant], e.g. opencode/big-pickle")
    if text.startswith("/run"):
        parts = text.split(None, 2)
        if len(parts) < 3 or not REPO_RE.match(parts[1]):
            return send(chat_id, "Usage: /run owner/repo <task prompt>\nExample: /run kalkimisra759-png/apimaker add a HELLO.md file")
        try:
            job = m.create_and_dispatch(JobIn(
                repo=parts[1], prompt=parts[2],
                model=m.tg_state.get(chat_id, m.DEFAULT_MODEL), client="telegram"))
            return send(chat_id, f"Job `{job['id']}` queued on {parts[1]} with {job['model']}.\nCheck: /status {job['id']}")
        except Exception as e:  # HTTPException or GitHubError
            return send(chat_id, f"Failed to start job: {getattr(e, 'detail', e)}")
    if text.startswith("/status"):
        parts = text.split(None, 1)
        job = m.store.get(parts[1].strip()) if len(parts) > 1 else None
        if not job:
            return send(chat_id, "Job not found. Usage: /status <job_id>")
        extra = job.get("pr_url") or job.get("run_url") or job.get("branch_url") or job.get("error") or ""
        return send(chat_id, f"Job `{job['id']}` on {job['repo']}: *{job['status']}*\n{extra}")
    # Plain text (questions, greetings): never stay silent — explain what the bot does
    return send(chat_id, "I run coding jobs on GitHub via OpenCode — I don't chat or answer general questions. "
                 "To create/fix code or files in a repo, send:\n"
                 "/run owner/repo <task>\n"
                 "e.g. /run kalkimisra759-png/apimaker write a short note file explaining speech synthesis in SPEECH.md\n"
                 "Commands: /model (pick model) /status <job_id> /start (help)")


def setup_bot():
    r = httpx.get(f"{API}/getMe", timeout=30).json()
    me = r.get("result", {})
    print(f"Bot: @{me.get('username')} ({me.get('first_name')}) id={me.get('id')}", flush=True)
    httpx.post(f"{API}/setMyCommands", json={"commands": [
        {"command": "run", "description": "Start an OpenCode job: /run owner/repo <task>"},
        {"command": "model", "description": "Show/set model: /model provider/model"},
        {"command": "status", "description": "Job status: /status <job_id>"},
        {"command": "start", "description": "What this bot does"},
    ]}, timeout=30)
    httpx.post(f"{API}/setDescription", json={
        "description": "Remote OpenCode: send /run owner/repo <task> and watch code, text or images get created in a GitHub PR. Model selectable per chat with /model."}, timeout=30)
    # polling and webhook are mutually exclusive — drop any webhook so getUpdates works
    httpx.get(f"{API}/deleteWebhook", timeout=30)
    print(f"Polling started. Open to all chats: {not ALLOWED} (allowed set: {sorted(ALLOWED) or 'ALL'})", flush=True)


def main():
    if not TG_TOKEN:
        print("TELEGRAM_BOT_TOKEN is empty — set it in .env", file=sys.stderr); return 2
    setup_bot()
    offset = None
    while True:
        try:
            params = {"timeout": 30, "allowed_updates": ["message"]}
            if offset is not None: params["offset"] = offset
            r = httpx.get(f"{API}/getUpdates", params=params, timeout=40)
            for u in r.json().get("result", []):
                offset = u["update_id"] + 1
                msg = u.get("message") or {}
                chat_id = str((msg.get("chat") or {}).get("id", ""))
                text = (msg.get("text") or "").strip()
                if chat_id and text:
                    print(f"[{chat_id}] {text[:120]}", flush=True)
                    handle_message(chat_id, text)
        except Exception as e:
            print(f"poll error: {e}; retrying in 5s", flush=True); time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
