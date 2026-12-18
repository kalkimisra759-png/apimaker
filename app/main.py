"""
Wire API -> GitHub Actions (Linux runner) -> OpenCode edits a target repo.

Any HTTP client can use it: curl, Hermes agent (tool call), another coding
tool, or the built-in Telegram webhook. The API server itself never runs
code; it dispatches .github/workflows/opencode.yml and tracks the job.
Docs: GET /docs (OpenAPI), GET /v1/models.
"""
import os, re, threading, time
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field
import httpx

from app.store import Store
from app.github_client import GitHubClient, GitHubError

API_TOKEN = os.getenv("API_TOKEN", "")
CALLBACK_SECRET = os.getenv("CALLBACK_SECRET", "")
DEFAULT_MODEL = os.getenv("DEFAULT_MODEL", "opencode/big-pickle")
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")

store = Store(os.getenv("JOBS_DB", "jobs.db"))
gh = GitHubClient()
app = FastAPI(title="apimaker — remote OpenCode over GitHub Actions", version="1.0.0")

REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
MODEL_RE = re.compile(r"^[\w.-]+/[\w./-]+(#[\w.-]+)?$")
BRANCH_RE = re.compile(r"^[\w./-]+$")

# Free models only (from `opencode models`, no provider key needed)
DEFAULT_MODELS = [
    "opencode/big-pickle",
    "opencode/deepseek-v4.1-flash-free",
    "opencode/flint-v1.1-free",
    "opencode/hy4-flash-free",
    "opencode/iceman-free",
    "opencode/mimo-v2.6-flash-free",
    "opencode/muse-ember-1.1-free",
    "opencode/nemotron-3.5-lightning-free",
    "opencode/nemotron-3.5-super-vl-free",
    "opencode/subq-savant-1.4-free",
]

def require_token(authorization: str | None):
    if API_TOKEN and authorization != f"Bearer {API_TOKEN}":
        raise HTTPException(401, "bad or missing API token")

class JobIn(BaseModel):
    repo: str = Field(description="owner/name of repo OpenCode will edit")
    prompt: str = Field(min_length=1, max_length=20000)
    model: str = DEFAULT_MODEL
    ref: str = "main"
    branch: str | None = None
    open_pr: bool = True
    image_prompt: str | None = Field(None, max_length=2000,
        description="If set, generate this image (OpenAI Images, needs OPENAI_API_KEY secret) and commit it into the repo")
    image_file: str = "generated-image.png"
    image_model: str = "gpt-image-1"
    client: str = "api"          # api | telegram | hermes | ...

class CallbackIn(BaseModel):
    status: str                  # succeeded | failed
    branch_url: str | None = None
    pr_url: str | None = None
    error: str | None = None

def create_and_dispatch(payload: JobIn) -> dict:
    if not REPO_RE.match(payload.repo): raise HTTPException(422, "repo must be owner/name")
    if not MODEL_RE.match(payload.model): raise HTTPException(422, "model must be provider/model[#variant]")
    if payload.branch and not BRANCH_RE.match(payload.branch): raise HTTPException(422, "bad branch")
    if not re.fullmatch(r"[\w./-]+\.(png|jpg|jpeg|webp)", payload.image_file) or ".." in payload.image_file:
        raise HTTPException(422, "image_file must be a plain .png/.jpg/.webp path without '..'")
    job = store.create(repo=payload.repo, ref=payload.ref, branch=payload.branch,
                       model=payload.model, prompt=payload.prompt, client=payload.client)
    inputs = {
        "job_id": job["id"], "target_repo": payload.repo, "target_ref": payload.ref,
        "prompt": payload.prompt, "model": payload.model,
        "branch": payload.branch or f"opencode/{job['id']}",
        "open_pr": "true" if payload.open_pr else "false",
        "callback_url": f"{PUBLIC_BASE_URL}/v1/jobs/{job['id']}/callback" if PUBLIC_BASE_URL else "",
        "image_prompt": payload.image_prompt or "",
        "image_file": payload.image_file,
        "image_model": payload.image_model,
    }
    store.update(job["id"], branch=inputs["branch"])
    try:
        gh.dispatch(inputs)
    except GitHubError as e:
        store.update(job["id"], status="failed", error=str(e))
        raise HTTPException(502, f"GitHub dispatch failed: {e}")
    store.update(job["id"], status="dispatched")
    threading.Thread(target=gh.attach_run, args=(job["id"], store, time.time()), daemon=True).start()
    return store.get(job["id"])

@app.get("/health")
def health(): return {"ok": True, "github_configured": gh.configured}

