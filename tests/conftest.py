import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.makedirs("/tmp/opencode", exist_ok=True)
# Must be set before app.main is imported (it reads env at import time).
for k, v in dict(API_TOKEN="test-token", CALLBACK_SECRET="cb-test",
                 JOBS_DB="/tmp/opencode/test-jobs.db", TELEGRAM_BOT_TOKEN="fake-token").items():
    os.environ.setdefault(k, v)
