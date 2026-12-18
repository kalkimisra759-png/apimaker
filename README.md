# apimaker — remote OpenCode over the wire

```
Hermes / Telegram bot / curl / any coding tool
        │  HTTPS  POST /v1/jobs {repo, prompt, model}
        ▼
  apimaker API (this repo, FastAPI — deploy anywhere: Docker/VPS/Render)
        │  GitHub workflow_dispatch
        ▼
  GitHub Actions ubuntu-latest (full Linux runner)
        │  checkout target repo → install OpenCode → opencode run --auto --standalone --model ...
        │  commit → push branch opencode/<job_id> → open PR (optional)
        ▼
  callback POST /v1/jobs/{id}/callback  →  client polls GET /v1/jobs/{id} → pr_url
```

The API server never runs code. GitHub Actions is the compute; the wire API is
_auth + dispatch + tracking_, so any tool (Hermes agent, Telegram bot, another
coding agent) becomes a remote-control surface for OpenCode.

## Setup

1. **Push this repo to GitHub** (the workflow must live in the repo the API dispatches to).
2. In that repo: Settings → Secrets → Actions, add:
   - `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `GOOGLE_GENERATIVE_AI_API_KEY` / `OPENCODE_API_KEY` — whichever providers you use (OpenCode also supports `opencode zen` via `OPENCODE_API_KEY`).
   - `TARGET_REPO_TOKEN` — a PAT with Contents+PR write on every repo OpenCode may edit. (Only needed for *other* repos; same-repo jobs work with the default `GITHUB_TOKEN`.)
   - `CALLBACK_SECRET` — same value as in `.env` (used by the workflow to report back).
3. Copy `.env.example` → `.env`, fill `GITHUB_TOKEN` (PAT with `actions:write` on the host repo), `GITHUB_OWNER/REPO`, a long random `API_TOKEN`, and `PUBLIC_BASE_URL` (public URL of this API, needed for the callback — polling still works without it).
4. Run it: `docker compose up -d --build` (or `uvicorn app.main:app --host 0.0.0.0 --port 8000`).
5. Smoke test: `curl $BASE/health`, then `./examples/curl.sh owner/repo "add a tests/ smoke test" anthropic/claude-sonnet-4-5`.

## API

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /health` | – | liveness + GitHub config flag |
| `GET /v1/models` | Bearer | model ids (`provider/model#variant`, any OpenCode model passes through) |
| `POST /v1/jobs` (202) | Bearer | `{repo, prompt, model?, ref?, branch?, open_pr?, client?}` → job |
| `GET /v1/jobs/{id}` | Bearer | status: `queued→dispatched→running→succeeded/failed`, `run_url`, `pr_url` |
| `POST /v1/jobs/{id}/callback` | `X-Callback-Secret` | called by the workflow (internal) |
| `POST /telegram/webhook` | Telegram secret header | bot commands (below) |

Full interactive docs at `/docs` (OpenAPI).

## Clients

- **Hermes agent / any tool-calling agent**: register `clients/hermes_tool.json` as an HTTP tool; it POSTs a job, polls until `succeeded/failed`, then reads `pr_url`.
- **Telegram bot**: create a bot with BotFather, set `TELEGRAM_BOT_TOKEN` + webhook secret, point the webhook at `https://<host>/telegram/webhook` (`setWebhook` with `secret_token`), restrict with `TELEGRAM_ALLOWED_CHAT_IDS`. Commands: `/model provider/model`, `/run owner/repo <prompt>`, `/status <job_id>`.
- **curl / scripts**: `examples/curl.sh`.

## Notes / limits

- GitHub-hosted runners: 6h/job cap (workflow sets 60 min), Linux only, no persistent state — all work product is the pushed branch/PR.
- Model/provider keys are repo secrets, passed to OpenCode via env, never via API inputs.
- `opencode run --auto` auto-approves permissions inside the sandbox runner; review the PR before merging — that's the safety gate.
- Free-tier option: route through OpenCode Zen (`OPENCODE_API_KEY`) and pick a Zen model id.

Optional follow-ups: queue limits/rate limiting per token, per-client tokens, streaming job logs over SSE, self-hosted runner for private/internal repos.
