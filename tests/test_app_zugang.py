"""Zugang der nativen App "Saganta Post" (/api/app, Bearer aud=postfach-api).

Geprueft: Token-Pruefung (Signatur, alg, aud, Ablauf, sub, leeres Geheimnis),
Mandantentrennung samt Dateien, Vorrang des Bearers vor Cookie und
X-Saganta-Sub, PATCH nur mit erlaubten Feldern, Upload-Typpruefung an den
ersten Bytes, ``Cache-Control: no-store`` auf jeder Antwort.

Alle Daten sind erfunden. Lauf: ``bash run-tests.sh``
"""
import base64
import hashlib
import hmac
import json
import os
import time
from unittest import mock

from _pruefapp import Basis

GEHEIM = "nur-fuer-den-test-kein-echtes-geheimnis"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
PDF = b"%PDF-1.4\n%erfunden\n"


def _b64(daten: bytes) -> str:
    return base64.urlsafe_b64encode(daten).rstrip(b"=").decode()


def token(sub="SUB-A-test", aud="postfach-api", iss="saganta", exp=None,
          alg="HS256", geheim=GEHEIM, ohne=()):
    kopf = _b64(json.dumps({"alg": alg, "typ": "JWT"}).encode())
    inhalt = {"iss": iss, "aud": aud, "sub": sub,
              "exp": int(time.time()) + 600 if exp is None else exp}
    for k in ohne:
        inhalt.pop(k, None)
    inhalt_b64 = _b64(json.dumps(inhalt).encode())
    sig = hmac.new(geheim.encode(), f"{kopf}.{inhalt_b64}".encode(), hashlib.sha256).digest()
    return f"{kopf}.{inhalt_b64}.{_b64(sig)}"


class AppBasis(Basis):
    def setUp(self):
        super().setUp()
        from app.config import settings
        p = mock.patch.object(settings, "POSTFACH_SAGANTA_BACKEND_SECRET", GEHEIM)
        p.start()
        self.addCleanup(p.stop)
        # Die App-Routen haengen bewusst nicht an get_current_user. Damit ein
        # Test nicht still ueber die Ueberschreibung der Basis gruen wird,
        # faellt sie hier weg.
        from app import main as main_modul
        from app.auth import get_current_user
        main_modul.app.dependency_overrides.pop(get_current_user, None)

    def kopf(self, **kw):
        return {"Authorization": f"Bearer {token(**kw)}"}

    def get(self, pfad, **kw):
        return self.client.get(pfad, headers=self.kopf(**kw))


class TokenPruefung(AppBasis):
    def test_gueltiger_token_traegt(self):
        r = self.get("/api/app/start")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["konto"], {"anzeige": "A"})

    def test_falsche_signatur(self):
        self.assertEqual(self.get("/api/app/start", geheim="anderes").status_code, 401)

    def test_alg_none(self):
        kopf = _b64(json.dumps({"alg": "none"}).encode())
        inhalt = _b64(json.dumps({"iss": "saganta", "aud": "postfach-api",
                                  "sub": "SUB-A-test", "exp": time.time() + 600}).encode())
        for t in (f"{kopf}.{inhalt}.", f"{kopf}.{inhalt}"):
            r = self.client.get("/api/app/start", headers={"Authorization": f"Bearer {t}"})
            self.assertEqual(r.status_code, 401, t)
        # Auch mit gueltiger HMAC-Signatur zaehlt ein fremdes alg nicht.
        self.assertEqual(self.get("/api/app/start", alg="none").status_code, 401)

    def test_falsche_aud(self):
        for aud in ("finanzen-api", ["finanzen-api"], "", None):
            self.assertEqual(self.get("/api/app/start", aud=aud).status_code, 401, aud)
        self.assertEqual(self.get("/api/app/start", aud=["x", "postfach-api"]).status_code, 200)

    def test_falscher_aussteller(self):
        self.assertEqual(self.get("/api/app/start", iss="fremd").status_code, 401)

    def test_abgelaufen_und_ohne_ablauf(self):
        self.assertEqual(self.get("/api/app/start", exp=int(time.time()) - 120).status_code, 401)
        self.assertEqual(self.get("/api/app/start", ohne=("exp",)).status_code, 401)

    def test_ohne_sub(self):
        self.assertEqual(self.get("/api/app/start", ohne=("sub",)).status_code, 401)
        self.assertEqual(self.get("/api/app/start", sub="").status_code, 401)

    def test_leeres_geheimnis_weist_jeden_bearer_ab(self):
        from app.config import settings
        with mock.patch.object(settings, "POSTFACH_SAGANTA_BACKEND_SECRET", ""):
            self.assertEqual(self.get("/api/app/start").status_code, 401)
            self.assertEqual(self.get("/api/app/start", geheim="").status_code, 401)

    def test_unlesbar_und_ohne_kopf(self):
        for wert in ("Bearer", "Bearer x", "Bearer a.b.c", "Bearer %%%.%%%.%%%", "Basic abc"):
            r = self.client.get("/api/app/start", headers={"Authorization": wert})
            self.assertEqual(r.status_code, 401, wert)
        self.assertEqual(self.client.get("/api/app/start").status_code, 401)

    def test_neuer_sub_bekommt_eigenes_leeres_postfach(self):
        r = self.get("/api/app/briefe", sub="SUB-NEU-test")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"briefe": [], "mehr": False})
        from app.models import User
        s = self.Sitzung()
        try:
            self.assertEqual(s.query(User).filter_by(sub="SUB-NEU-test").count(), 1)
        finally:
            s.close()


