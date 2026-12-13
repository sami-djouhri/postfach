"""Was aus der Antwort des Sprachmodells wird, und was davon im Brief landet.

Kein Netz: ``httpx.AsyncClient.post`` liefert eine vorbereitete Antwort. Die
Antworten sind so, wie kleine lokale Modelle sie tatsaechlich schicken:
Codeblock drumherum, ``null`` statt Text, Liste statt Objekt.

Lauf: ``bash run-tests.sh``
"""
import asyncio
import json
import unittest
from unittest import mock

import httpx


def _antwort(inhalt: str, status: int = 200):
    async def post(self, url, json=None, **kw):
        post.payload = json
        return httpx.Response(status, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": inhalt}}]})
    return post


class Analyse(unittest.TestCase):
    def setUp(self):
        from app.services.llm_service import LlmService

        async def verfuegbar(_self):
            return True

        p = mock.patch.object(LlmService, "is_available", verfuegbar)
        p.start()
        self.addCleanup(p.stop)
        self.svc = LlmService()

    def analyse(self, inhalt, text="Erfundener Brief", status=200):
        post = _antwort(inhalt, status)
        with mock.patch.object(httpx.AsyncClient, "post", post):
            ergebnis = asyncio.run(self.svc.analyze(text))
        return ergebnis, post

    def test_codeblock_und_umlaute(self):
        inhalt = "```json\n" + json.dumps({
            "absender": "Gemeinde Müsterhausen", "kategorie": "Behoerde",
            "titel": "Grundsteuer 2027", "zusammenfassung": "Bescheid über Grundsteuer.",
            "fristen": [{"typ": "zahlung", "datum": "2027-02-15", "beschreibung": "Rate"}],
        }, ensure_ascii=False) + "\n```"
        e, _ = self.analyse(inhalt)
        self.assertIsNone(e.error)
        self.assertEqual(e.absender, "Gemeinde Müsterhausen")
        self.assertEqual([(f.typ, f.datum) for f in e.fristen], [("zahlung", "2027-02-15")])

    def test_kein_json_ist_ein_fehler_kein_absturz(self):
        e, _ = self.analyse("Leider kann ich das nicht.")
        self.assertIsNotNone(e.error)

    def test_json_ohne_objekt_ist_ein_fehler_kein_absturz(self):
        """Vorher: ``result.get`` auf einer Liste, AttributeError bis in die Route (500)."""
        for inhalt in ('["Rechnung"]', '"nur Text"', "42", "null"):
            e, _ = self.analyse(inhalt)
            self.assertIsNotNone(e.error, inhalt)

    def test_null_und_falsche_typen_in_den_feldern(self):
        """Vorher: ``"typ": null`` oder ein Absender als Liste warf ValidationError (500)."""
        inhalt = json.dumps({
            "absender": ["Firma", "Abteilung"], "kategorie": None, "titel": 7,
            "zusammenfassung": "Kurz.",
            "fristen": [
                {"typ": None, "datum": "2027-03-01", "beschreibung": "zahlen"},
                {"typ": "antwort", "datum": None, "beschreibung": "fehlt"},
                {"typ": "termin", "datum": "2027-04-01"},
                "kein Objekt",
            ],
        })
        e, _ = self.analyse(inhalt)
        self.assertIsNone(e.error)
        self.assertIsNone(e.absender)
        self.assertIsNone(e.titel)
        self.assertEqual(e.zusammenfassung, "Kurz.")
        self.assertEqual([(f.typ, f.datum) for f in e.fristen], [("termin", "2027-03-01")])

    def test_kein_antworttext_im_log(self):
        """Die Antwort des Modells gibt den Brief wieder, sie gehoert nicht ins Log."""
        geheim = "Kontonummer-Zitronenfalter-4711"
        for inhalt in (f"Kein JSON, aber {geheim}", json.dumps([geheim])):
            with self.assertLogs("app.services.llm_service", level="DEBUG") as log:
                e, _ = self.analyse(inhalt)
            self.assertIsNotNone(e.error)
            self.assertNotIn(geheim, "\n".join(log.output), inhalt)

    def test_fristen_null_statt_liste(self):
        e, _ = self.analyse(json.dumps({"zusammenfassung": "x", "fristen": None}))
        self.assertEqual(e.fristen, [])

    def test_serverfehler_und_zeitlimit(self):
        e, _ = self.analyse("{}", status=500)
        self.assertTrue(e.error.startswith("KI-Fehler"))

        async def zu_langsam(self, url, **kw):
            raise httpx.ReadTimeout("zu langsam")
        with mock.patch.object(httpx.AsyncClient, "post", zu_langsam):
            e = asyncio.run(self.svc.analyze("Text"))
        self.assertIn("Timeout", e.error)

    def test_langer_text_wird_gekuerzt(self):
        _, post = self.analyse("{}", text="ä" * 5000)
        self.assertEqual(len(post.payload["messages"][1]["content"]), 3000)

    def test_leerer_text_fragt_gar_nicht(self):
        async def nie(self, *a, **k):
            raise AssertionError("darf nicht gerufen werden")
        with mock.patch.object(httpx.AsyncClient, "post", nie):
            self.assertIsNotNone(asyncio.run(self.svc.analyze("  \n ")).error)


class Uebernahme(unittest.TestCase):
    """``_apply_llm_result``: was der Nutzer schon gesetzt hat, bleibt."""

    def brief(self, **kw):
        from app.models import Letter
        kw.setdefault("title", "Brief vom 2027-01-05")
        return Letter(user_id=1, **kw)

    def ergebnis(self, **kw):
        from app.schemas import LlmAnalysisResult
        return LlmAnalysisResult(**kw)

    def anwenden(self, brief, ergebnis):
        from app.api.routes_letters import _apply_llm_result
        _apply_llm_result(brief, ergebnis)
        return brief

    def test_eigener_absender_und_titel_bleiben(self):
        b = self.anwenden(self.brief(sender="Eigene Angabe", title="Mietvertrag Garage"),
                          self.ergebnis(absender="Modell", titel="Etwas anderes"))
        self.assertEqual((b.sender, b.title), ("Eigene Angabe", "Mietvertrag Garage"))

    def test_platzhaltertitel_wird_ersetzt(self):
        for alt in ("Brief vom 2027-01-05", "Upload 3", "IMG_0042.JPG", "scan.pdf", "", "Quick-Scan"):
            b = self.anwenden(self.brief(title=alt), self.ergebnis(titel="  Rechnung   Strom  "))
            self.assertEqual(b.title, "Rechnung Strom", alt)

    def test_titel_aus_erstem_satz_und_hoechstens_80_zeichen(self):
        b = self.anwenden(self.brief(), self.ergebnis(zusammenfassung="Mahnung zur Rate. Danach mehr."))
        self.assertEqual(b.title, "Mahnung zur Rate")
        b = self.anwenden(self.brief(), self.ergebnis(titel="x" * 200))
        self.assertEqual(len(b.title), 80)

    def test_nur_bekannte_kategorien(self):
        b = self.anwenden(self.brief(category="Bank"), self.ergebnis(kategorie="Werbung"))
        self.assertEqual(b.category, "Bank")
        b = self.anwenden(self.brief(), self.ergebnis(kategorie="Versicherung"))
        self.assertEqual(b.category, "Versicherung")

    def test_absender_auf_spaltenbreite(self):
        b = self.anwenden(self.brief(), self.ergebnis(absender="A" * 500))
        self.assertEqual(len(b.sender), 200)


if __name__ == "__main__":
    unittest.main()
