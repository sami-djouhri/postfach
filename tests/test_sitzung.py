"""Sitzungen, Abmelden, Weiterleitung nach dem Auto-Login, Anfragebremse.

Lauf: ``bash run-tests.sh``
"""
import unittest
from datetime import datetime, timedelta
from unittest import mock

from sqlalchemy.orm import sessionmaker

from _wegwerf_db import engine_fuer, migriere, neue_datei


class SichereWeiterleitung(unittest.TestCase):
    def test_nur_lokale_pfade(self):
        from app.api.routes_auth import _safe_redirect
        for gut in ("/", "/briefkasten/", "/letters/3?x=1"):
            self.assertEqual(_safe_redirect(gut), gut)
        for boese in ("https://boese.example.invalid/", "//boese.example.invalid",
                      "/\\boese.example.invalid", "\\\\boese.example.invalid",
                      "javascript:alert(1)", "", "boese"):
            self.assertEqual(_safe_redirect(boese), "/", boese)


class MitApp(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app import main as main_modul
        from app.db import get_db

        pfad = neue_datei()
        migriere(pfad)
        self.engine = engine_fuer(pfad)
        self.addCleanup(self.engine.dispose)
        self.Fabrik = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)

        def _db():
            s = self.Fabrik()
            try:
                yield s
            finally:
                s.close()

        main_modul.app.dependency_overrides[get_db] = _db
        self.addCleanup(main_modul.app.dependency_overrides.clear)
        main_modul._rate_store.clear()
        self.main = main_modul
        self.client = TestClient(main_modul.app)
        self.addCleanup(self.client.close)

    def registrieren(self, name="pruef-nutzer", passwort="geheim-123"):
        """Konto direkt in der Wegwerf-DB anlegen und anmelden (die Route
        /register ist abgeschaltet)."""
        from app.auth import hash_password
        from app.models import User
        s = self.Fabrik()
        s.add(User(username=name, password_hash=hash_password(passwort),
                   display_name="Erika Beispiel"))
        s.commit()
        s.close()
        return self.client.post("/api/auth/login", json={"username": name, "password": passwort})


class Sitzung(MitApp):
    def test_abgelaufene_sitzung_wird_abgewiesen_und_entfernt(self):
        from app.models import Session as SitzungModell
        self.assertEqual(self.registrieren().status_code, 200)
        sid = self.client.cookies.get("session_id")
        s = self.Fabrik()
        zeile = s.query(SitzungModell).filter_by(session_id=sid).one()
        zeile.expires_at = datetime.utcnow() - timedelta(seconds=5)
        s.commit()
        s.close()
        r = self.client.get("/api/auth/me")
        self.assertEqual(r.status_code, 401)
        s = self.Fabrik()
        try:
            self.assertEqual(s.query(SitzungModell).filter_by(session_id=sid).count(), 0)
        finally:
            s.close()

    def test_abmelden_macht_das_cookie_wertlos(self):
        self.registrieren()
        sid = self.client.cookies.get("session_id")
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 204)
        self.client.cookies.set("session_id", sid)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_erfundene_sitzung_und_ohne_cookie(self):
        self.assertEqual(self.client.get("/api/letters").status_code, 401)
        self.client.cookies.set("session_id", "0" * 32)
        self.assertEqual(self.client.get("/api/letters").status_code, 401)

    def test_registrieren_ist_abgeschaltet(self):
        from app.models import User
        r = self.client.post("/api/auth/register", json={
            "username": "fremd-nutzer", "password": "geheim-123", "display_name": "Max Muster"})
        self.assertEqual(r.status_code, 403)
        self.assertIsNone(self.client.cookies.get("session_id"))
        s = self.Fabrik()
        try:
            self.assertEqual(s.query(User).count(), 0)
        finally:
            s.close()
        self.assertEqual(self.registrieren().status_code, 200)
        # Anmelden mit falschem Passwort: dieselbe Meldung wie fuer einen unbekannten Namen.
        falsch = self.client.post("/api/auth/login", json={"username": "pruef-nutzer", "password": "x"})
        unbekannt = self.client.post("/api/auth/login", json={"username": "gibt-es-nicht", "password": "x"})
        self.assertEqual((falsch.status_code, unbekannt.status_code), (422, 422))
        self.assertEqual(falsch.json(), unbekannt.json())
        r = self.client.post("/api/auth/login", json={"username": "pruef-nutzer", "password": "geheim-123"})
        self.assertEqual(r.status_code, 200)

    def test_anmelden_raeumt_abgelaufene_sitzungen_weg(self):
        from app.models import Session as SitzungModell
        self.registrieren()
        s = self.Fabrik()
        uid = s.query(SitzungModell).one().user_id
        s.add(SitzungModell(session_id="alt" * 8, user_id=uid,
                            expires_at=datetime.utcnow() - timedelta(days=1)))
        s.commit()
        s.close()
        self.client.post("/api/auth/login", json={"username": "pruef-nutzer", "password": "geheim-123"})
        s = self.Fabrik()
        try:
            self.assertEqual(s.query(SitzungModell).filter_by(session_id="alt" * 8).count(), 0)
            self.assertEqual(s.query(SitzungModell).count(), 2)
        finally:
            s.close()


class TokenLogin(MitApp):
    def test_token_und_weiterleitung(self):
        from app.config import settings
        self.registrieren(name="dienst-nutzer")
        self.client.cookies.clear()
        with mock.patch.object(settings, "SAGANTA_SESSION_TOKEN", ""):
            self.assertEqual(self.client.get("/api/auth/token-login", params={"token": ""},
                                             follow_redirects=False).status_code, 403)
        with mock.patch.object(settings, "SAGANTA_SESSION_TOKEN", "pruef-token"), \
                mock.patch.object(settings, "SAGANTA_SESSION_USER", "dienst-nutzer"):
            r = self.client.get("/api/auth/token-login", params={"token": "falsch"},
                                follow_redirects=False)
            self.assertEqual(r.status_code, 401)
            r = self.client.get("/api/auth/token-login",
                                params={"token": "pruef-token", "redirect": "//boese.example.invalid"},
                                follow_redirects=False)
            self.assertEqual(r.status_code, 302)
            self.assertEqual(r.headers["location"], "/")


class Anfragebremse(MitApp):
    def test_ab_der_61_anfrage_429_und_neues_fenster(self):
        for _ in range(60):
            self.assertNotEqual(self.client.get("/api/auth/me").status_code, 429)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 429)
        # Fenster abgelaufen: der Zaehler beginnt neu.
        ip = next(iter(self.main._rate_store))
        zahl, beginn = self.main._rate_store[ip]
        self.main._rate_store[ip] = (zahl, beginn - self.main.RATE_WINDOW - 1)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)


if __name__ == "__main__":
    unittest.main()