@app.get("/v1/models")
def models(authorization: str | None = Header(None)):
    require_token(authorization)
    return {"default": DEFAULT_MODEL, "models": DEFAULT_MODELS,
            "format": "provider/model#variant — any OpenCode-supported model id passes through"}

@app.post("/v1/jobs", status_code=202)
def post_job(body: JobIn, authorization: str | None = Header(None)):
    require_token(authorization)
    return create_and_dispatch(body)

@app.get("/v1/jobs")
def list_jobs(limit: int = 50, authorization: str | None = Header(None)):
    require_token(authorization)
    return store.list(limit)

@app.get("/v1/jobs/{job_id}")
def get_job(job_id: str, authorization: str | None = Header(None)):
    require_token(authorization)
    job = store.get(job_id)
    if not job: raise HTTPException(404, "job not found")
    if job.get("run_id") and job["status"] in ("dispatched", "running"):
        run = gh.poll_run(job["run_id"])
        if run:
            st = "failed" if run.get("conclusion") == "failure" else \
                 "succeeded" if run.get("conclusion") == "success" else "running"
            if st != job["status"] and not job.get("pr_url"):
                job = store.update(job_id, status=st)
    return job

@app.post("/v1/jobs/{job_id}/callback")
def callback(job_id: str, body: CallbackIn, x_callback_secret: str | None = Header(None)):
    if CALLBACK_SECRET and x_callback_secret != CALLBACK_SECRET:
        raise HTTPException(401, "bad callback secret")
    if not store.get(job_id): raise HTTPException(404, "job not found")
    return store.update(job_id, status=body.status, branch_url=body.branch_url,
                        pr_url=body.pr_url, error=body.error)

# ---------------- Telegram (raw Bot API webhook, no extra dep) ----------------
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TG_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
TG_ALLOWED = {s for s in os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "").split(",") if s}
tg_state: dict[str, str] = {}   # chat_id -> chosen model

def tg_send(chat_id: str, text: str):
    if not TG_TOKEN: return
    httpx.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
               json={"chat_id": chat_id, "text": text[:4000], "parse_mode": "Markdown"},
               timeout=30)

@app.post("/telegram/webhook")
async def telegram_webhook(request: Request,
                           x_telegram_bot_api_secret_token: str | None = Header(None)):
    if TG_SECRET and x_telegram_bot_api_secret_token != TG_SECRET:
        raise HTTPException(401, "bad telegram secret")
    update = await request.json()
    msg = update.get("message") or {}
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    text = (msg.get("text") or "").strip()
    if not chat_id or (TG_ALLOWED and chat_id not in TG_ALLOWED):
        return {"ok": True}
    if text.startswith("/start") or text.startswith("/help"):
        tg_send(chat_id, "Remote OpenCode bot.\n"
                 "`/model anthropic/claude-sonnet-4-5` — pick model\n"
                 "`/run owner/repo <task prompt>` — starts a GitHub Actions job\n"
                 "`/status <job_id>` — job status")
    elif text.startswith("/model"):
        parts = text.split(None, 1)
        if len(parts) < 2: tg_send(chat_id, f"Current: {tg_state.get(chat_id, DEFAULT_MODEL)}\nUsage: /model provider/model")
        elif MODEL_RE.match(parts[1].strip()):
            tg_state[chat_id] = parts[1].strip(); tg_send(chat_id, f"Model set: {parts[1].strip()}")
        else: tg_send(chat_id, "Model must look like provider/model[#variant]")
    elif text.startswith("/run"):
        parts = text.split(None, 2)
        if len(parts) < 3 or not REPO_RE.match(parts[1]):
            tg_send(chat_id, "Usage: /run owner/repo <task prompt>"); return {"ok": True}
        try:
            job = create_and_dispatch(JobIn(repo=parts[1], prompt=parts[2],
                model=tg_state.get(chat_id, DEFAULT_MODEL), client="telegram"))
            tg_send(chat_id, f"Job `{job['id']}` queued on {parts[1]} with {job['model']}.\n/results: /status {job['id']}")
        except HTTPException as e:
            tg_send(chat_id, f"Failed: {e.detail}")
    elif text.startswith("/status"):
        parts = text.split(None, 1)
        job = store.get(parts[1].strip()) if len(parts) > 1 else None
        if not job: tg_send(chat_id, "Job not found.")
        else:
            extra = job.get("pr_url") or job.get("run_url") or job.get("error") or ""
            tg_send(chat_id, f"Job `{job['id']}`: *{job['status']}*\n{extra}")
    return {"ok": True}
