from types import SimpleNamespace

import pytest

from stock_strategies import notify


def test_strip_markdown_removes_bold_and_italic():
    src = "*2330 台積電* _僅供參考_ stock_id 100%"
    out = notify._strip_markdown(src)
    assert out == "2330 台積電 僅供參考 stock_id 100%"


def test_split_text_respects_max_len():
    lines = ["line-" + str(i) for i in range(20)]
    text = "\n".join(lines)
    chunks = notify._split_text(text, max_len=30)
    assert len(chunks) > 1
    assert all(len(c) <= 30 for c in chunks)
    assert "\n".join(chunks) == text


def test_send_line_messages_batches_and_strips_markdown(monkeypatch):
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return SimpleNamespace(ok=True, status_code=200, text="{}")

    monkeypatch.setenv("LINE_CHANNEL_ACCESS_TOKEN", "line-tok")
    monkeypatch.setenv("LINE_USER_ID", "U123456")
    monkeypatch.setattr(notify.requests, "post", fake_post)

    notify.send_line_messages([f"*msg{i}*" for i in range(6)])

    assert len(calls) == 2
    assert calls[0]["headers"]["Authorization"] == "Bearer line-tok"
    assert calls[0]["json"]["to"] == "U123456"
    assert len(calls[0]["json"]["messages"]) == 5
    assert calls[0]["json"]["messages"][0] == {"type": "text", "text": "msg0"}
    assert len(calls[1]["json"]["messages"]) == 1
    assert calls[1]["json"]["messages"][0] == {"type": "text", "text": "msg5"}


def test_send_notifications_line_only(monkeypatch):
    sent = []

    monkeypatch.setenv("LINE_CHANNEL_ACCESS_TOKEN", "line-tok")
    monkeypatch.setenv("LINE_USER_ID", "U123456")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.setattr(notify, "send_line_messages", lambda msgs: sent.append(("line", msgs)))
    monkeypatch.setattr(notify, "send_telegram", lambda msg: sent.append(("tg", msg)))

    notify.send_notifications(["hello"])
    assert sent == [("line", ["hello"])]


def test_send_notifications_raises_when_unconfigured(monkeypatch):
    monkeypatch.delenv("LINE_CHANNEL_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("LINE_USER_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    with pytest.raises(RuntimeError):
        notify.send_notifications(["hello"])
