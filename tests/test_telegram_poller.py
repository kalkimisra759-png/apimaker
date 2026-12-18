import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k, v in dict(API_TOKEN="t", CALLBACK_SECRET="c", JOBS_DB="/tmp/opencode/tg-test-jobs.db",
                 TELEGRAM_BOT_TOKEN="fake-token").items():
    os.environ.setdefault(k, v)

import telegram_bot_poller as p

def _send_cap():
    msgs = []
    return msgs, lambda cid, txt: msgs.append((cid, txt))

def test_open_to_all_random_chat():
    msgs, send = _send_cap()
    p.handle_message("999999999", "/start", send=send)   # arbitrary chat id, no allowlist
    assert msgs and "I can chat normally" in msgs[0][1]

def test_run_dispatches_job(monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "create_and_dispatch", lambda job: {"id": "abc123", "model": job.model})
    msgs, send = _send_cap()
    p.handle_message("42", "/run me/repo add tests", send=send)
    assert "queued" in msgs[0][1] and "abc123" in msgs[0][1]

def test_model_command_validation():
    msgs, send = _send_cap()
    p.handle_message("42", "/model opencode/big-pickle", send=send)
    assert "Model set" in msgs[0][1]
    msgs.clear()
    p.handle_message("42", "/model nonsense", send=send)
    assert "provider/model" in msgs[0][1]

def test_plain_text_goes_to_chat(monkeypatch):
    monkeypatch.setattr(p, "chat_reply", lambda cid, txt: "Speech synthesis is text-to-speech.")
    msgs, send = _send_cap()
    p.handle_message("42", "hi, what is speech synthesis?", send=send)
    assert msgs and "text-to-speech" in msgs[0][1]

def test_models_command_lists_all():
    msgs, send = _send_cap()
    p.handle_message("42", "/models", send=send)
    assert msgs and "opencode/big-pickle" in msgs[0][1] and "deepseek-v4.1-flash-free" in msgs[0][1]

def test_model_placeholder_rejected():
    msgs, send = _send_cap()
    p.handle_message("42", "/model provider/model", send=send)
    assert "placeholder" in msgs[0][1]

def test_bad_run_usage():
    msgs, send = _send_cap()
    p.handle_message("42", "/run nope", send=send)
    assert "Usage:" in msgs[0][1]
