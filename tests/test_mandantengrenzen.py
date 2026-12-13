"""Zugriff ueber Mandantengrenzen: Tags, Briefe, Dateien, Absender, Vertraege, Suche.

Jeder Test prueft, dass Konto A an den Bestand von B nicht herankommt, weder
lesend noch schreibend, und dass der eigene Weg dabei weiter traegt. Gelaufen
wird gegen die ausgelieferte App mit Wegwerf-Datenbank aus den Migrationen.

Lauf: ``bash run-tests.sh``
"""
import os
import unittest

from _pruefapp import Basis

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32  # Inhalt egal, OCR laeuft hier nicht


class Tags(Basis):
    def test_gleicher_name_je_mandant_erlaubt_doppelt_nicht(self):
        r = self.client.post("/api/tags", json={"name": "Steuer", "color": "#112233"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(self.client.post("/api/tags", json={"name": "Steuer"}).status_code, 422)
        self.als = self.b
        self.assertEqual(self.client.post("/api/tags", json={"name": "Steuer"}).status_code, 201)
        self.assertEqual([t["name"] for t in self.client.get("/api/tags").json()], ["Steuer"])

    def test_farbe_wird_geprueft(self):
        for farbe in ("rot", "#12345", "#1234567", "#GGGGGG", ""):
            r = self.client.post("/api/tags", json={"name": "x", "color": farbe})
            self.assertEqual(r.status_code, 422, farbe)

    def test_fremden_tag_loeschen_geht_nicht(self):
        self.als = self.b
        tag_b = self.client.post("/api/tags", json={"name": "privat"}).json()["id"]
        self.als = self.a
        self.assertEqual(self.client.delete(f"/api/tags/{tag_b}").status_code, 422)
        self.als = self.b
        self.assertEqual([t["id"] for t in self.client.get("/api/tags").json()], [tag_b])

    def test_fremde_tag_ids_haengen_nicht_am_eigenen_brief(self):
        self.als = self.b
        tag_b = self.client.post("/api/tags", json={"name": "fremd"}).json()["id"]
        self.als = self.a
        tag_a = self.client.post("/api/tags", json={"name": "eigen"}).json()["id"]
        r = self.client.post("/api/letters", json={"title": "Neu", "tag_ids": [tag_a, tag_b]})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual([t["id"] for t in r.json()["tags"]], [tag_a])
        lid = r.json()["id"]
        r = self.client.put(f"/api/letters/{lid}", json={"tag_ids": [tag_b]})
        self.assertEqual(r.json()["tags"], [])


class Briefe(Basis):
    def test_fremder_brief_ist_unsichtbar_und_unveraenderlich(self):
        fremd = self.brief(self.b, title="Fremd", notes="geheim")
        self.assertEqual(self.client.get(f"/api/letters/{fremd.id}").status_code, 422)
        self.assertEqual(self.client.put(f"/api/letters/{fremd.id}",
                                         json={"notes": "ueberschrieben"}).status_code, 422)
        self.assertEqual(self.client.delete(f"/api/letters/{fremd.id}").status_code, 422)
        self.assertEqual(self.client.delete(f"/api/letters/{fremd.id}",
                                            params={"hard": True}).status_code, 422)
        self.assertEqual(self.client.post(f"/api/letters/{fremd.id}/restore").status_code, 422)
        self.assertEqual(self.client.get(f"/api/letters/{fremd.id}/frist-vorschlag").status_code, 422)
        from app.models import Letter
        s = self.Sitzung()
        try:
            l = s.get(Letter, fremd.id)
            self.assertEqual(l.notes, "geheim")
            self.assertIsNone(l.deleted_at)
        finally:
            s.close()

    def test_absenderliste_und_statistik_nur_eigene(self):
        self.brief(self.a, sender="Amt Beispiel")
        self.brief(self.b, sender="Fremdfirma")
        self.assertEqual(self.client.get("/api/letters/senders").json(), ["Amt Beispiel"])
        s = self.client.get("/api/stats").json()
        self.assertEqual(s["total_letters"], 1)

    def test_papierkorb_und_wiederherstellen(self):
        l = self.brief(self.a, title="Wegwerfen")
        self.assertEqual(self.client.delete(f"/api/letters/{l.id}").status_code, 204)
        self.assertNotIn(l.id, [x["id"] for x in self.client.get("/api/letters").json()])
        geloescht = self.client.get("/api/letters", params={"show_deleted": True}).json()
        self.assertEqual([x["id"] for x in geloescht], [l.id])
        # Zweites Loeschen ist kein Fehler.
        self.assertEqual(self.client.delete(f"/api/letters/{l.id}").status_code, 204)
        self.assertEqual(self.client.post(f"/api/letters/{l.id}/restore").status_code, 200)
        self.assertIn(l.id, [x["id"] for x in self.client.get("/api/letters").json()])


class Dateien(Basis):
    def hochladen(self, lid, inhalt=PNG, typ="image/png", name="seite.png"):
        return self.client.post(f"/api/letters/{lid}/files", files={"file": (name, inhalt, typ)})

    def dateien_von(self, user_id):
        ordner = os.path.join(self.ablage, str(user_id))
        return sorted(os.listdir(ordner)) if os.path.isdir(ordner) else []

    def test_upload_zaehlt_seiten_und_setzt_ocr_zurueck(self):
        l = self.brief(self.a, title="Mehrseitig")
        r1 = self.hochladen(l.id)
        r2 = self.hochladen(l.id, b"%PDF-1.4 erfunden", "application/pdf", "Seite 2 äöü.pdf")
        self.assertEqual((r1.status_code, r2.status_code), (201, 201), r2.text)
        self.assertEqual([r1.json()["page_number"], r2.json()["page_number"]], [1, 2])
        self.assertTrue(r2.json()["filename"].endswith(".pdf"))
        self.assertEqual(r2.json()["original_filename"], "Seite 2 äöü.pdf")
        self.assertEqual(len(self.dateien_von(self.a)), 2)
        brief = self.client.get(f"/api/letters/{l.id}").json()
        self.assertEqual(brief["ocr_status"], "pending")

    def test_falscher_typ_und_zu_gross_legen_nichts_ab(self):
        from unittest import mock
        from app.config import settings
        l = self.brief(self.a)
        self.assertEqual(self.hochladen(l.id, b"MZ", "application/x-msdownload", "a.exe").status_code, 422)
        self.assertEqual(self.hochladen(l.id, b"<svg/>", "image/svg+xml", "a.svg").status_code, 422)
        with mock.patch.object(settings, "MAX_UPLOAD_SIZE", 10):
            self.assertEqual(self.hochladen(l.id, b"x" * 11).status_code, 422)
            self.assertEqual(self.hochladen(l.id, b"x" * 10).status_code, 201)
        self.assertEqual(len(self.dateien_von(self.a)), 1)

    def test_upload_an_fremden_brief_schreibt_nichts(self):
        fremd = self.brief(self.b)
        self.assertEqual(self.hochladen(fremd.id).status_code, 422)
        self.assertEqual(self.dateien_von(self.a), [])
        self.assertEqual(self.dateien_von(self.b), [])

    def test_download_nur_eigene_und_nur_passende_datei(self):
        mein = self.brief(self.a)
        datei = self.hochladen(mein.id).json()
        r = self.client.get(f"/api/letters/{mein.id}/files/{datei['id']}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, PNG)
        # Andere Brief-ID mit derselben Datei-ID: kein Zugriff ueber Umwege.
        anderer = self.brief(self.a)
        self.assertEqual(self.client.get(f"/api/letters/{anderer.id}/files/{datei['id']}").status_code, 422)
        self.als = self.b
        self.assertEqual(self.client.get(f"/api/letters/{mein.id}/files/{datei['id']}").status_code, 422)
        self.assertEqual(self.client.delete(f"/api/letters/{mein.id}/files/{datei['id']}").status_code, 422)
        self.assertEqual(len(self.dateien_von(self.a)), 1)

    def test_endgueltig_loeschen_raeumt_nur_eigene_dateien(self):
        mein = self.brief(self.a)
        self.hochladen(mein.id)
        self.als = self.b
        fremd = self.brief(self.b)
        self.hochladen(fremd.id)
        self.als = self.a
        self.assertEqual(self.client.delete(f"/api/letters/{mein.id}", params={"hard": True}).status_code, 204)
        self.assertEqual(self.dateien_von(self.a), [])
        self.assertEqual(len(self.dateien_von(self.b)), 1)
        from app.models import Letter, LetterFile
        s = self.Sitzung()
        try:
            self.assertIsNone(s.get(Letter, mein.id))
            self.assertEqual(s.query(LetterFile).filter_by(letter_id=mein.id).count(), 0)
        finally:
            s.close()


class Absender(Basis):
    def setUp(self):
        super().setUp()
        from app.services import correspondent_service as cs
        self.cs = cs
        self.eins = cs.get_or_create(self.db, self.a, "Stadtwerk Muster")
        self.zwei = cs.get_or_create(self.db, self.a, "Kasse Beispiel")
        self.fremd = cs.get_or_create(self.db, self.b, "Stadtwerk Muster")
        self.db.commit()

    def test_get_or_create_normalisiert_und_trennt_mandanten(self):
        self.assertEqual(self.cs.get_or_create(self.db, self.a, "  stadtwerk\tMUSTER ").id, self.eins.id)
        self.assertNotEqual(self.fremd.id, self.eins.id)
        self.assertIsNone(self.cs.get_or_create(self.db, self.a, "   "))
        self.assertIsNone(self.cs.get_or_create(self.db, self.a, None))

    def test_fremder_absender_nicht_lesbar_nicht_aenderbar(self):
        self.assertEqual(self.client.get(f"/api/correspondents/{self.fremd.id}").status_code, 404)
        self.assertEqual(self.client.patch(f"/api/correspondents/{self.fremd.id}",
                                           json={"notes": "x"}).status_code, 404)
        self.assertEqual({c["id"] for c in self.client.get("/api/correspondents").json()},
                         {self.eins.id, self.zwei.id})

    def test_zusammenfuehren_nicht_ueber_mandanten(self):
        l = self.brief(self.b, correspondent_id=self.fremd.id)
        r = self.client.post(f"/api/correspondents/{self.fremd.id}/merge", json={"target_id": self.eins.id})
        self.assertEqual(r.status_code, 404)
        r = self.client.post(f"/api/correspondents/{self.eins.id}/merge", json={"target_id": self.fremd.id})
        self.assertEqual(r.status_code, 404)
        from app.models import Letter
        s = self.Sitzung()
        try:
            self.assertEqual(s.get(Letter, l.id).correspondent_id, self.fremd.id)
        finally:
            s.close()

    def test_zusammenfuehren_verschiebt_und_loescht_quelle(self):
        """Vorher meldete merge 2 verschobene Briefe, und beide standen danach ohne Absender da."""
        l1 = self.brief(self.a, correspondent_id=self.zwei.id)
        l2 = self.brief(self.a, correspondent_id=self.zwei.id)
        r = self.client.post(f"/api/correspondents/{self.zwei.id}/merge", json={"target_id": self.eins.id})
        self.assertEqual(r.json()["moved_letters"], 2, r.text)
        liste = {c["id"]: c["letter_count"] for c in self.client.get("/api/correspondents").json()}
        self.assertEqual(liste, {self.eins.id: 2})
        from app.models import Letter
        s = self.Sitzung()
        try:
            self.assertEqual({s.get(Letter, l1.id).correspondent_id,
                              s.get(Letter, l2.id).correspondent_id}, {self.eins.id})
        finally:
            s.close()

    def test_umbenennen_auf_vorhandenen_namen_ist_409_kein_500(self):
        """Vorher: IntegrityError aus dem Unique-Index, die Anfrage endete als 500."""
        r = self.client.patch(f"/api/correspondents/{self.zwei.id}", json={"name": "STADTWERK  muster"})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self.client.get(f"/api/correspondents/{self.zwei.id}").json()["name"],
                         "Kasse Beispiel")
        # Umbenennen auf einen freien Namen traegt weiter, auch nur in der Schreibweise.
        r = self.client.patch(f"/api/correspondents/{self.eins.id}", json={"name": "Stadtwerk MUSTER"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["normalized"], "stadtwerk muster")

    def test_unbekannte_felder_abgewiesen(self):
        r = self.client.patch(f"/api/correspondents/{self.eins.id}", json={"user_id": self.b})
        self.assertEqual(r.status_code, 400)


class Vertraege(Basis):
    def test_fremdes_konto_unsichtbar(self):
        self.als = self.b
        kid = self.client.post("/api/accounts", json={"name": "Strom B"}).json()["id"]
        self.als = self.a
        self.assertEqual(self.client.get(f"/api/accounts/{kid}").status_code, 404)
        self.assertEqual(self.client.patch(f"/api/accounts/{kid}", json={"notes": "x"}).status_code, 404)
        self.assertEqual(self.client.delete(f"/api/accounts/{kid}").status_code, 404)
        self.assertEqual(self.client.get("/api/accounts").json(), [])
        r = self.client.post("/api/accounts", json={"name": "x", "user_id": self.b})
        self.assertEqual(r.status_code, 400)

    def test_fremder_absender_nicht_verknuepfbar(self):
        """Ein Vertragskonto darf nicht auf den Absender eines anderen Mandanten zeigen."""
        from app.services import correspondent_service as cs
        fremd = cs.get_or_create(self.db, self.b, "Fremdversorger")
        eigen = cs.get_or_create(self.db, self.a, "Eigenversorger")
        self.db.commit()
        for falsch in (fremd.id, 99999, True, "1"):
            r = self.client.post("/api/accounts", json={"name": "Gas", "correspondent_id": falsch})
            self.assertEqual(r.status_code, 400, (falsch, r.text))
        r = self.client.post("/api/accounts", json={"name": "Gas", "correspondent_id": eigen.id})
        self.assertEqual(r.status_code, 201, r.text)
        kid = r.json()["id"]
        r = self.client.patch(f"/api/accounts/{kid}", json={"correspondent_id": fremd.id})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self.client.get(f"/api/accounts/{kid}").json()["correspondent_id"], eigen.id)


class Suche(Basis):
    def test_fremde_treffer_verdraengen_eigene_nicht(self):
        """FTS sortierte und begrenzte ueber alle Mandanten, gefiltert wurde danach.

        Mit ``limit=2`` und drei hoeher bewerteten Treffern bei B bekam A eine
        leere Liste, obwohl er selbst einen Treffer hat.
        """
        for i in range(3):
            self.brief(self.b, title=f"Wasserzaehler Wasserzaehler Ablesung {i}")
        mein = self.brief(self.a, title="Ablesung Wasserzaehler", notes="Keller")
        r = self.client.get("/api/search", params={"q": "Wasserzaehler", "limit": 2})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([x["id"] for x in r.json()], [mein.id])

    def test_blaettern_bleibt_im_eigenen_bestand(self):
        eigene = [self.brief(self.a, title=f"Mahnung Nummer {i}").id for i in range(3)]
        for i in range(4):
            self.brief(self.b, title=f"Mahnung fremd {i}")
        seiten = []
        for skip in (0, 2):
            r = self.client.get("/api/search", params={"q": "Mahnung", "limit": 2, "skip": skip})
            seiten += [x["id"] for x in r.json()]
        self.assertEqual(sorted(seiten), sorted(eigene))

    def test_geloeschte_und_unicode(self):
        self.brief(self.a, title="Bußgeldbescheid Straße")
        weg = self.brief(self.a, title="Bußgeld alt")
        from datetime import datetime
        weg.deleted_at = datetime(2026, 11, 1)
        self.db.commit()
        r = self.client.get("/api/search", params={"q": "Bußgeld"})
        titel = [x["title"] for x in r.json()]
        self.assertEqual(titel, ["Bußgeldbescheid Straße"])
        # Nur Sonderzeichen: Rueckfall auf LIKE, kein Fehler.
        self.assertEqual(self.client.get("/api/search", params={"q": "%_"}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
