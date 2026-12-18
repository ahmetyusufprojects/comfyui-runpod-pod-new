"""Qwen (llm_qwen27b) profili çalıştırma korumaları ve dönüşleri.

GPU/model indirmesi gerektirmez; yalnızca motor seçeneklerinin
qwen35/MTP için beklenildiği gibi ayarlandığını ve eksik mmproj durumunda
çoklu modun devre dışı bırakıldığını doğrular."""

import copy
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, "/opt/webui_flux2")

import llm  # facade -> llm_runtime.engine


def _qwen_profili():
    return {
        "model": "/tmp/qwen-model.gguf",
        "mmproj": "/tmp/qwen-mmproj.gguf",
        "model_identity": "llm_qwen27b Qwen 3.8 27B",
        "model_size": 18498573856,
        "model_sha256": "bc7a6cf2bcc78d1190aaf04d1ab1c5cb845b6ff23aa0e7d24fe0d2ea6d3a7c7c",
        "mmproj_size": 927606976,
        "mmproj_sha256": "82e620db8cb83267e9775e5aad3e8d8aa5af7ace825e94c52d3d730eb35af88a",
        "mtp": None,
        "mtp_embedded": True,
        "mtp_size": None,
        "mtp_sha256": None,
        "gpu_device": "CUDA0",
        "gpu_layers": "all",
        "context": 8192,
        "reasoning": "off",
        "label": "Qwen 3.8 27B",
    }


