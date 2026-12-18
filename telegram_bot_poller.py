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

import httpx, json as _json, subprocess, threading
import app.main as m          # handlers, store, tg_state, tg_send (reads env at import)
from app.main import JobIn, REPO_RE, MODEL_RE

# ---------------- normal chat (LLM) ----------------
chat_history: dict[str, list] = {}   # chat_id -> [{role, content}] (capped)
CHAT_MODEL = os.getenv("CHAT_MODEL", "opencode/big-pickle")
SYSTEM = ("You are x_origin_bot, a friendly Telegram assistant linked to the apimaker "
          "remote-coding system. Answer normal chat normally and concisely (under ~350 words). "
          "For very long texts or files, suggest /run owner/repo <task> to create a file instead. "
          "If the user wants code created/fixed in a GitHub repo, tell them to use "
          "/run owner/repo <task> and name a model with /model.")
_chat_lock = threading.Lock()   # serialize: one opencode CLI chat at a time (avoids standalone-server contention)

def _http_chat(url, key, model, messages):
    r = httpx.post(url, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                   json={"model": model, "messages": messages}, timeout=120)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()

def _http_chat_stream(url, key, model, messages, on_delta):
    """Streaming chat completions: calls on_delta(cumulative_text) per chunk."""
    full = ""
    with httpx.stream("POST", url, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                      json={"model": model, "messages": messages, "stream": True}, timeout=180) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line.startswith("data:"): continue
            chunk = line[5:].strip()
            if chunk == "[DONE]": break
            try: delta = _json.loads(chunk)["choices"][0]["delta"].get("content") or ""
            except Exception: continue
            if delta:
                full += delta; on_delta(full)
    return full.strip()

def _cli_text(stdout: str) -> str:
    """Last text part from `opencode run --format json` event lines."""
    text = ""
    for line in stdout.splitlines():
        try: ev = _json.loads(line)
        except Exception: continue
        part = ev.get("part") or {}
        if ev.get("type") == "text" and part.get("text"): text = part["text"]
    return text.strip()

def _cli_chat(messages, model):
    """Fallback when no API key: local `opencode run` (works keyless for free models here)."""
    prompt = "\n".join(f"{x['role']}: {x['content']}" for x in messages)
    # Fresh cwd per call: a shared cwd lets the opencode session DB balloon until
    # compaction fails ("Compaction summary reached the output token limit").
    # History is already in the flattened prompt, so no session reuse is needed.
    import tempfile
    with tempfile.TemporaryDirectory(prefix="apimaker-chat-") as td:
        out = subprocess.run(["opencode", "run", "--standalone", "--format", "json", "--model", model, prompt],
                             cwd=td, capture_output=True, text=True, timeout=180)
    text = _cli_text(out.stdout)
    if out.returncode != 0 and not text:
        # opencode reports many failures as JSON events on stdout, not stderr — include both
        raise RuntimeError(f"opencode rc={out.returncode} stderr={out.stderr[-200:]!r} stdout_tail={out.stdout[-400:]!r}")
    if not text: raise RuntimeError(f"opencode returned no text (rc={out.returncode}) stdout_tail={out.stdout[-400:]!r}")
    return text

def _chat_once(messages, on_delta=None):
    def call(url, key, model):
        if on_delta:
            try: return _http_chat_stream(url, key, model, messages, on_delta)
            except Exception: return _http_chat(url, key, model, messages)  # streaming unsupported -> plain
        return _http_chat(url, key, model, messages)
    if os.getenv("OPENAI_API_KEY"):
        return call("https://api.openai.com/v1/chat/completions", os.environ["OPENAI_API_KEY"],
                    os.getenv("CHAT_MODEL_OPENAI", "gpt-4o-mini"))
    if os.getenv("GOOGLE_GENERATIVE_AI_API_KEY"):
        return call("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                    os.environ["GOOGLE_GENERATIVE_AI_API_KEY"],
                    os.getenv("CHAT_MODEL_GEMINI", "gemini-2.5-flash"))
    if os.getenv("OPENCODE_API_KEY"):
        return call("https://opencode.ai/zen/v1/chat/completions", os.environ["OPENCODE_API_KEY"],
                    "big-pickle" if CHAT_MODEL.startswith("opencode/") else CHAT_MODEL)
    return _cli_chat(messages, CHAT_MODEL)   # CLI emits only final text — caller shows progress edits meanwhile

