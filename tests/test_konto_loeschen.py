"""Der Loeschweg eines Mandanten von Anfang bis Ende, gegen das echte Schema.

``test_konto_loeschplan`` prueft nur die Abdeckung aus den Modellen. Hier wird
wirklich geloescht: zwei Mandanten mit Briefen, Dateien, Tags, Absendern,
Vertraegen, Sitzungen und Volltextindex, danach muss vom einen nichts mehr
uebrig sein und vom anderen alles.

Lauf: ``bash run-tests.sh``
"""
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from _wegwerf_db import engine_fuer, migriere, neue_datei

SUB_WEG = "SUB-wird-geloescht"
SUB_BLEIBT = "SUB-bleibt"


class Loeschweg(unittest.TestCase):
    def setUp(self):
        from app.config import settings
        from app.models import (Account, Correspondent, Letter, LetterFile, Session as Sitzung,
                                Tag, User)

        pfad = neue_datei()
        migriere(pfad)
        self.engine = engine_fuer(pfad)
        self.addCleanup(self.engine.dispose)
        self.Fabrik = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)
        self.ablage = tempfile.mkdtemp(prefix="postfach-ablage-")
        p = mock.patch.object(settings, "FILES_DIR", self.ablage)
        p.start()
        self.addCleanup(p.stop)

        db = self.Fabrik()
        self.ids = {}
        for sub, wort in ((SUB_WEG, "Zitronenfalter"), (SUB_BLEIBT, "Kohlweissling")):
            u = User(username=f"saganta:{sub}", password_hash="!saganta", display_name="x", sub=sub)
            db.add(u); db.flush()
            c = Correspondent(user_id=u.id, name=f"Absender {wort}", normalized=f"absender {wort}".lower())
            t = Tag(user_id=u.id, name="wichtig")
            db.add_all([c, t]); db.flush()
            l = Letter(user_id=u.id, title=f"Brief {wort}", ocr_text=f"Inhalt {wort}",
                       correspondent_id=c.id, ocr_status="done")
            l.tags = [t]
            db.add(l); db.flush()
            db.add(LetterFile(letter_id=l.id, filename=f"{l.id}_x.pdf", original_filename="a.pdf",
                              content_type="application/pdf", file_size=3))
            db.add(Account(user_id=u.id, name=f"Vertrag {wort}", correspondent_id=c.id))
            db.add(Sitzung(session_id=f"sitzung-{sub}", user_id=u.id,
                           expires_at=datetime.utcnow() + timedelta(hours=1)))
            ordner = Path(self.ablage, str(u.id))
            ordner.mkdir()
            (ordner / f"{l.id}_x.pdf").write_bytes(b"pdf")
            self.ids[sub] = (u.id, l.id)
        db.commit()
        db.close()

    def zaehlen(self, sql, **p):
        with self.engine.connect() as c:
            return c.execute(text(sql), p).scalar()

    def lauf(self, trockenlauf):
        from app import konto, konto_mechanik as mechanik
        from app import models  # noqa: F401
        from app.db import Base
        db = self.Fabrik()
        try:
            return mechanik.ausfuehren(db, konto.PLAN, Base.metadata, SUB_WEG,
                                       trockenlauf=trockenlauf, dateien=konto.dateien)
        finally:
            db.close()

    def test_trockenlauf_aendert_nichts(self):
        b = self.lauf(True)
        self.assertEqual(b.zeilen["user"], 1)
        self.assertEqual(self.zaehlen("SELECT count(*) FROM user"), 2)
        self.assertTrue(Path(self.ablage, str(self.ids[SUB_WEG][0])).is_dir())

    def test_loeschen_trifft_nur_den_einen_mandanten(self):
        weg_user, weg_brief = self.ids[SUB_WEG]
        bleibt_user, bleibt_brief = self.ids[SUB_BLEIBT]
        b = self.lauf(False)
        self.assertTrue(b.sauber, b.als_dict())

        for tabelle, spalte in (("letter", "user_id"), ("tag", "user_id"), ("correspondent", "user_id"),
                                ("account", "user_id"), ("session", "user_id")):
            self.assertEqual(self.zaehlen(f"SELECT count(*) FROM {tabelle} WHERE {spalte}=:u", u=weg_user),
                             0, tabelle)
            self.assertEqual(self.zaehlen(f"SELECT count(*) FROM {tabelle} WHERE {spalte}=:u", u=bleibt_user),
                             1, tabelle)
        self.assertEqual(self.zaehlen("SELECT count(*) FROM letter_file WHERE letter_id=:l", l=weg_brief), 0)
        self.assertEqual(self.zaehlen("SELECT count(*) FROM letter_tag WHERE letter_id=:l", l=weg_brief), 0)
        self.assertEqual(self.zaehlen("SELECT count(*) FROM letter_file WHERE letter_id=:l", l=bleibt_brief), 1)

        # Der Volltextindex traegt Klartext und faellt nur ueber den Trigger.
        self.assertEqual(self.zaehlen(
            "SELECT count(*) FROM letter_fts WHERE letter_fts MATCH 'Zitronenfalter'"), 0)
        self.assertEqual(self.zaehlen(
            "SELECT count(*) FROM letter_fts WHERE letter_fts MATCH 'Kohlweissling'"), 1)

        # Die Ablage heisst nach der numerischen ID, nicht nach dem Sub.
        self.assertFalse(Path(self.ablage, str(weg_user)).exists())
        self.assertTrue(Path(self.ablage, str(bleibt_user), f"{bleibt_brief}_x.pdf").is_file())

    def test_unbekannter_sub_loescht_nichts(self):
        from app import konto, konto_mechanik as mechanik
        from app.db import Base
        db = self.Fabrik()
        try:
            b = mechanik.ausfuehren(db, konto.PLAN, Base.metadata, "SUB-gibt-es-nicht",
                                    dateien=konto.dateien)
        finally:
            db.close()
        self.assertEqual(b.summe, 0)
        self.assertEqual(self.zaehlen("SELECT count(*) FROM user"), 2)
        self.assertEqual(len(os.listdir(self.ablage)), 2)


class DateienEntfernen(unittest.TestCase):
    def test_fehlend_ist_kein_fehler_trockenlauf_loescht_nicht(self):
        from app.konto_mechanik import dateien_entfernen
        wurzel = Path(tempfile.mkdtemp(prefix="postfach-ablage-"))
        da = wurzel / "1"
        da.mkdir()
        (da / "x").write_bytes(b"1")
        zeilen, fehler = dateien_entfernen([da, wurzel / "fehlt"], True)
        self.assertEqual(fehler, [])
        self.assertTrue(da.exists())
        self.assertEqual(len(zeilen), 2)
        zeilen, fehler = dateien_entfernen([da], False)
        self.assertFalse(da.exists())
        self.assertEqual(fehler, [])


if __name__ == "__main__":
    unittest.main()
