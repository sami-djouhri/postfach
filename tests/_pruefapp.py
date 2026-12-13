"""Gemeinsame Hilfe: ausgelieferte App gegen eine Wegwerf-Datenbank, zwei Mandanten.

Schema aus den Migrationen (``_wegwerf_db``), Dateiablage in einem eigenen
Temp-Ordner, Hintergrundaufgaben und Bildentzerrung abgeschaltet: die laufen
sonst gegen ``SessionLocal``, also gegen die Datenbank aus ``DATABASE_URL`` und
nicht gegen die Wegwerf-Datei.

Alle Namen und Inhalte sind erfunden.
"""
import tempfile
import unittest
from unittest import mock

from sqlalchemy.orm import sessionmaker

from _wegwerf_db import engine_fuer, migriere, neue_datei


class Basis(unittest.TestCase):
    """Zwei Konten (A und B), App-Client angemeldet als ``self.als``."""

    def setUp(self):
        from fastapi.testclient import TestClient
        from app import main as main_modul
        from app.api import routes_letters
        from app.auth import get_current_user
        from app.config import settings
        from app.db import get_db
        from app.models import User

        self.pfad = neue_datei()
        migriere(self.pfad)
        self.engine = engine_fuer(self.pfad)
        self.addCleanup(self.engine.dispose)
        self.Sitzung = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)
        self.db = self.Sitzung()
        self.addCleanup(self.db.close)

        a = User(username="konto-a", password_hash="!saganta", display_name="A", sub="SUB-A-test")
        b = User(username="konto-b", password_hash="!saganta", display_name="B", sub="SUB-B-test")
        self.db.add_all([a, b])
        self.db.commit()
        self.a, self.b = a.id, b.id

        self.ablage = tempfile.mkdtemp(prefix="postfach-ablage-")
        for ziel in (
            mock.patch.object(settings, "FILES_DIR", self.ablage),
            mock.patch.object(routes_letters, "_post_upload_background", lambda *a, **k: None),
            mock.patch.object(routes_letters, "_quick_scan_background", lambda *a, **k: None),
            mock.patch.object(routes_letters, "_vision_scan", lambda *a, **k: None),
        ):
            ziel.start()
            self.addCleanup(ziel.stop)

        def _db():
            s = self.Sitzung()
            try:
                yield s
            finally:
                s.close()

        self.als = self.a

        def _nutzer():
            s = self.Sitzung()
            try:
                return s.get(User, self.als)
            finally:
                s.close()

        main_modul.app.dependency_overrides[get_db] = _db
        main_modul.app.dependency_overrides[get_current_user] = _nutzer
        self.addCleanup(main_modul.app.dependency_overrides.clear)
        main_modul._rate_store.clear()
        self.client = TestClient(main_modul.app)
        self.addCleanup(self.client.close)

    def brief(self, user_id, **kw):
        from app.models import Letter
        kw.setdefault("title", "Erfundener Brief")
        l = Letter(user_id=user_id, ocr_status="done", analysis_status="done",
                   is_archived=False, **kw)
        self.db.add(l)
        self.db.commit()
        return l