def chat_reply(chat_id: str, text: str, on_progress=None) -> str:
    hist = chat_history.setdefault(chat_id, [])
    messages = [{"role": "system", "content": SYSTEM}] + hist + [{"role": "user", "content": text}]
    reply = None
    with _chat_lock:
        for attempt in (1, 2, 3):
            try:
                reply = _chat_once(messages, on_delta=on_progress); break
            except Exception as e:
                print(f"chat backend attempt {attempt} failed: {e}", flush=True)
    if reply is None:
        return ("Sorry, my chat brain is unavailable right now (backend error, tried 3 times). "
                "Please retry in a moment. Coding commands still work: /run owner/repo <task>, /model, /models, /status <job_id>.")
    hist.append({"role": "user", "content": text}); hist.append({"role": "assistant", "content": reply})
    del hist[:-20]  # keep last 20 messages (~10 turns)
    return reply

TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
API = f"https://api.telegram.org/bot{TG_TOKEN}"
ALLOWED = {s for s in os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "").split(",") if s}  # empty = open to all


def tg_send_msg(chat_id: str, text: str):
    """Send a message, return its message_id (for later edits) or None."""
    if not TG_TOKEN: return None
    r = httpx.post(f"{API}/sendMessage",
                   json={"chat_id": chat_id, "text": text[:4000], "parse_mode": "Markdown"}, timeout=30)
    if not r.json().get("ok"):   # e.g. Markdown parse error — retry as plain text, and log it
        print(f"sendMessage rejected ({r.text[:200]}); retrying plain", flush=True)
        r = httpx.post(f"{API}/sendMessage",
                       json={"chat_id": chat_id, "text": text[:4000]}, timeout=30)
        print(f"plain retry ok={r.json().get('ok')}", flush=True)
    return (r.json().get("result") or {}).get("message_id")

def tg_send(chat_id: str, text: str):
    tg_send_msg(chat_id, text)

def tg_edit_msg(chat_id: str, msg_id, text: str) -> bool:
    """Edit a previously sent message in place (live/streaming updates)."""
    if not TG_TOKEN or not msg_id: return False
    r = httpx.post(f"{API}/editMessageText",
                   json={"chat_id": chat_id, "message_id": msg_id, "text": text[:4000]}, timeout=30)
    return bool(r.json().get("ok"))


def watch_job(chat_id: str, job_id: str, interval=15, max_polls=240, send=None):
    """Post live progress for a /run job until it succeeds/fails (in a thread)."""
    send = send or tg_send
    auth = f"Bearer {os.getenv('API_TOKEN', '')}" if os.getenv("API_TOKEN") else None
    last, t0 = "queued", time.time()
    for _ in range(max_polls):
        time.sleep(interval)
        try:
            job = m.get_job(job_id, authorization=auth)
        except Exception as e:
            print(f"watch_job {job_id}: {e}", flush=True); continue
        st = job.get("status")
        elapsed = int(time.time() - t0)
        if st != last:
            if st == "running":
                send(chat_id, f"▶️ Job `{job_id}` running ({elapsed}s)\n{job.get('run_url') or ''}")
            elif st == "succeeded":
                link = job.get("pr_url") or job.get("branch_url") or job.get("run_url") or ""
                send(chat_id, f"✅ Job `{job_id}` succeeded in {elapsed}s\n{link}".strip())
                return
            elif st == "failed":
                send(chat_id, f"❌ Job `{job_id}` failed\n{job.get('error') or job.get('run_url') or ''}".strip())
                return
            last = st
        elif st == "running" and elapsed and elapsed % 75 < interval:  # ~75s heartbeat, no spam
            send(chat_id, f"⏳ Job `{job_id}` still running… {elapsed}s\n{job.get('run_url') or ''}".strip())
    send(chat_id, f"⏳ Job `{job_id}` still running after {int(time.time()-t0)}s — check /status {job_id}")


