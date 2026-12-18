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

def test_cli_text_parses_last_text_event():
    log = '{"type":"text","part":{"text":"first"}}\nnot json\n{"type":"text","part":{"text":"second"}}\n'
    assert p._cli_text(log) == "second"

def test_chat_reply_retries_once(monkeypatch):
    calls = []
    def flaky(messages, on_delta=None):
        calls.append(1)
        if len(calls) == 1: raise RuntimeError("boom")
        return "recovered"
    monkeypatch.setattr(p, "_chat_once", flaky)
    assert p.chat_reply("retry-chat", "hi") == "recovered" and len(calls) == 2

def test_watch_job_posts_transitions(monkeypatch):
    import app.main as m
    seq = iter([
        {"status": "dispatched"}, {"status": "running", "run_url": "http://x/run"},
        {"status": "running", "run_url": "http://x/run"},
        {"status": "succeeded", "pr_url": "http://x/pr", "run_url": "http://x/run"},
    ])
    monkeypatch.setattr(m, "get_job", lambda jid, authorization=None: next(seq))
    sent = []
    p.watch_job("42", "job1", interval=0.01, max_polls=10, send=lambda c, t: sent.append(t))
    assert any("running" in s for s in sent) and any("succeeded" in s and "http://x/pr" in s for s in sent)

def test_bad_run_usage():
    msgs, send = _send_cap()
    p.handle_message("42", "/run nope", send=send)
    assert "Usage:" in msgs[0][1]