class QwenKorulamaTestleri(unittest.TestCase):
    def setUp(self):
        self.profil = _qwen_profili()
        llm._RUNPOD_PROFILES["llm_qwen27b"] = self.profil

    def tearDown(self):
        llm._RUNPOD_PROFILES.pop("llm_qwen27b", None)

    def test_qwen_varsayilanlari(self):
        ayar = llm._profil_ayar_varsayilanlari("llm_qwen27b")
        self.assertTrue(ayar["use_mtp"])
        self.assertEqual(ayar["reasoning"], "off")
        self.assertEqual(ayar["context"], 8192)
        self.assertEqual(ayar["gpu_layers"], "auto")
        self.assertEqual(ayar["mtp_draft_tokens"], 2)
        self.assertTrue(ayar["multimodal"])

    def _model_dogrula_ortami(self, tmp, mmproj_yolu=None, mmproj_bozuk=False):
        model_yolu = os.path.join(tmp, "model.gguf")
        with open(model_yolu, "wb") as stream:
            stream.write(b"model")
        profil = dict(self.profil)
        profil["model"] = model_yolu
        profil["model_size"] = None
        profil["model_sha256"] = None
        profil["mmproj"] = mmproj_yolu
        llm.MODEL_PATH = model_yolu
        if mmproj_bozuk:
            profil["mmproj_size"] = 999999
            profil["mmproj_sha256"] = "0" * 64
        else:
            profil["mmproj_size"] = None
            profil["mmproj_sha256"] = None
        llm._RUNPOD_PROFILES["llm_qwen27b"] = profil
        return profil

    def test_mtp_devre_disi_dogrulamada_gomulu_mtpyi_geri_acmaz(self):
        # Regresyon: MTP ile açılış başarısız olunca baslat() MTP'yi kapatıp
        # yeniden dener; model_dogrula() gömülü MTP'yi geri açarsa sonsuz
        # yeniden başlatma döngüsü oluşur.
        eski = (llm.RUNPOD_MODE, llm._ACTIVE_PROFILE, llm.MTP_ENABLED,
                llm._MTP_DEVRE_DISI, llm._ACTIVE_MTP_EMBEDDED, llm.MODEL_PATH)
        tmp = tempfile.mkdtemp()
        try:
            llm.RUNPOD_MODE = True
            llm._ACTIVE_PROFILE = "llm_qwen27b"
            llm.MTP_ENABLED = True
            self._model_dogrula_ortami(tmp)
            llm._MTP_DEVRE_DISI = False
            llm.model_dogrula()
            self.assertTrue(llm._ACTIVE_MTP_EMBEDDED)
            llm._MTP_DEVRE_DISI = True
            llm.model_dogrula()
            self.assertFalse(llm._ACTIVE_MTP_EMBEDDED)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            (llm.RUNPOD_MODE, llm._ACTIVE_PROFILE, llm.MTP_ENABLED,
             llm._MTP_DEVRE_DISI, llm._ACTIVE_MTP_EMBEDDED, llm.MODEL_PATH) = eski

    def test_bozuk_mmproj_ana_modeli_engellemez(self):
        eski = (llm.RUNPOD_MODE, llm._ACTIVE_PROFILE, llm.MMPROJ_PATH,
                llm.MULTIMODAL_ENABLED, llm._MMPROJ_DEVRE_DISI, llm.MODEL_PATH)
        tmp = tempfile.mkdtemp()
        try:
            llm.RUNPOD_MODE = True
            llm._ACTIVE_PROFILE = "llm_qwen27b"
            mmproj_yolu = os.path.join(tmp, "mmproj.gguf")
            with open(mmproj_yolu, "wb") as stream:
                stream.write(b"bozuk")
            profil = self._model_dogrula_ortami(tmp, mmproj_yolu, mmproj_bozuk=True)
            llm.MMPROJ_PATH = profil["mmproj"]
            llm.MULTIMODAL_ENABLED = True
            llm._MMPROJ_DEVRE_DISI = False
            llm.model_dogrula()  # hata fırlatmamalı
            self.assertFalse(llm.MULTIMODAL_ENABLED)
            self.assertTrue(llm._MMPROJ_DEVRE_DISI)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            (llm.RUNPOD_MODE, llm._ACTIVE_PROFILE, llm.MMPROJ_PATH,
             llm.MULTIMODAL_ENABLED, llm._MMPROJ_DEVRE_DISI, llm.MODEL_PATH) = eski

    def test_baslat_hep_basarisiz_ayi_arti_3_denemede_biter(self):
        # Sahte Popen: her açılış anında ölüyor. Beklenen: 1) MTP+mmproj,
        # 2) MTP'siz, 3) MTP'siz+mmproj'suz; sonra LLMHatasi (sonsuz döngü yok).
        eski = (llm.RUNPOD_MODE, llm._ACTIVE_PROFILE, llm.MODEL_PATH,
                llm.MMPROJ_PATH, llm.MULTIMODAL_ENABLED, llm.MTP_ENABLED,
                llm._MTP_DEVRE_DISI, llm._MMPROJ_DEVRE_DISI, llm.LOG_PATH,
                llm.PID_PATH)
        adlar = ("_gpu_backend_dogrula", "_saglik", "_pid_oku",
                 "_pid_profile_oku", "_port_sahibi", "_pid_yaz",
                 "_dosyalari_isit", "_hazir_bekle", "durdur", "subprocess")
        kayit = {ad: getattr(llm, ad) for ad in adlar}
        tmp = tempfile.mkdtemp()
        komutlar = []

        class SahteSurec:
            pid = 424242

            def poll(self):
                return 1

        def sahte_popen(komut, **kwargs):
            komutlar.append(list(komut))
            return SahteSurec()

        try:
            llm.RUNPOD_MODE = True
            llm._ACTIVE_PROFILE = "llm_qwen27b"
            mmproj_yolu = os.path.join(tmp, "mmproj.gguf")
            with open(mmproj_yolu, "wb") as stream:
                stream.write(b"mmproj")
            self._model_dogrula_ortami(tmp, mmproj_yolu)
            llm.MMPROJ_PATH = mmproj_yolu
            llm.MULTIMODAL_ENABLED = True
            llm.MTP_ENABLED = True
            llm._MTP_DEVRE_DISI = False
            llm._MMPROJ_DEVRE_DISI = False
            llm.LOG_PATH = os.path.join(tmp, "llm_server.log")
            llm.PID_PATH = os.path.join(tmp, "llm_server.pid")
            llm._gpu_backend_dogrula = lambda: None
            llm._saglik = lambda *a, **k: None
            llm._pid_oku = lambda: None
            llm._pid_profile_oku = lambda: None
            llm._port_sahibi = lambda: None
            llm._pid_yaz = lambda *a, **k: None
            llm._dosyalari_isit = lambda: 0
            llm._hazir_bekle = lambda *a, **k: None
            llm.durdur = lambda: None
            llm.subprocess = type("SahteModul", (), {
                "Popen": staticmethod(sahte_popen),
                "STDOUT": kayit["subprocess"].STDOUT,
                "DEVNULL": kayit["subprocess"].DEVNULL,
                "PIPE": kayit["subprocess"].PIPE,
            })
            with self.assertRaises(llm.LLMHatasi):
                llm.baslat()
            self.assertEqual(len(komutlar), 3)
            self.assertIn("--spec-type", komutlar[0])
            self.assertIn("--mmproj", komutlar[0])
            self.assertNotIn("--spec-type", komutlar[1])
            self.assertIn("--mmproj", komutlar[1])
            self.assertNotIn("--spec-type", komutlar[2])
            self.assertNotIn("--mmproj", komutlar[2])
        finally:
            for ad, deger in kayit.items():
                setattr(llm, ad, deger)
            shutil.rmtree(tmp, ignore_errors=True)
            (llm.RUNPOD_MODE, llm._ACTIVE_PROFILE, llm.MODEL_PATH,
             llm.MMPROJ_PATH, llm.MULTIMODAL_ENABLED, llm.MTP_ENABLED,
             llm._MTP_DEVRE_DISI, llm._MMPROJ_DEVRE_DISI, llm.LOG_PATH,
             llm.PID_PATH) = eski

    def test_qwen_eksik_mmproj_runpodda_coklu_mod_devre_disi(self):
        eski_runpod = llm.RUNPOD_MODE
        eski_model, eski_mmproj = llm.MODEL_PATH, llm.MMPROJ_PATH
        eski_multi = llm.MULTIMODAL_ENABLED
        eski_active = llm._ACTIVE_PROFILE
        try:
            llm.RUNPOD_MODE = True
            tmp = tempfile.mkdtemp()
            llm.MODEL_PATH = os.path.join(tmp, "model.gguf")
            llm.MMPROJ_PATH = os.path.join(tmp, "yok.gguf")
            llm._ACTIVE_PROFILE = "llm_qwen27b"
            llm.ayarlarini_uygula({}, "llm_qwen27b")
            self.assertFalse(llm.MULTIMODAL_ENABLED)
            self.assertEqual(llm.MMPROJ_PATH, os.path.join(tmp, "yok.gguf"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            llm.RUNPOD_MODE = eski_runpod
            llm.MODEL_PATH = eski_model
            llm.MMPROJ_PATH = eski_mmproj
            llm.MULTIMODAL_ENABLED = eski_multi
            llm._ACTIVE_PROFILE = eski_active