class Vorrang(AppBasis):
    def test_cookie_und_sub_kopf_zaehlen_nicht(self):
        from app.auth import create_session
        s = self.Sitzung()
        try:
            sitzung_a = create_session(s, self.a)
        finally:
            s.close()
        self.brief(self.a, title="Von A")
        self.brief(self.b, title="Von B")
        self.client.cookies.set("session_id", sitzung_a)
        # Nur Cookie bzw. nur X-Saganta-Sub: kein Zugang.
        self.assertEqual(self.client.get("/api/app/briefe").status_code, 401)
        self.assertEqual(self.client.get("/api/app/briefe",
                                         headers={"X-Saganta-Sub": "SUB-A-test"}).status_code, 401)
        # Bearer von B neben Cookie und Sub-Kopf von A: es gilt B.
        r = self.client.get("/api/app/briefe", headers={
            **self.kopf(sub="SUB-B-test"), "X-Saganta-Sub": "SUB-A-test"})
        self.assertEqual([b["title"] for b in r.json()["briefe"]], ["Von B"])
        # Ein kaputter Bearer faellt nicht auf das Cookie zurueck.
        r = self.client.get("/api/app/briefe", headers={"Authorization": "Bearer kaputt"})
        self.assertEqual(r.status_code, 401)


class Mandantentrennung(AppBasis):
    def _datei(self, letter, inhalt=PNG):
        from app.models import LetterFile
        ordner = os.path.join(self.ablage, str(letter.user_id))
        os.makedirs(ordner, exist_ok=True)
        name = f"{letter.id}_erfunden.png"
        with open(os.path.join(ordner, name), "wb") as f:
            f.write(inhalt)
        lf = LetterFile(letter_id=letter.id, filename=name, original_filename="seite 1.png",
                        content_type="image/png", file_size=len(inhalt), page_number=1)
        self.db.add(lf)
        self.db.commit()
        return lf

    def test_fremder_brief_ist_404_auf_allen_wegen(self):
        fremd = self.brief(self.b, title="Fremd")
        datei = self._datei(fremd)
        k = self.kopf(sub="SUB-A-test")
        c = self.client
        self.assertEqual(c.get(f"/api/app/briefe/{fremd.id}", headers=k).status_code, 404)
        self.assertEqual(c.get(f"/api/app/briefe/{fremd.id}/dateien/{datei.id}",
                               headers=k).status_code, 404)
        self.assertEqual(c.post(f"/api/app/briefe/{fremd.id}/erledigt", headers=k).status_code, 404)
        self.assertEqual(c.delete(f"/api/app/briefe/{fremd.id}/erledigt", headers=k).status_code, 404)
        self.assertEqual(c.patch(f"/api/app/briefe/{fremd.id}", headers=k,
                                 json={"is_archived": True}).status_code, 404)
        # Gleiche Antwort fuer eine Kennung, die es gar nicht gibt.
        self.assertEqual(c.get("/api/app/briefe/999999", headers=k).status_code, 404)
        from app.models import Letter
        s = self.Sitzung()
        try:
            l = s.get(Letter, fremd.id)
            self.assertFalse(l.is_archived)
            self.assertIsNone(l.erledigt_am)
        finally:
            s.close()

    def test_fremde_datei_am_eigenen_brief_ist_404(self):
        eigen = self.brief(self.a, title="Eigen")
        fremd = self.brief(self.b, title="Fremd")
        datei_b = self._datei(fremd)
        r = self.get(f"/api/app/briefe/{eigen.id}/dateien/{datei_b.id}")
        self.assertEqual(r.status_code, 404)

    def test_eigene_datei_kommt_inline(self):
        eigen = self.brief(self.a, title="Eigen")
        datei = self._datei(eigen)
        r = self.get(f"/api/app/briefe/{eigen.id}/dateien/{datei.id}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, PNG)
        self.assertEqual(r.headers["content-type"], "image/png")
        self.assertTrue(r.headers["content-disposition"].startswith("inline"))
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_liste_suche_und_zaehler_nur_eigene(self):
        self.brief(self.a, title="Rechnung Beispielwerk", ocr_text="Stromrechnung erfunden")
        self.brief(self.b, title="Rechnung Fremd", ocr_text="Stromrechnung fremd")
        r = self.get("/api/app/briefe?q=Stromrechnung")
        self.assertEqual([b["title"] for b in r.json()["briefe"]], ["Rechnung Beispielwerk"])
        self.assertEqual(self.get("/api/app/start").json()["offen"], 1)

    def test_papierkorb_ist_unsichtbar(self):
        from datetime import datetime
        l = self.brief(self.a, title="Weg", deleted_at=datetime(2026, 1, 1))
        self.assertEqual(self.get(f"/api/app/briefe/{l.id}").status_code, 404)
        self.assertEqual(self.get("/api/app/briefe").json()["briefe"], [])


class Ansichten(AppBasis):
    def test_offen_erledigt_archiv_und_seiten(self):
        from datetime import datetime
        for i in range(3):
            self.brief(self.a, title=f"Offen {i}")
        self.brief(self.a, title="Erledigt", erledigt_am=datetime(2026, 1, 2))
        l = self.brief(self.a, title="Archiv")
        l.is_archived = True
        self.db.commit()
        titel = lambda r: sorted(b["title"] for b in r.json()["briefe"])  # noqa: E731
        self.assertEqual(titel(self.get("/api/app/briefe")), ["Offen 0", "Offen 1", "Offen 2"])
        self.assertEqual(titel(self.get("/api/app/briefe?ansicht=erledigt")), ["Erledigt"])
        self.assertEqual(titel(self.get("/api/app/briefe?ansicht=archiv")), ["Archiv"])
        self.assertEqual(self.get("/api/app/briefe?ansicht=alles").status_code, 422)
        r = self.get("/api/app/briefe?limit=2").json()
        self.assertEqual((len(r["briefe"]), r["mehr"]), (2, True))
        r = self.get("/api/app/briefe?limit=2&offset=2").json()
        self.assertEqual((len(r["briefe"]), r["mehr"]), (1, False))
        self.assertEqual(self.get("/api/app/briefe?limit=101").status_code, 422)
        start = self.get("/api/app/start").json()
        self.assertEqual(start["offen"], 3)
        self.assertEqual(set(start["fristen"]), {"heute", "offen", "vorschlaege"})

    def test_erledigt_hin_und_zurueck(self):
        l = self.brief(self.a, title="Abhaken")
        r = self.client.post(f"/api/app/briefe/{l.id}/erledigt", headers=self.kopf())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNotNone(r.json()["erledigt_am"])
        r = self.client.delete(f"/api/app/briefe/{l.id}/erledigt", headers=self.kopf())
        self.assertIsNone(r.json()["erledigt_am"])


class Aendern(AppBasis):
    def test_erlaubte_felder_und_null_entfernt(self):
        l = self.brief(self.a, title="Frist")
        pfad = f"/api/app/briefe/{l.id}"
        r = self.client.patch(pfad, headers=self.kopf(), json={
            "is_archived": True, "frist_bis": "2027-01-31",
            "snoozed_until": "2027-01-01T08:00:00Z"})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual((d["is_archived"], d["frist_bis"]), (True, "2027-01-31"))
        self.assertTrue(d["snoozed_until"].startswith("2027-01-01T08:00"))
        r = self.client.patch(pfad, headers=self.kopf(), json={"frist_bis": None})
        d = r.json()
        self.assertIsNone(d["frist_bis"])
        self.assertTrue(d["is_archived"])
        self.assertIsNotNone(d["snoozed_until"])
        r = self.client.patch(pfad, headers=self.kopf(), json={"snoozed_until": None})
        self.assertIsNone(r.json()["snoozed_until"])

    def test_andere_felder_sind_422(self):
        l = self.brief(self.a, title="Bleibt", notes="unveraendert")
        pfad = f"/api/app/briefe/{l.id}"
        for body in ({"title": "neu"}, {"notes": "x"}, {"tag_ids": [1]},
                     {"is_archived": True, "category": "Bank"}, {"deleted_at": None},
                     {"is_archived": None}, {"frist_bis": "kein-datum"}):
            r = self.client.patch(pfad, headers=self.kopf(), json=body)
            self.assertEqual(r.status_code, 422, body)
        d = self.get(pfad).json()
        self.assertEqual((d["title"], d["notes"], d["is_archived"]), ("Bleibt", "unveraendert", False))

    def test_loeschen_gibt_es_nicht(self):
        l = self.brief(self.a, title="Bleibt")
        r = self.client.delete(f"/api/app/briefe/{l.id}", headers=self.kopf())
        self.assertEqual(r.status_code, 405)


class Hochladen(AppBasis):
    def post(self, dateien, titel="Erfundener Brief", absender=None, **kw):
        daten = {"titel": titel}
        if absender is not None:
            daten["absender"] = absender
        return self.client.post("/api/app/briefe", headers=self.kopf(**kw),
                                data=daten, files=[("dateien", d) for d in dateien])

    def test_bilder_und_pdf_werden_ein_brief(self):
        r = self.post([("s1.jpg", JPEG, "image/jpeg"), ("s2.png", PNG, "image/png"),
                       ("s3.pdf", PDF, "application/pdf"),
                       ("s4.png", PNG, "application/octet-stream")],
                      absender="Amt Beispiel")
        self.assertEqual(r.status_code, 201, r.text)
        d = r.json()
        self.assertEqual((d["title"], d["sender"]), ("Erfundener Brief", "Amt Beispiel"))
        self.assertEqual([f["page_number"] for f in d["files"]], [1, 2, 3, 4])
        self.assertEqual([f["content_type"] for f in d["files"]],
                         ["image/jpeg", "image/png", "application/pdf", "image/png"])
        self.assertEqual(d["analysis_status"], "processing")
        # Die Datei kommt ueber die App-Route byte-gleich zurueck.
        r = self.get(f"/api/app/briefe/{d['id']}/dateien/{d['files'][2]['id']}")
        self.assertEqual(r.content, PDF)

    def test_typ_wird_am_inhalt_geprueft(self):
        from app.models import Letter
        for datei in (("x.png", b"GIF89a" + b"\x00" * 20, "image/png"),
                      ("x.pdf", b"<html>erfunden</html>", "application/pdf"),
                      ("x.png", JPEG, "image/png"),
                      ("x.webp", b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
                      ("x.png", PNG, "text/html")):
            r = self.post([("gut.png", PNG, "image/png"), datei])
            self.assertEqual(r.status_code, 415, datei[0])
        s = self.Sitzung()
        try:
            self.assertEqual(s.query(Letter).count(), 0)
        finally:
            s.close()

    def test_grenzen(self):
        self.assertEqual(self.post([]).status_code, 422)
        self.assertEqual(self.post([("x.png", PNG, "image/png")] * 21).status_code, 422)
        self.assertEqual(self.post([("x.png", PNG, "image/png")] * 20).status_code, 201)
        gross = PDF + b"\x00" * (15 * 1024 * 1024)
        self.assertEqual(self.post([("x.pdf", gross, "application/pdf")]).status_code, 413)
        self.assertEqual(self.post([("x.png", b"", "image/png")]).status_code, 422)
        self.assertEqual(self.post([("x.png", PNG, "image/png")], titel="").status_code, 422)
        self.assertEqual(self.post([("x.png", PNG, "image/png")], titel="   ").status_code, 422)

    def test_ohne_token_nichts_angelegt(self):
        r = self.client.post("/api/app/briefe", data={"titel": "x"},
                             files=[("dateien", ("x.png", PNG, "image/png"))])
        self.assertEqual(r.status_code, 401)


class KeinSpeichern(AppBasis):
    def test_no_store_auf_allen_antworten(self):
        l = self.brief(self.a, title="x")
        for r in (self.get("/api/app/start"), self.get("/api/app/briefe"),
                  self.get(f"/api/app/briefe/{l.id}"),
                  self.get("/api/app/briefe/999999"),
                  self.client.get("/api/app/start"),
                  self.get("/api/app/briefe?limit=0"),
                  self.client.patch(f"/api/app/briefe/{l.id}", headers=self.kopf(),
                                    json={"title": "x"})):
            self.assertEqual(r.headers.get("cache-control"), "no-store", r.request.url)

    def test_web_routen_unberuehrt(self):
        r = self.client.get("/api/letters")
        self.assertEqual(r.status_code, 401)
        self.assertNotEqual(r.headers.get("cache-control"), "no-store")
