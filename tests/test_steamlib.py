"""Tests fuer den appinfo-Leser, mit selbst erzeugten Dateien:  python3 -m unittest discover tests"""

import hashlib
import random
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "splitplay"))
import steamlib  # noqa: E402


def binkv(d: dict, strings: list[str] | None) -> bytes:
    """Binaere KeyValues. Mit strings stehen statt der Schluessel deren Nummern in der Tabelle."""
    out = b""
    for k, v in d.items():
        if strings is None:
            key = k.encode() + b"\x00"
        else:
            if k not in strings:
                strings.append(k)
            key = struct.pack("<I", strings.index(k))
        if isinstance(v, dict):
            out += b"\x00" + key + binkv(v, strings)
        elif isinstance(v, int):
            out += b"\x02" + key + struct.pack("<i", v)
        else:
            out += b"\x01" + key + v.encode() + b"\x00"
    return out + b"\x08"


def app(appid: int, cats) -> dict:
    return {"appinfo": {"appid": appid, "common": {"name": f"Spiel {appid}",
                                                   "category": {f"category_{c}": 1 for c in cats}}}}


def old_file(apps: dict[int, set[int]], magic: int) -> bytes:
    """appinfo.vdf, v28 (Schluessel im Klartext) oder v29 (Zeichenketten-Tabelle am Ende)."""
    strings = [] if magic == 0x07564429 else None
    body = b""
    for appid, cats in apps.items():
        kv = binkv(app(appid, cats), strings)
        body += struct.pack("<II", appid, 60 + len(kv)) + bytes(60) + kv
    body += struct.pack("<I", 0)
    head = struct.pack("<II", magic, 1)
    if strings is None:
        return head + body
    table = struct.pack("<I", len(strings)) + b"".join(s.encode() + b"\x00" for s in strings)
    return head + struct.pack("<q", 16 + len(body)) + body + table


def new_file(apps: dict[int, set[int]], number: int = 0, meta_sizes=(64,)) -> bytes:
    """appinfo_XX.vdf. meta_sizes: Laengen der Metadaten, reihum pro App."""
    strings: list[str] = []
    table = data = b""
    for i, (appid, cats) in enumerate(apps.items()):
        kv = binkv(app(appid, cats), strings)
        blob = hashlib.sha1(kv).digest() + kv
        meta = bytes(meta_sizes[i % len(meta_sizes)])
        table += struct.pack("<4I", appid, len(data), len(blob), len(meta)) + meta
        data += blob
    names = b"".join(s.encode() + b"\x00" for s in strings)
    return struct.pack("<11I", 0x0756442A, 1, number, 256, len(apps), len(table),
                       len(strings), len(names), len(data), 0, 0) + table + names + data


APPS = {10: {24, 39, 44}, 2328750: {24, 28, 39, 44}, 30: set(), 40: {1}}


class AppinfoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "appcache" / "appinfo").mkdir(parents=True)

    def write_old(self, data: bytes):
        (self.root / "appcache" / "appinfo.vdf").write_bytes(data)

    def write_new(self, data: bytes, number: int = 0):
        (self.root / "appcache" / "appinfo" / f"appinfo_{number:02x}.vdf").write_bytes(data)

    def read(self, wanted=None):
        return steamlib.read_appinfo_categories(self.root, wanted)

    def test_v28(self):
        self.write_old(old_file(APPS, 0x07564428))
        self.assertEqual(self.read(), APPS)

    def test_v29(self):
        self.write_old(old_file(APPS, 0x07564429))
        self.assertEqual(self.read(), APPS)

    def test_neues_format_ueber_mehrere_dateien(self):
        self.write_new(new_file({10: {24}, 20: {39, 44}}, 0x00), 0x00)
        self.write_new(new_file({}, 0x01), 0x01)
        self.write_new(new_file({2328750: {24, 28, 39, 44}}, 0xFF), 0xFF)
        self.assertEqual(self.read(), {10: {24}, 20: {39, 44}, 2328750: {24, 28, 39, 44}})

    def test_metadaten_verschieden_lang(self):
        self.write_new(new_file(APPS, meta_sizes=(64, 68, 72)))
        self.assertEqual(self.read(), APPS)

    def test_nur_gesuchte_spiele(self):
        self.write_old(old_file(APPS, 0x07564429))
        self.write_new(new_file({50: {24}, 60: {37}}))
        self.assertEqual(self.read({10, 60, 999}), {10: APPS[10], 60: {37}})

    def test_ordner_gilt_vor_alter_datei(self):
        self.write_old(old_file({10: {1}, 20: {24}}, 0x07564428))
        self.write_new(new_file({10: {39}}))
        self.assertEqual(self.read(), {10: {39}, 20: {24}})

    def test_nichts_da(self):
        self.assertEqual(self.read(), {})
        (self.root / "appcache" / "appinfo").rmdir()
        self.assertEqual(self.read(), {})

    def test_unbekanntes_format(self):
        self.write_new(struct.pack("<I", 0x0756442B) + bytes(200))
        self.assertEqual(self.read(), {})

    def test_abgeschnitten(self):
        """An jeder Stelle abgeschnitten: kein Absturz, und was lesbar ist, stimmt."""
        for name, data, write in (("v28", old_file(APPS, 0x07564428), self.write_old),
                                  ("v29", old_file(APPS, 0x07564429), self.write_old),
                                  ("neu", new_file(APPS), self.write_new)):
            for n in range(len(data)):
                with self.subTest(format=name, laenge=n):
                    write(data[:n])
                    self.assertLessEqual(self.read().items(), APPS.items())
            write(b"")

    def test_kaputte_datei_stoert_andere_nicht(self):
        self.write_new(new_file({10: {24}}, 0)[:-5], 0)
        self.write_new(new_file({20: {39}}, 1), 1)
        self.assertEqual(self.read(), {20: {39}})

    def test_zufaellig_beschaedigt(self):
        """Halb ueberschriebene Dateien duerfen Unsinn enthalten, aber nichts ausloesen."""
        rnd = random.Random(1)
        for data, write in ((old_file(APPS, 0x07564428), self.write_old),
                            (old_file(APPS, 0x07564429), self.write_old),
                            (new_file(APPS), self.write_new)):
            for _ in range(500):
                broken = bytearray(data)
                for _ in range(rnd.randint(1, 8)):
                    broken[rnd.randrange(4, len(broken))] = rnd.randrange(256)
                write(bytes(broken))
                self.read()
            write(b"")

    def test_common_ist_kein_abschnitt(self):
        for kv in ({"appinfo": 5}, {"appinfo": {"common": "x"}}, {"appinfo": {"common": {"category": 1}}}, {}):
            self.assertEqual(steamlib._store_categories(kv), set())


if __name__ == "__main__":
    unittest.main()
