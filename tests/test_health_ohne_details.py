"""/health gibt bei kaputter Datenbank keinen Ausnahmetext heraus (Aufgabe b1e1b315).

Der Endpunkt ist ohne Anmeldung erreichbar; str(e) nannte Wirt, Datenbank und
Nutzer der Verbindung."""
import json
import unittest
from unittest import mock


class TestHealthOhneDetails(unittest.TestCase):
    def test_kaputte_db_nur_allgemeine_meldung(self):
        from app import main

        geheim = "connection to server at db-intern.example.invalid user=geheimnutzer failed"

        def kaputt():
            raise RuntimeError(geheim)

        with mock.patch.object(main, "SessionLocal", kaputt), \
                mock.patch.object(main.logging.getLogger(main.__name__), "exception"):
            antwort = main.health()
        self.assertEqual(antwort.status_code, 503)
        text = antwort.body.decode()
        self.assertNotIn("geheimnutzer", text)
        self.assertEqual(json.loads(text)["status"], "error")


if __name__ == "__main__":
    unittest.main()
