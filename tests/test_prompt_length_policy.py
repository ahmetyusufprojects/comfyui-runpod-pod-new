from __future__ import annotations

import threading
from types import SimpleNamespace

import server


def test_prompt_support_does_not_use_saved_short_medium_or_long_limit(monkeypatch):
    captured = {}

    def generate(*args, **kwargs):
        captured["length"] = args[5]
        return {"positive": "A detailed synthetic prompt", "negative": ""}

    fake_llm = SimpleNamespace(
        LLMHatasi=type("LLMHatasi", (Exception,), {}),
        durum=lambda: {"canli": True},
        model_profilleri=lambda: [],
        baglam_ayarla=lambda _context: None,
        baglam_degisti=lambda: False,
        uret=generate,
    )
    monkeypatch.setattr(server, "llm", fake_llm)
    monkeypatch.setattr(server, "RUNPOD_MODE", False)
    monkeypatch.setattr(server, "IS_TIPI_VIDEO", "video")
    monkeypatch.setattr(server, "is_tipini_belirle", lambda _req, _refs: "goruntu")
    monkeypatch.setattr(server, "_ayar_oku", lambda _user: {
        "llm_model": "llama",
        "llm_prompt_destek_uzunluk": "kisa",
        "llm_prompt_destek_yaraticilik": 0.7,
    })
    monkeypatch.setattr(server, "_is_sonucu_baslat", lambda _job: None)
    monkeypatch.setattr(server, "_llm_prompt_gecmisine_yaz", lambda *_args: None)
    monkeypatch.setattr(server, "_llm_is_gecis_kilit", threading.Lock())

    job = {
        "is_id": "synthetic-prompt-job",
        "sahip": "synthetic",
        "tur": "goruntu",
        "baslangic": 0,
        "iptal": False,
        "istek": {"prompt": "synthetic request", "prompt_destek": True, "model": "z_image"},
        "durum": "calisiyor",
    }

    server._llm_kuyruk_isini_calistir(job)

    assert captured["length"] is None
    assert job["istek"]["prompt"] == "A detailed synthetic prompt"
