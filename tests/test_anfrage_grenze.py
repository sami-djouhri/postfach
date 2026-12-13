"""Die Schranke fuer den ganzen Anfragekoerper greift vor jedem Parsen.

Ohne sie spoolt Starlette den ganzen Multipart-Koerper nach /tmp (tmpfs, zaehlt
gegen das Speicherlimit), bevor eine Pruefung je Datei laeuft."""
import asyncio
import json
import unittest

from app.anfrage_grenze import AnfrageGrenze


def _lauf(grenze, kopf, teile):
    """Schickt ``teile`` als Koerper durch die Schranke; liefert Status, Gelesenes."""
    gelesen = []
    gesendet = []

    async def innen(scope, receive, send):
        while True:
            n = await receive()
            gelesen.append(n.get("body", b""))
            if not n.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    reste = list(teile)

    async def receive():
        teil = reste.pop(0)
        return {"type": "http.request", "body": teil, "more_body": bool(reste)}

    async def send(n):
        gesendet.append(n)

    scope = {"type": "http", "path": "/api/app/briefe", "headers": kopf}
    asyncio.run(AnfrageGrenze(innen, grenze)(scope, receive, send))
    start = next(n for n in gesendet if n["type"] == "http.response.start")
    koerper = b"".join(n.get("body", b"") for n in gesendet if n["type"] == "http.response.body")
    return start["status"], b"".join(gelesen), koerper


class TestAnfrageGrenze(unittest.TestCase):
    def test_zu_grosse_laengenangabe_liest_nichts(self):
        status, gelesen, koerper = _lauf(10, [(b"content-length", b"11")], [b"x" * 11])
        self.assertEqual(status, 413)
        self.assertEqual(gelesen, b"")
        self.assertEqual(json.loads(koerper)["detail"], "Anfrage zu gross")

    def test_kaputte_laengenangabe_abgewiesen(self):
        status, gelesen, _ = _lauf(10, [(b"content-length", b"abc")], [b"x"])
        self.assertEqual(status, 413)
        self.assertEqual(gelesen, b"")

    def test_ohne_laengenangabe_wird_mitgezaehlt(self):
        status, gelesen, _ = _lauf(10, [], [b"x" * 6, b"x" * 6, b"x" * 6])
        self.assertEqual(status, 413)
        # Der Teil, der die Grenze reisst, kommt nicht mehr bei der App an.
        self.assertEqual(gelesen, b"x" * 6)

    def test_genau_an_der_grenze_geht_durch(self):
        status, gelesen, koerper = _lauf(10, [(b"content-length", b"10")], [b"x" * 4, b"x" * 6])
        self.assertEqual(status, 200)
        self.assertEqual(gelesen, b"x" * 10)
        self.assertEqual(koerper, b"ok")

    def test_nicht_http_unberuehrt(self):
        aufgerufen = []

        async def innen(scope, receive, send):
            aufgerufen.append(scope["type"])

        asyncio.run(AnfrageGrenze(innen, 1)({"type": "lifespan"}, None, None))
        self.assertEqual(aufgerufen, ["lifespan"])

    def test_haengt_ganz_aussen_in_der_app(self):
        from app import main

        self.assertIs(main.app.user_middleware[0].cls, AnfrageGrenze)


if __name__ == "__main__":
    unittest.main()
