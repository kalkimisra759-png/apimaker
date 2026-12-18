"""Thin GitHub REST client: dispatch workflow + track the run it creates."""
import os, time
import httpx

API = "https://api.github.com"

class GitHubError(RuntimeError): pass

class GitHubClient:
    def __init__(self):
        self.token = os.getenv("GITHUB_TOKEN", "")
        self.owner = os.getenv("GITHUB_OWNER", "")
        self.repo = os.getenv("GITHUB_REPO", "")
        self.ref = os.getenv("GITHUB_REF", "main")
        self.workflow = os.getenv("WORKFLOW_FILE", "opencode.yml")

    @property
    def configured(self): return bool(self.token and self.owner and self.repo)

    def _h(self): return {"Authorization": f"Bearer {self.token}",
                          "Accept": "application/vnd.github+json",
                          "X-GitHub-Api-Version": "2022-11-28"}

    def dispatch(self, inputs: dict) -> None:
        if not self.configured:
            raise GitHubError("GITHUB_TOKEN/GITHUB_OWNER/GITHUB_REPO not configured")
        url = f"{API}/repos/{self.owner}/{self.repo}/actions/workflows/{self.workflow}/dispatches"
        r = httpx.post(url, headers=self._h(), json={"ref": self.ref, "inputs": inputs}, timeout=30)
        if r.status_code != 204:
            raise GitHubError(f"dispatch failed HTTP {r.status_code}: {r.text[:300]}")

    def find_latest_run(self, since_ts: float):
        """workflow_dispatch returns no run id; find newest run created at/after dispatch."""
        url = f"{API}/repos/{self.owner}/{self.repo}/actions/workflows/{self.workflow}/runs?per_page=5"
        r = httpx.get(url, headers=self._h(), timeout=30)
        if r.status_code != 200: return None
        for run in r.json().get("workflow_runs", []):
            created = run.get("created_at", "")
            try:
                from datetime import datetime, timezone
                ts = datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
            if ts >= since_ts - 5:
                return run
        return None

    def poll_run(self, run_id: str) -> dict | None:
        url = f"{API}/repos/{self.owner}/{self.repo}/actions/runs/{run_id}"
        r = httpx.get(url, headers=self._h(), timeout=30)
        return r.json() if r.status_code == 200 else None

    def attach_run(self, job_id, store, since_ts, tries=12, delay=10):
        """Background: locate the run, then mirror its status. Callback may beat us to it."""
        for _ in range(tries):
            job = store.get(job_id)
            if not job or job.get("run_id") or job["status"] in ("succeeded", "failed"):
                return
            run = self.find_latest_run(since_ts)
            if run:
                store.update(job_id, run_id=str(run["id"]), run_url=run.get("html_url"),
                             status="running")
                return
            time.sleep(delay)
