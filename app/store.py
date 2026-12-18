import sqlite3, threading, uuid
from datetime import datetime, timezone

def _now(): return datetime.now(timezone.utc).isoformat()
def new_id(): return uuid.uuid4().hex[:12]

class Store:
    def __init__(self, path="jobs.db"):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("""CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, status TEXT, repo TEXT, ref TEXT, branch TEXT,
            model TEXT, prompt TEXT, run_id TEXT, run_url TEXT, branch_url TEXT,
            pr_url TEXT, error TEXT, client TEXT, created_at TEXT, updated_at TEXT)""")
        self._db.commit()

    def create(self, **kw):
        with self._lock:
            t = _now()
            row = dict(id=new_id(), status="queued", repo=None, ref=None, branch=None,
                       model=None, prompt=None, run_id=None, run_url=None, branch_url=None,
                       pr_url=None, error=None, client=None, created_at=t, updated_at=t)
            row.update(kw)
            self._db.execute(
                f"INSERT INTO jobs ({','.join(row)}) VALUES ({','.join('?'*len(row))})",
                list(row.values()))
            self._db.commit()
            return self.get(row["id"])

    def get(self, job_id):
        with self._lock:
            r = self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return dict(r) if r else None

    def list(self, limit=50):
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def update(self, job_id, **kw):
        if not kw: return self.get(job_id)
        kw["updated_at"] = _now()
        with self._lock:
            self._db.execute(
                f"UPDATE jobs SET {','.join(k+'=?' for k in kw)} WHERE id=?",
                [*kw.values(), job_id])
            self._db.commit()
            return self.get(job_id)
