import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.update(API_TOKEN="test-token", CALLBACK_SECRET="cb-test", JOBS_DB="/tmp/opencode/test-jobs.db")
os.makedirs("/tmp/opencode", exist_ok=True)

from fastapi.testclient import TestClient
import app.main as m

# Fake GitHub: never hit the network in tests
m.gh.dispatch = lambda inputs: None
m.gh.attach_run = lambda *a, **k: None
m.gh.token, m.gh.owner, m.gh.repo = "x", "me", "host"

c = TestClient(m.app)
H = {"Authorization": "Bearer test-token"}

def test_health_and_auth():
    assert c.get("/health").json()["ok"] is True
    assert c.get("/v1/models").status_code == 401
    ms = c.get("/v1/models", headers=H).json()["models"]
    assert "opencode/big-pickle" in ms and "opencode/deepseek-v4.1-flash-free" in ms

def test_job_lifecycle():
    r = c.post("/v1/jobs", headers=H, json={"repo": "me/myrepo", "prompt": "fix tests",
             "model": "openai/gpt-5-codex", "client": "test"})
    assert r.status_code == 202, r.text
    job = r.json(); assert job["branch"].startswith("opencode/")
    assert c.get(f"/v1/jobs/{job['id']}", headers=H).json()["status"] == "dispatched"
    # workflow callback (as GitHub Actions would send)
    r = c.post(f"/v1/jobs/{job['id']}/callback", headers={"X-Callback-Secret": "cb-test"},
               json={"status": "succeeded", "pr_url": "https://github.com/me/myrepo/pull/1"})
    assert r.status_code == 200 and r.json()["status"] == "succeeded"
    assert c.post(f"/v1/jobs/{job['id']}/callback", headers={"X-Callback-Secret": "wrong"},
                  json={"status": "failed"}).status_code == 401

def test_image_fields_passed_to_workflow():
    captured = {}
    m.gh.dispatch = lambda inputs: captured.update(inputs)
    r = c.post("/v1/jobs", headers=H, json={"repo": "me/myrepo", "prompt": "add hero image",
             "image_prompt": "flat illustration of a solar cooker", "image_file": "assets/hero.png"})
    assert r.status_code == 202, r.text
    assert captured["image_prompt"] == "flat illustration of a solar cooker"
    assert captured["image_file"] == "assets/hero.png"
    assert captured["image_model"] == "gpt-image-1"

def test_validation():
    assert c.post("/v1/jobs", headers=H, json={"repo": "nope", "prompt": "x"}).status_code == 422
    assert c.post("/v1/jobs", headers=H, json={"repo": "a/b", "prompt": "x", "model": "badmodel"}).status_code == 422
    assert c.post("/v1/jobs", headers=H, json={"repo": "a/b", "prompt": "x", "image_file": "../evil.png"}).status_code == 422
    assert c.post("/v1/jobs", headers=H, json={"repo": "a/b", "prompt": "x", "image_file": "notes.txt"}).status_code == 422
    assert c.get("/v1/jobs/missing-id", headers=H).status_code == 404

def test_telegram_run_and_status():
    sent = []
    m.tg_send = lambda chat, text: sent.append(text)
    payload = {"message": {"chat": {"id": 42}, "text": "/run me/myrepo add a README"}}
    assert c.post("/telegram/webhook", json=payload).status_code == 200
    assert sent and "queued" in sent[0]
