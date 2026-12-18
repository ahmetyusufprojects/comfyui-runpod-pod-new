"""Şifresiz geri yükleme noktası derleme kapısı ve arşivi.

GPU, R2 ve gerçek kullanıcı verisi gerektirmez; sentetik kök üzerinden
derlemeyi doğrular."""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, "/opt/webui_flux2")

from kasa import KasaHatasi
from kasa_modules.backup import sistem_yedegi_geri_yukleme_noktasi_derle


class GeriYuklemeNoktasiTestleri(unittest.TestCase):
    def setUp(self):
        self.kok = tempfile.mkdtemp()
        self.ayar_klasoru = tempfile.mkdtemp()
        with open(os.path.join(self.ayar_klasoru, "system-settings.json"),
                  "w", encoding="utf-8") as stream:
            stream.write(
                '{"schema":1,"default_download_order":["zimage","llm_26b"],'
                '"model_instances":[]}')
        self.ayar_yolu = os.path.join(self.ayar_klasoru, "system-settings.json")
        os.makedirs(os.path.join(self.kok, "kasalar"))

    def tearDown(self):
        shutil.rmtree(self.kok, ignore_errors=True)
        shutil.rmtree(self.ayar_klasoru, ignore_errors=True)

    def test_olusturur_ve_manifest_dondurur(self):
        cikti = os.path.join(self.kok, "nokta.tar.zst")
        manifest = sistem_yedegi_geri_yukleme_noktasi_derle(
            self.kok, self.ayar_yolu, cikti)
        self.assertTrue(os.path.isfile(cikti))
        self.assertEqual(manifest["download_order"], ["zimage", "llm_26b"])
        self.assertEqual(manifest["encryption"], "none")
        self.assertFalse(manifest["backup_password_required"])
        import subprocess as _sp
        liste = _sp.run(["tar", "--use-compress-program=zstd", "-tf", cikti],
                        capture_output=True, text=True, check=True).stdout.split()
        isimler = liste
        self.assertIn("payload/manifest.json", isimler)
        self.assertIn("payload/global-settings/system-settings.json", isimler)
        self.assertNotIn("payload/kullanicilar.json", isimler)

    def test_sifrelenmemiş_kullanici_dosyasi_engeller(self):
        calisma = os.path.join(self.kok, "calisma", "kullanici1")
        os.makedirs(calisma)
        with open(os.path.join(calisma, "gecici.json"), "w", encoding="utf-8"):
            pass
        cikti = os.path.join(self.kok, "nokta.tar.zst")
        with self.assertRaises(KasaHatasi):
            sistem_yedegi_geri_yukleme_noktasi_derle(
                self.kok, self.ayar_yolu, cikti)
        self.assertFalse(os.path.exists(cikti))

    def test_surumlu_ayar_manifesti_ve_surumlu_dosya_iceride(self):
        import hashlib, json as _json
        icerik = _json.dumps({"schema": 1,
                              "default_download_order": ["llm_26b"],
                              "model_instances": []}).encode()
        ad = "system-settings-%019d-%s-%s.json" % (
            1700000000000000001, "0123456789abcdef",
            hashlib.sha256(icerik).hexdigest())
        with open(os.path.join(self.ayar_klasoru, ad), "wb") as stream:
            stream.write(icerik)
        os.remove(self.ayar_yolu)
        cikti = os.path.join(self.kok, "nokta.tar.zst")
        manifest = sistem_yedegi_geri_yukleme_noktasi_derle(
            self.kok, self.ayar_yolu, cikti)
        self.assertEqual(manifest["download_order"], ["llm_26b"])
        import subprocess as _sp
        liste = _sp.run(["tar", "--use-compress-program=zstd", "-tf", cikti],
                        capture_output=True, text=True, check=True).stdout.split()
        self.assertIn("payload/global-settings/" + ad, liste)
        self.assertNotIn("payload/global-settings/system-settings.json", liste)

    def test_kasalardaki_sembolik_bag_engeller(self):
        hedef = os.path.join(self.kok, "duz-veri.txt")
        with open(hedef, "w", encoding="utf-8") as stream:
            stream.write("sifresiz")
        os.symlink(hedef, os.path.join(self.kok, "kasalar", "kullanici1.tar.gpg"))
        cikti = os.path.join(self.kok, "nokta.tar.zst")
        with self.assertRaises(KasaHatasi):
            sistem_yedegi_geri_yukleme_noktasi_derle(
                self.kok, self.ayar_yolu, cikti)
        self.assertFalse(os.path.exists(cikti))

    def test_sifresiz_kasa_tarihi_engeller(self):
        with open(os.path.join(self.kok, "kasalar", "kullanici1.tar"), "wb"):
            pass
        cikti = os.path.join(self.kok, "nokta.tar.zst")
        with self.assertRaises(KasaHatasi):
            sistem_yedegi_geri_yukleme_noktasi_derle(
                self.kok, self.ayar_yolu, cikti)
        self.assertFalse(os.path.exists(cikti))


