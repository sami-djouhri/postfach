"""Kuendigungsstichtage der Vertragskonten, Wiedervorlage mit Zeitzone, interne API.

Lauf: ``bash run-tests.sh``
"""
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from _pruefapp import Basis

HEUTE = date(2027, 6, 1)


class _Heute(date):
    @classmethod
    def today(cls):
        return HEUTE


class Kuendigungsstichtag(Basis):
    """Vertragsende minus Kuendigungsfrist, in Kalendermonaten.

    Vorher: 30 Tage je Monat. Bei "3 Monate zum 31.12." ergab das den 02.10.
    statt den 30.09., also einen Stichtag NACH dem echten. Wer sich darauf
    verlaesst, kuendigt zu spaet.
    """

    def setUp(self):
        super().setUp()
        from app.api import routes_accounts, routes_internal
        for modul in (routes_accounts, routes_internal):
            p = mock.patch.object(modul, "date", _Heute)
            p.start()
            self.addCleanup(p.stop)

    def konto(self, **kw):
        r = self.client.post("/api/accounts", json={"name": kw.pop("name", "Vertrag"), **kw})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def faellige(self, tage=730):
        r = self.client.get("/api/accounts/upcoming-notice/days", params={"days": tage})
        self.assertEqual(r.status_code, 200, r.text)
        return {x["id"]: x for x in r.json()}

    def test_monatsende_und_schaltjahr(self):
        jahresende = self.konto(end_date="2027-12-31", notice_period_months=3)
        schaltjahr = self.konto(end_date="2028-05-31", notice_period_months=3)
        mitte = self.konto(end_date="2027-08-15", notice_period_months=1)
        zwoelf = self.konto(end_date="2028-03-31", notice_period_months=12)
        f = self.faellige()
        self.assertEqual(f[jahresende]["notice_deadline_resolved"], "2027-09-30")
        self.assertEqual(f[schaltjahr]["notice_deadline_resolved"], "2028-02-29")
        self.assertEqual(f[mitte]["notice_deadline_resolved"], "2027-07-15")
        self.assertNotIn(zwoelf, f)

    def test_ausdruecklicher_stichtag_gewinnt_und_sortierung(self):
        spaet = self.konto(name="Spaet", notice_deadline="2027-09-01",
                           end_date="2027-12-31", notice_period_months=1)
        frueh = self.konto(name="Frueh", notice_deadline="2027-06-10")
        f = self.client.get("/api/accounts/upcoming-notice/days", params={"days": 365}).json()
        self.assertEqual([x["id"] for x in f], [frueh, spaet])
        self.assertEqual(f[0]["days_until_notice"], 9)
        self.assertEqual(f[1]["notice_deadline_resolved"], "2027-09-01")

    def test_grenzen_heute_horizont_inaktiv_kaputt(self):
        heute = self.konto(notice_deadline="2027-06-01")
        gestern = self.konto(notice_deadline="2027-05-31")
        am_horizont = self.konto(notice_deadline="2027-06-11")
        dahinter = self.konto(notice_deadline="2027-06-12")
        inaktiv = self.konto(notice_deadline="2027-06-05", is_active=False)
        kaputt = self.konto(notice_deadline="31.06.2027")
        ohne = self.konto(end_date="2027-07-01")
        f = self.faellige(10)
        self.assertEqual(set(f), {heute, am_horizont})
        self.assertEqual(f[heute]["days_until_notice"], 0)
        for weg in (gestern, dahinter, inaktiv, kaputt, ohne):
            self.assertNotIn(weg, f)

    def test_interne_liste_rechnet_genauso(self):
        from app.config import settings
        p = mock.patch.object(settings, "KG_INTERNAL_TOKEN", "pruef-token")
        p.start()
        self.addCleanup(p.stop)
        kid = self.konto(end_date="2027-12-31", notice_period_months=3)
        r = self.client.get("/api/internal/accounts", params={"notice_within_days": 200},
                            headers={"Authorization": "Bearer pruef-token"})
        self.assertEqual(r.status_code, 200, r.text)
        eintrag = {x["id"]: x for x in r.json()}[kid]
        self.assertEqual(eintrag["notice_deadline"], "2027-09-30")
        self.assertEqual(eintrag["days_until_notice"], (date(2027, 9, 30) - HEUTE).days)


