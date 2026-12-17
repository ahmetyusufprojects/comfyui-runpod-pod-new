"""Prompt studosu pipeline'i: istemci system mesajı motora aynen gecmeli.

Pipeline her aşamada (plan/üret/denetim/çeviri/düzenleme) kendi system
talimatını gönderir; sohbet motoru bunu düşürürse aşamalar talimatsız
çalışır. Motorun ilk system mesajını varsayılan sohbet sistemiyle
değiştirmesi (ya da düşürmesi) bu testlerle kilitlenir.
"""
from __future__ import annotations

import sys
from pathlib import Path


def _engine():
    root = str(Path(__file__).resolve().parents[1] / "webui_flux2")
    if root not in sys.path:
        sys.path.insert(0, root)
    from llm_runtime import engine
    return engine


def _capture_payload(monkeypatch):
    engine = _engine()
    captured = {}

    def fake_stream(payload, **kwargs):
        captured.update(payload)
        return "Mock yanıt", {"token": 3}

    monkeypatch.setattr(engine, "_istek_gon_akis", fake_stream)
    monkeypatch.setattr(engine, "baslat", lambda **kwargs: 0)
    return engine, captured


def test_leading_system_replaces_default_chat_system(monkeypatch):
    engine, captured = _capture_payload(monkeypatch)

    engine.sohbet_et([
        {"role": "system", "content": "PLAN TALIMATI: yalniz JSON don"},
        {"role": "user", "content": "kirmizi elma resmi istiyorum"},
    ])

    messages = captured["messages"]
    assert messages[0] == {"role": "system", "content": "PLAN TALIMATI: yalniz JSON don"}
    assert messages[1] == {"role": "user", "content": "kirmizi elma resmi istiyorum"}


def test_no_system_keeps_default_chat_system(monkeypatch):
    engine, captured = _capture_payload(monkeypatch)

    engine.sohbet_et([{"role": "user", "content": "merhaba"}])

    messages = captured["messages"]
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == engine.SOHBET_SISTEM_PROMPTU
    assert messages[1] == {"role": "user", "content": "merhaba"}


def test_later_system_messages_are_dropped(monkeypatch):
    engine, captured = _capture_payload(monkeypatch)

    engine.sohbet_et([
        {"role": "user", "content": "birinci"},
        {"role": "system", "content": " araya sokulan talimat"},
        {"role": "assistant", "content": "yanit"},
        {"role": "user", "content": "ikinci"},
    ])

    messages = captured["messages"]
    assert messages[0]["content"] == engine.SOHBET_SISTEM_PROMPTU
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert all("araya sokulan" not in str(m.get("content")) for m in messages)


def test_blank_leading_system_falls_back_to_default(monkeypatch):
    engine, captured = _capture_payload(monkeypatch)

    engine.sohbet_et([
        {"role": "system", "content": "   "},
        {"role": "user", "content": "merhaba"},
    ])

    assert captured["messages"][0]["content"] == engine.SOHBET_SISTEM_PROMPTU
