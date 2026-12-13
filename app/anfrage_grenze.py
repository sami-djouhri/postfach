"""Obergrenze fuer die Groesse eines ganzen Anfragekoerpers.

Die Grenzen je Datei in den Routen greifen erst, nachdem Starlette den ganzen
Multipart-Koerper nach /tmp gespoolt hat. /tmp ist ein tmpfs und zaehlt gegen
das Speicherlimit des Containers (512m): zwanzig Seiten zu je 15 MB oder ein
Bulk-Upload mit fuenfzig Dateien fuellen es, bevor irgendeine Pruefung laeuft.
nginx begrenzt vorne (Web 20m, App-Vhost 120m), aber wer den Dienst ueber das
Docker-Netz direkt erreicht, kommt an nginx vorbei.

Deshalb eine ASGI-Schicht ganz aussen: ein zu grosses ``Content-Length`` wird
mit 413 abgewiesen, ohne ein Byte zu lesen; ohne Laengenangabe (chunked) wird
mitgezaehlt und beim Ueberschreiten abgebrochen.
"""
import json

FEHLERTEXT = "Anfrage zu gross"


class _ZuGross(Exception):
    pass


class AnfrageGrenze:
    def __init__(self, app, hoechstens: int):
        self.app = app
        self.hoechstens = hoechstens

    async def _abweisen(self, send):
        koerper = json.dumps({"detail": FEHLERTEXT}).encode()
        await send({
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(koerper)).encode()),
                (b"connection", b"close"),
            ],
        })
        await send({"type": "http.response.body", "body": koerper})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        laenge = None
        for name, wert in scope.get("headers", []):
            if name.lower() == b"content-length":
                try:
                    laenge = int(wert)
                except ValueError:
                    laenge = -1
                break
        if laenge is not None and (laenge < 0 or laenge > self.hoechstens):
            await self._abweisen(send)
            return

        gelesen = 0
        gesendet = False

        async def empfangen():
            nonlocal gelesen
            nachricht = await receive()
            if nachricht["type"] == "http.request":
                gelesen += len(nachricht.get("body", b""))
                if gelesen > self.hoechstens:
                    raise _ZuGross()
            return nachricht

        async def senden(nachricht):
            nonlocal gesendet
            if nachricht["type"] == "http.response.start":
                gesendet = True
            await send(nachricht)

        try:
            await self.app(scope, empfangen, senden)
        except _ZuGross:
            if not gesendet:
                await self._abweisen(send)