class GeriYuklemeUygulamaTestleri(unittest.TestCase):
    """server.py tarafı: arşiv doğrulama + ayar dosyalarının değişimi."""

    def setUp(self):
        self.kok = tempfile.mkdtemp()
        self.ayar_klasoru = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.kok, "kasalar"))
        with open(os.path.join(self.ayar_klasoru, "system-settings.json"),
                  "w", encoding="utf-8") as stream:
            stream.write('{"schema":1,"default_download_order":["zimage"],'
                         '"model_instances":[]}')
        self.ayar_yolu = os.path.join(self.ayar_klasoru, "system-settings.json")

    def tearDown(self):
        shutil.rmtree(self.kok, ignore_errors=True)
        shutil.rmtree(self.ayar_klasoru, ignore_errors=True)

    def _arsiv(self):
        cikti = os.path.join(self.kok, "nokta.tar.zst")
        sistem_yedegi_geri_yukleme_noktasi_derle(self.kok, self.ayar_yolu, cikti)
        return cikti

    def test_uygula_surumlu_eski_ayari_yenisiyle_degistirir(self):
        import types
        import server
        arsiv = self._arsiv()
        hedef_klasor = os.path.join(self.kok, "hedef")
        os.makedirs(hedef_klasor)
        eski_surum = "system-settings-1700000000000000002-0123456789abcdef-" \
            + "a" * 64 + ".json"
        for ad in ("system-settings.json", eski_surum):
            with open(os.path.join(hedef_klasor, ad), "w", encoding="utf-8") as s:
                s.write('{"schema":1,"default_download_order":["eski"]}')
        eski_pod_setup = getattr(server, "pod_setup", None)
        server.pod_setup = types.SimpleNamespace(
            _system_settings_path=_path(hedef_klasor) / "system-settings.json")
        try:
            manifest = server._geri_yukleme_ayarlarini_uygula(arsiv)
        finally:
            if eski_pod_setup is None:
                del server.pod_setup
            else:
                server.pod_setup = eski_pod_setup
        self.assertEqual(manifest["download_order"], ["zimage"])
        kalan = sorted(os.listdir(hedef_klasor))
        self.assertEqual(kalan, ["system-settings.json"])
        with open(os.path.join(hedef_klasor, "system-settings.json"),
                  encoding="utf-8") as s:
            self.assertIn("zimage", s.read())

    def test_beklenmedik_uye_reddedilir_ve_ayarlara_dokunulmaz(self):
        import subprocess as _sp
        import types
        import server
        sahte_kok = os.path.join(self.kok, "sahte")
        os.makedirs(os.path.join(sahte_kok, "payload", "global-settings"))
        with open(os.path.join(sahte_kok, "payload", "manifest.json"),
                  "w", encoding="utf-8") as s:
            s.write('{"version":1,"encryption":"none"}')
        with open(os.path.join(sahte_kok, "payload", "global-settings",
                               "system-settings.json"), "w", encoding="utf-8") as s:
            s.write('{"schema":1}')
        with open(os.path.join(sahte_kok, "payload", "kullanici-duz.txt"),
                  "w", encoding="utf-8") as s:
            s.write("sifresiz")
        arsiv = os.path.join(self.kok, "sahte.tar.zst")
        _sp.run(["tar", "--use-compress-program=zstd", "-cf", arsiv,
                 "-C", sahte_kok, "payload"], check=True)
        with self.assertRaises(RuntimeError):
            server._geri_yukleme_ayarlarini_hazirla(arsiv)


def _path(klasor):
    from pathlib import Path
    return Path(klasor)