class Wiedervorlage(Basis):
    """``snoozed_until`` mit Zeitzonen-Versatz.

    Gespeichert wird ohne Zone und verglichen mit UTC. Vorher wurde ein Wert
    wie ``...T10:00+05:00`` mit seiner Wanduhrzeit abgelegt: der Brief blieb
    fuenf Stunden zu lange verborgen (oder tauchte bei negativem Versatz zu
    frueh auf).
    """

    def test_versatz_wird_nach_utc_umgerechnet(self):
        l = self.brief(self.a, title="Wiedervorlage")
        vorbei = (datetime.now(timezone.utc) - timedelta(hours=1)).astimezone(
            timezone(timedelta(hours=5)))
        r = self.client.put(f"/api/letters/{l.id}", json={"snoozed_until": vorbei.isoformat()})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(l.id, [x["id"] for x in self.client.get("/api/letters").json()])

        kommt = (datetime.now(timezone.utc) + timedelta(hours=1)).astimezone(
            timezone(timedelta(hours=-8)))
        self.client.put(f"/api/letters/{l.id}", json={"snoozed_until": kommt.isoformat()})
        self.assertNotIn(l.id, [x["id"] for x in self.client.get("/api/letters").json()])
        self.assertIn(l.id, [x["id"] for x in self.client.get(
            "/api/letters", params={"include_snoozed": True}).json()])

    def test_z_und_null(self):
        l = self.brief(self.a)
        kommt = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.client.put(f"/api/letters/{l.id}", json={"snoozed_until": kommt})
        self.assertNotIn(l.id, [x["id"] for x in self.client.get("/api/letters").json()])
        # Ein Feld ohne null laesst die Wiedervorlage stehen, null hebt sie auf.
        self.client.put(f"/api/letters/{l.id}", json={"notes": "n"})
        self.assertNotIn(l.id, [x["id"] for x in self.client.get("/api/letters").json()])
        self.client.put(f"/api/letters/{l.id}", json={"snoozed_until": None})
        self.assertIn(l.id, [x["id"] for x in self.client.get("/api/letters").json()])


class InterneApi(Basis):
    def setUp(self):
        super().setUp()
        from app.config import settings
        p = mock.patch.object(settings, "KG_INTERNAL_TOKEN", "pruef-token")
        p.start()
        self.addCleanup(p.stop)
        self.kopf = {"Authorization": "Bearer pruef-token"}

    def test_ohne_oder_mit_falschem_token_zu(self):
        from app.config import settings
        for kopf in ({}, {"Authorization": "Bearer falsch"}, {"Authorization": "pruef-token"},
                     {"Authorization": "Bearer pruef-token "}):
            self.assertEqual(self.client.get("/api/internal/stats", headers=kopf).status_code, 401, kopf)
        self.assertEqual(self.client.get("/api/internal/stats", headers=self.kopf).status_code, 200)
        with mock.patch.object(settings, "KG_INTERNAL_TOKEN", ""):
            # Leerer Token heisst aus, auch "Bearer " allein oeffnet nichts.
            self.assertEqual(self.client.get("/api/internal/stats",
                                             headers={"Authorization": "Bearer "}).status_code, 403)

    def test_patch_wiedervorlage_mit_versatz(self):
        l = self.brief(self.a)
        vorbei = (datetime.now(timezone.utc) - timedelta(hours=1)).astimezone(
            timezone(timedelta(hours=5)))
        r = self.client.patch(f"/api/internal/letters/{l.id}", headers=self.kopf,
                              json={"snoozed_until": vorbei.isoformat()})
        self.assertEqual(r.status_code, 200, r.text)
        ids = [x["id"] for x in self.client.get("/api/internal/letters", headers=self.kopf).json()]
        self.assertIn(l.id, ids)

    def test_patch_weist_unbekanntes_und_kaputtes_ab(self):
        l = self.brief(self.a)
        r = self.client.patch(f"/api/internal/letters/{l.id}", headers=self.kopf,
                              json={"user_id": self.b})
        self.assertEqual(r.status_code, 400)
        r = self.client.patch(f"/api/internal/letters/{l.id}", headers=self.kopf,
                              json={"snoozed_until": "morgen"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.patch("/api/internal/letters/99999", headers=self.kopf,
                                           json={"is_archived": True}).status_code, 404)

    def test_suche_maskiert_platzhalter(self):
        self.brief(self.a, title="Rabatt 100% sicher")
        self.brief(self.a, title="Rabatt 1000 Punkte")
        r = self.client.get("/api/internal/search", headers=self.kopf, params={"q": "100%"})
        self.assertEqual([x["title"] for x in r.json()], ["Rabatt 100% sicher"])

    def test_intern_zeigt_keine_briefe_aus_dem_papierkorb(self):
        """Was im Papierkorb liegt, findet auch der knowledge-gateway nicht mehr:
        Suche, Liste, Statistik und Detail filtern ``deleted_at`` wie die eigene
        Oberflaeche."""
        bleibt = self.brief(self.a, title="Kontoauszug neu")
        weg = self.brief(self.a, title="Kontoauszug alt")
        weg.deleted_at = datetime(2026, 11, 1)
        self.db.commit()
        r = self.client.get("/api/internal/search", headers=self.kopf, params={"q": "Kontoauszug"})
        self.assertEqual([x["title"] for x in r.json()], ["Kontoauszug neu"])
        r = self.client.get("/api/internal/letters", headers=self.kopf)
        self.assertNotIn(weg.id, [x["id"] for x in r.json()])
        self.assertIn(bleibt.id, [x["id"] for x in r.json()])
        stats = self.client.get("/api/internal/stats", headers=self.kopf).json()
        alle = self.client.get("/api/internal/letters", headers=self.kopf,
                               params={"include_snoozed": True, "limit": 200}).json()
        self.assertEqual(stats["total"], len(alle))
        self.assertEqual(self.client.get(f"/api/internal/letters/{weg.id}",
                                         headers=self.kopf).status_code, 404)
        self.assertEqual(self.client.get(f"/api/internal/letters/{bleibt.id}",
                                         headers=self.kopf).status_code, 200)

if __name__ == "__main__":
    unittest.main()
