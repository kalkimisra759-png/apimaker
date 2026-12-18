# apimaker — remote OpenCode over the wire

Run [OpenCode](https://opencode.ai) on a **GitHub Actions Linux runner** and control
it from anywhere over one small HTTP API — curl, a Hermes agent, another coding
tool, or a Telegram bot. You send a task + a model; OpenCode edits the target
repo, pushes a branch, and opens a pull request.

```
Hermes / Telegram bot / curl / any coding tool
        │  HTTPS  POST /v1/jobs {repo, prompt, model}
        ▼
  apimaker API (this repo, FastAPI — deploy anywhere: Docker/VPS/Render)
        │  GitHub workflow_dispatch
        ▼
  GitHub Actions ubuntu-latest (full Linux runner)
        │  checkout target repo → install OpenCode
        │  opencode run --auto --standalone --model <provider/model>
        │  commit → push branch opencode/<job_id> → open PR (optional)
        ▼
  callback POST /v1/jobs/{id}/callback → client polls GET /v1/jobs/{id} → pr_url
```

The API server never runs code itself. GitHub Actions is the compute; the wire
API is *auth + dispatch + tracking*, so any HTTP client becomes a remote
control for OpenCode. Live proof: https://github.com/kalkimisra759-png/apimaker
(PRs #1 and #2 in that repo were created by jobs through this API).

---

## 1. Quickstart

```bash
cp .env.example .env        # fill in the values from §2
docker compose up -d --build
# or without Docker:
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Then submit your first job:

```bash
./examples/curl.sh owner/repo "add a smoke test" anthropic/claude-sonnet-4-5
curl -H "Authorization: Bearer $API_TOKEN" $BASE/v1/models
```

Interactive API docs are at `GET /docs` (OpenAPI) once the server is running.

---

## 2. Getting every key / token (where each one comes from)

There are four kinds of credentials. **None of them go in the repo** — the first
group goes in the API server's `.env`, the provider keys go in **GitHub repo
secrets** (the workflow reads them; they are never sent through the API).

| # | Credential | Where to get it | Where it goes | Used for |
|---|---|---|---|---|
| 1 | **apimaker `API_TOKEN`** | Generate it yourself: `openssl rand -hex 32` | API `.env` | Callers authenticate with `Authorization: Bearer <token>` |
| 2 | **GitHub token** | https://github.com/settings/tokens?type=beta → *Generate new token (fine-grained)* → pick the host repo → permissions: **Actions: write**, **Contents: read/write**, **Pull requests: write**. (A classic PAT with `repo` + `workflow` scopes also works.) Quick local alternative: `gh auth login`, then `gh auth token` — note `workflow` scope is required to push/dispatch workflows | API `.env` as `GITHUB_TOKEN` | API dispatches the workflow via REST |
| 3 | **Model-provider keys** (pick one or more) | See table below | **GitHub repo → Settings → Secrets → Actions** | OpenCode calls the model on the runner |
| 4 | **Telegram bot token** (optional) | Message [@BotFather](https://t.me/BotFather) → `/newbot` → copy the token | API `.env` as `TELEGRAM_BOT_TOKEN` | Telegram client only |

### Model-provider keys (choose any; the model is selected per job, §4)

| Provider | Get a key at | GitHub secret name | ~Cost |
|---|---|---|---|
| Anthropic (Claude) | https://console.anthropic.com → API Keys | `ANTHROPIC_API_KEY` | Paid per token |
| OpenAI (GPT/Codex) | https://platform.openai.com/api-keys | `OPENAI_API_KEY` | Paid per token |
| Google (Gemini) | https://aistudio.google.com/apikey | `GOOGLE_GENERATIVE_AI_API_KEY` | Free tier available |
| OpenCode Zen | https://opencode.ai/zen — sign in, create key | `OPENCODE_API_KEY` | Some models free |
| **None (free test)** | — | — | `opencode/big-pickle` worked keyless in our live tests |

### Two GitHub settings people miss (both caused real failures in testing)

1. Your GitHub token needs the **`workflow`** scope, or pushing
   `.github/workflows/opencode.yml` is rejected.
2. Repo → Settings → Actions → General → *Workflow permissions* →
   enable **"Allow GitHub Actions to create and approve pull requests"**,
   or PR creation fails with `GitHub Actions is not permitted to create pull requests`.

### Server-side `.env` (see `.env.example`)

```ini
API_TOKEN=<openssl rand -hex 32>
CALLBACK_SECRET=<another openssl rand -hex 32>   # same value as the GitHub secret of this name
PUBLIC_BASE_URL=https://your-api-host            # enables the workflow callback (pr_url in job status)
GITHUB_TOKEN=...
GITHUB_OWNER=your-user-or-org
GITHUB_REPO=repo-that-hosts-the-workflow          # this repo, once pushed to GitHub
GITHUB_REF=main
WORKFLOW_FILE=opencode.yml
DEFAULT_MODEL=anthropic/claude-sonnet-4-5
# optional: TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET, TELEGRAM_ALLOWED_CHAT_IDS
```

Also add a `TARGET_REPO_TOKEN` GitHub secret (PAT with Contents + Pull
requests **write** on every repo OpenCode may edit) if jobs target *other*
repos. Jobs targeting this same repo work with the default `GITHUB_TOKEN`.

---

## 3. API reference

Base URL `$BASE` = wherever you host the API (e.g. `http://localhost:8000`).
All `/v1/*` endpoints need `Authorization: Bearer $API_TOKEN`.

### `POST /v1/jobs` → `202 Accepted` — start a job

```bash
curl -X POST $BASE/v1/jobs \
  -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: application/json" \
  -d '{
    "repo": "owner/name",
    "prompt": "Fix the failing tests in tests/ and explain the root cause in the PR",
    "model": "anthropic/claude-sonnet-4-5",
    "ref": "main",
    "open_pr": true,
    "client": "hermes"
  }'
```

| Field | Required | Default | Meaning |
|---|---|---|---|
| `repo` | ✅ | — | `owner/name` of the repo OpenCode will edit |
| `prompt` | ✅ | — | Task for OpenCode (max 20,000 chars) |
| `model` | | `DEFAULT_MODEL` env | `provider/model#variant` — any OpenCode model id (§4) |
| `ref` | | `main` | Branch/tag of `repo` to start from |
| `branch` | | `opencode/<job_id>` | Branch the changes are pushed to |
| `open_pr` | | `true` | Open a PR from that branch when changes exist |
| `image_prompt` | | — | Also generate this image (OpenAI Images) and commit it into the repo — needs the `OPENAI_API_KEY` GitHub secret (§6) |
| `image_file` | | `generated-image.png` | Path inside the repo for that image |
| `image_model` | | `gpt-image-1` | OpenAI image model, e.g. `dall-e-3` |
| `client` | | `api` | Free-form label (`api`, `telegram`, `hermes`, …) stored on the job |

Response: the job object — `id`, `status` (`queued → dispatched → running →
succeeded | failed`), `branch`, `run_url`, `pr_url`, `error`, timestamps.

### `GET /v1/jobs/{id}` — poll a job

```bash
curl -H "Authorization: Bearer $API_TOKEN" $BASE/v1/jobs/<id>
# {"status":"succeeded","run_url":"https://github.com/.../actions/runs/123",
#  "pr_url":"https://github.com/owner/name/pull/7", ...}
```

Poll every ~10–20 s until `succeeded`/`failed`. If `PUBLIC_BASE_URL` is set,
the workflow POSTs the result back (callback) and `pr_url` is filled in
directly; otherwise status is mirrored by polling the GitHub run and `pr_url`
is on GitHub (check `run_url`).

### `GET /v1/jobs` · `GET /v1/models` · `GET /health`

- `GET /v1/jobs?limit=50` — recent jobs.
- `GET /v1/models` — default model + known-good model ids (any OpenCode id passes through).
- `GET /health` — `{"ok":true,"github_configured":bool}` (no auth).

### Errors

`401` bad/missing token · `422` validation (`repo` must be `owner/name`,
`model` must match `provider/model[#variant]`) · `404` unknown job ·
`502` GitHub dispatch failed (message says why).

---

## 4. Choosing a model

Per job, in the `model` field — format `provider/model#variant`:

```text
opencode/big-pickle                  opencode/deepseek-v4.1-flash-free
opencode/flint-v1.1-free             opencode/hy4-flash-free
opencode/iceman-free                 opencode/mimo-v2.6-flash-free
opencode/muse-ember-1.1-free         opencode/nemotron-3.5-lightning-free
opencode/nemotron-3.5-super-vl-free  opencode/subq-savant-1.4-free
```

These are the free models from `opencode models` — verified working keyless
in live tests. `big-pickle` is the default. (Paid providers like Anthropic/
OpenAI/Google also work if you add their keys as GitHub secrets, §2 — they
are simply not in the default free list.)

Any model id OpenCode supports works; the API only checks the shape
`provider/model[#variant]` and passes it to `opencode run --model …`.
`GET /v1/models` lists the defaults.

---

## 5. Clients — same API, three front-ends

### curl / scripts

`examples/curl.sh owner/repo "task" [model]` — submits and polls till done.

### Hermes agent (or any tool-calling agent / coding tool)

Register `clients/hermes_tool.json` as an HTTP tool named `run_opencode_job`
with your `$BASE`/`API_TOKEN` substituted. It POSTs a job, the agent polls
`GET /v1/jobs/{id}` until `succeeded`/`failed`, then reads `pr_url`.
Any other agent framework can do the same with three HTTP calls.
**Full step-by-step Hermes setup** (tool registration, system-prompt text to
copy, example code/image/text conversations, delivery mechanics):
**[`docs/hermes-agent-setup.md`](docs/hermes-agent-setup.md)**.

### Telegram bot

1. Create the bot with [@BotFather](https://t.me/BotFather), set
   `TELEGRAM_BOT_TOKEN` + `TELEGRAM_WEBHOOK_SECRET` in `.env`, and restrict
   senders with `TELEGRAM_ALLOWED_CHAT_IDS` (your numeric chat id).
2. Point the webhook at the API:
   `https://api.telegram.org/bot<TOKEN>/setWebhook?url=https://<host>/telegram/webhook&secret_token=<TELEGRAM_WEBHOOK_SECRET>`
3. **No public URL? Use polling mode instead** (this branch):
   `python3 telegram_bot_poller.py` — same commands, bot identified via
   `getMe`, commands/description registered on startup, **open to all chats**
   unless `TELEGRAM_ALLOWED_CHAT_IDS` is set. Verified live with
   `@x_origin_bot`. Requires `TELEGRAM_BOT_TOKEN` in `.env` (never commit it).
4. Commands in chat:

| Command | Effect |
|---|---|
| `/model anthropic/claude-sonnet-4-5` | remembers the model for this chat |
| `/run owner/repo <task prompt>` | starts a job, replies with its id |
| `/status <job_id>` | job status + run/PR link |

---

## 6. Capabilities — what a job can produce

OpenCode runs **headless with full tool access inside the runner sandbox**
(`opencode run --auto --standalone`), so the prompt decides the output. All
results land as files in the branch/PR — review the PR before merging; that
review is the safety gate.

| Output | Supported? | How / example prompt |
|---|---|---|
| **Code** (new features, bug fixes, refactors, tests) | ✅ core use | `"Fix the failing tests in tests/ …"`, `"Add a /health endpoint to app/main.py …"` |
| **Text files** (`.md`, `.txt`, articles, summaries) | ✅ | `"Write a 4-sentence paragraph about solar cooking and save it as SOLAR_TEXT.md …"` — verified live (PR #2) |
| **Documents** (README, specs, reports) | ✅ markdown natively; PDF/DOCX via tools on the runner (e.g. pandoc is preinstalled on `ubuntu-latest`) | `"Write docs/usage.md …"`, `"Convert docs/spec.md to PDF at docs/spec.pdf using pandoc"` |
| **Images** | ✅ built-in step — set `image_prompt` (+ optional `image_file`, `image_model`); the workflow calls `scripts/gen_image.py` (OpenAI Images API, needs `OPENAI_API_KEY` secret) and commits the PNG into the same branch/PR. OpenCode can also draw via code (Pillow/matplotlib/SVG) if the prompt asks | `"image_prompt": "minimal flat illustration of a solar cooker, orange/teal"`, `"image_file": "assets/hero.png"` |
| **Data / spreadsheets** | ✅ via code (csv, json; openpyxl if the script installs it) | `"Parse data.csv and write summary.json with per-category totals"` |
| Anything a shell + editor can do on Linux | ✅ | install deps, run tests/linters, generate files — within the 60-min job timeout |

**Limits:** GitHub-hosted runners only (Linux, ≤6 h hard cap; workflow sets
60 min), no persistent state between jobs (the branch/PR is the artifact),
provider keys determine which models you can actually call, and `--auto`
auto-approves OpenCode's tool permissions *inside the sandbox runner only* —
nothing runs on your machine.

---

## 7. Measured performance (live test, Dec 2026)

Localhost API endpoints: sub-millisecond median (`/health`, `/v1/models`,
`/v1/jobs`). Real-world costs are the GitHub round-trips:

- `POST /v1/jobs` dispatch (incl. GitHub REST): **~1.2 s** → `202`
- Full job (checkout → install OpenCode → model generation → push → PR): **~33 s** GitHub-side, ~38 s client-observed with 5 s polling — for a small file-generation task. Larger coding tasks take longer; the model call itself was a few seconds of that.

---

## 8. Security notes

- Provider keys live **only** in GitHub secrets, passed to OpenCode via env — never via API inputs or prompts.
- API `GITHUB_TOKEN` should be fine-grained and scoped to the host repo; `TARGET_REPO_TOKEN` scoped per target repo.
- Restrict Telegram with `TELEGRAM_ALLOWED_CHAT_IDS`; rotate `API_TOKEN`/`CALLBACK_SECRET` if leaked.
- Treat every PR as untrusted code: read the diff before merging.

## 9. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Push rejected: `without 'workflow' scope` | Token lacks `workflow` scope — re-issue with it (§2) |
| `GitHub Actions is not permitted to create pull requests` | Enable the repo setting in §2, item 2 |
| Job `failed`, run log shows model auth error | The provider key for that `model` isn't in GitHub secrets (or is wrong) |
| `502` on `POST /v1/jobs` | API's `GITHUB_TOKEN`/`GITHUB_OWNER`/`GITHUB_REPO` wrong or token expired (OAuth tokens expire — use a PAT for production) |
| `pr_url` stays `null` but job `succeeded` | `PUBLIC_BASE_URL` not set → no callback; status came from polling. Check `run_url`, or set `PUBLIC_BASE_URL` |
| `401` from your client | `Authorization: Bearer <API_TOKEN>` missing/mismatched |

## 10. Repo layout

```
app/main.py            FastAPI: /v1/jobs, /v1/models, callback, Telegram webhook
app/github_client.py   workflow_dispatch + run tracking
app/store.py           SQLite job store
.github/workflows/opencode.yml   the runner: checkout → install OpenCode → run → push → PR → callback
clients/hermes_tool.json         tool definition for Hermes/any agent
docs/hermes-agent-setup.md       Hermes setup guide (code + image delivery)
scripts/gen_image.py             OpenAI Images helper used by the workflow
examples/curl.sh       submit-and-poll script
tests/test_api.py      API tests (mocked GitHub) — `pytest tests/`
```

Optional follow-ups: per-client tokens/rate limiting, SSE log streaming,
self-hosted runner for private/internal repos.
