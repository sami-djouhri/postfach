"""Scheitert das Ablegen einer Datei nach dem Anlegen des Briefs, bleibt nichts
zurueck: kein leerer Brief, keine Datei ohne DB-Verweis.

Simuliert wird ein OSError beim Schreiben der zweiten Datei. Alle Briefe und
Inhalte sind erfunden. Lauf: ``bash run-tests.sh``
"""
import builtins
import os
from unittest import mock

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from _pruefapp import Basis
from test_app_zugang import JPEG, PDF, PNG, AppBasis

_echtes_open = builtins.open


def _zweite_schreibung_scheitert():
    zaehler = {"n": 0}

    def _open(pfad, modus="r", *a, **k):
        if "w" in modus:
            zaehler["n"] += 1
            if zaehler["n"] == 2:
                # Die Datei entsteht und ist halb geschrieben, dann bricht es ab.
                with _echtes_open(pfad, modus, *a, **k) as f:
                    f.write(b"halb")
                raise OSError(28, "No space left on device")
        return _echtes_open(pfad, modus, *a, **k)

    return _open


class _Pruefung:
    def _ohne_ausnahmen(self):
        from app import main as main_modul
        c = TestClient(main_modul.app, raise_server_exceptions=False)
        self.addCleanup(c.close)
        return c

    def _nichts_uebrig(self):
        from app.models import Letter, LetterFile
        with self.Sitzung() as s:
            self.assertEqual(s.scalar(select(func.count(Letter.id))), 0)
            self.assertEqual(s.scalar(select(func.count(LetterFile.id))), 0)
        dateien = [n for _, _, ns in os.walk(self.ablage) for n in ns]
        self.assertEqual(dateien, [])


class AppUpload(AppBasis, _Pruefung):
    def test_zweiter_anhang_scheitert(self):
        from app.api import routes_letters
        c = self._ohne_ausnahmen()
        with mock.patch.object(routes_letters, "open", _zweite_schreibung_scheitert(), create=True):
            r = c.post("/api/app/briefe", headers=self.kopf(), data={"titel": "Erfunden"},
                       files=[("dateien", ("s1.jpg", JPEG, "image/jpeg")),
                              ("dateien", ("s2.png", PNG, "image/png")),
                              ("dateien", ("s3.pdf", PDF, "application/pdf"))])
        self.assertEqual(r.status_code, 500)
        self._nichts_uebrig()

    def test_ohne_fehler_bleibt_alles(self):
        r = self.client.post("/api/app/briefe", headers=self.kopf(), data={"titel": "Erfunden"},
                             files=[("dateien", ("s1.pdf", PDF, "application/pdf")),
                                    ("dateien", ("s2.pdf", PDF, "application/pdf"))])
        self.assertEqual(r.status_code, 201, r.text)
        dateien = [n for _, _, ns in os.walk(self.ablage) for n in ns]
        self.assertEqual(len(dateien), 2)


class WebMehrseitig(Basis, _Pruefung):
    def test_quick_scan_multi_zweite_seite_scheitert(self):
        from app.api import routes_letters
        c = self._ohne_ausnahmen()
        with mock.patch.object(routes_letters, "open", _zweite_schreibung_scheitert(), create=True):
            r = c.post("/api/letters/quick-scan-multi",
                       files=[("files", ("s1.pdf", PDF, "application/pdf")),
                              ("files", ("s2.pdf", PDF, "application/pdf"))])
        self.assertEqual(r.status_code, 500)
        self._nichts_uebrig()