def handle_message(chat_id: str, text: str, send=None):
    """One Telegram message -> reply via send(chat_id, text). Returns reply or None."""
    custom_send = send is not None          # tests inject a fake sender: skip live-edit machinery
    send = send or tg_send
    if ALLOWED and chat_id not in ALLOWED:
        return None
    if text.startswith(("/start", "/help")):
        return send(chat_id, "Hello! I can chat normally, and I can also run coding jobs via OpenCode on GitHub.\n"
                     "Just send any message to chat.\n"
                     "`/run owner/repo <task>` — start a coding job (branch + PR when done)\n"
                     "`/model opencode/big-pickle` — pick coding model\n"
                     "`/models` — list all models\n"
                     "`/status <job_id>` — check a job")
    if text.startswith("/models"):
        lines = ["Free models — no API key needed (use with /model and /run):"] + [f"• {x}" for x in m.DEFAULT_MODELS] + \
                ["", f"Chat model: {CHAT_MODEL}", "Any provider/model#variant works — /model sets it per chat."]
        return send(chat_id, "\n".join(lines))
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
            send(chat_id, f"Job `{job['id']}` queued on {parts[1]} with {job['model']}.\n"
                          "I'll post live progress here as it runs. Check anytime: /status " + job["id"])
            if not custom_send and TG_TOKEN:
                threading.Thread(target=watch_job, args=(chat_id, job["id"]), daemon=True).start()
            return None
        except Exception as e:  # HTTPException or GitHubError
            return send(chat_id, f"Failed to start job: {getattr(e, 'detail', e)}")
    if text.startswith("/status"):
        parts = text.split(None, 1)
        job = m.store.get(parts[1].strip()) if len(parts) > 1 else None
        if not job:
            return send(chat_id, "Job not found. Usage: /status <job_id>")
        extra = job.get("pr_url") or job.get("run_url") or job.get("branch_url") or job.get("error") or ""
        return send(chat_id, f"Job `{job['id']}` on {job['repo']}: *{job['status']}*\n{extra}")
    # Plain text: normal conversation via LLM chat backend
    if TG_TOKEN:
        try: httpx.post(f"{API}/sendChatAction", json={"chat_id": chat_id, "action": "typing"}, timeout=10)
        except Exception: pass
    if custom_send or not TG_TOKEN:
        return send(chat_id, chat_reply(chat_id, text))
    # Live mode: placeholder message edited in place — streamed tokens when an
    # HTTP backend is used, elapsed-time progress while the CLI backend runs.
    mid = tg_send_msg(chat_id, "✍️ Thinking…")
    if not mid:
        return send(chat_id, chat_reply(chat_id, text))
    state = {"streamed": "", "last_edit": 0.0}
    def maybe_edit(txt):
        now = time.time()
        if now - state["last_edit"] >= 3:
            state["last_edit"] = now; tg_edit_msg(chat_id, mid, txt)
    def on_progress(cumulative):
        state["streamed"] = cumulative; maybe_edit(cumulative)
    stop = threading.Event()
    def heartbeat():
        t0 = time.time()
        while not stop.wait(5):
            if not state["streamed"]:
                maybe_edit(f"✍️ Thinking… ({int(time.time()-t0)}s)")
    hb = threading.Thread(target=heartbeat, daemon=True); hb.start()
    reply = chat_reply(chat_id, text, on_progress=on_progress)
    stop.set(); hb.join(timeout=6)
    tg_edit_msg(chat_id, mid, reply) or send(chat_id, reply)
    return None


def setup_bot():
    r = httpx.get(f"{API}/getMe", timeout=30).json()
    me = r.get("result", {})
    print(f"Bot: @{me.get('username')} ({me.get('first_name')}) id={me.get('id')}", flush=True)
    httpx.post(f"{API}/setMyCommands", json={"commands": [
        {"command": "run", "description": "Start an OpenCode job: /run owner/repo <task>"},
        {"command": "model", "description": "Show/set model: /model provider/model"},
        {"command": "status", "description": "Job status: /status <job_id>"},
        {"command": "models", "description": "List all models"},
        {"command": "start", "description": "What this bot does — or just chat normally"},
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
                    threading.Thread(target=handle_message, args=(chat_id, text), daemon=True).start()
        except Exception as e:
            print(f"poll error: {e}; retrying in 5s", flush=True); time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
