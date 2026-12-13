"""Pruefung des Saganta-Backend-JWT (HS256) fuer die native App "Saganta Post".

Der saganta-auth-service stellt ueber ``GET /api/mobile/token?aud=postfach-api``
ein kurzlebiges HS256-JWT aus (``iss='saganta'``, ``aud='postfach-api'``,
``sub``, ``exp``). Die App schickt es als ``Authorization: Bearer <jwt>``.
Bauart wortgleich mit ``finanzen/app/backend_auth.py``, damit es im Haus ein
Verfahren gibt und nicht zwei.

Fail-closed: ein *vorhandener* Bearer, der nicht gilt, fuehrt zu 401. Es
gibt keinen Rueckfall auf das Sitzungs-Cookie oder auf ``X-Saganta-Sub``; ein
Rueckfall waere der Zugang fuer jeden, der einen kaputten Bearer schickt.

Bewusst nur Standardbibliothek (hmac/hashlib/base64/json).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from fastapi import HTTPException

from app.config import settings

AUSSTELLER = "saganta"
EMPFAENGER = "postfach-api"
UHR_SPIEL_S = 30


def _b64url(teil: str) -> bytes:
    return base64.urlsafe_b64decode(teil + "=" * (-len(teil) % 4))


def _abgewiesen(grund: str) -> HTTPException:
    return HTTPException(401, grund, headers={"WWW-Authenticate": "Bearer"})


def sub_aus_bearer(kopf: str) -> str:
    """Prueft den Bearer und liefert den ``sub``. Wirft 401 bei jedem Fehler."""
    geheimnis = settings.POSTFACH_SAGANTA_BACKEND_SECRET
    if not geheimnis:
        raise _abgewiesen("App-Anmeldung ist nicht eingerichtet")

    token = kopf[len("Bearer "):].strip()
    teile = token.split(".")
    if len(teile) != 3:
        raise _abgewiesen("Token unlesbar")
    kopf_b64, inhalt_b64, signatur_b64 = teile

    try:
        erwartet = hmac.new(
            geheimnis.encode(), f"{kopf_b64}.{inhalt_b64}".encode("ascii"), hashlib.sha256
        ).digest()
        erhalten = _b64url(signatur_b64)
        kopf_daten = json.loads(_b64url(kopf_b64))
    except Exception as exc:  # noqa: BLE001
        raise _abgewiesen("Token unlesbar") from exc
    # Nur HS256. Ein Token mit `alg: none` traegt keine Signatur; geprueft
    # wird hier zwar immer per HMAC, aber ein fremdes alg ist ein Befund.
    if not isinstance(kopf_daten, dict) or kopf_daten.get("alg") != "HS256":
        raise _abgewiesen("falsches Verfahren")
    if not hmac.compare_digest(erwartet, erhalten):
        raise _abgewiesen("Signatur stimmt nicht")

    try:
        inhalt = json.loads(_b64url(inhalt_b64))
    except Exception as exc:  # noqa: BLE001
        raise _abgewiesen("Token unlesbar") from exc
    if not isinstance(inhalt, dict):
        raise _abgewiesen("Token unlesbar")

    if inhalt.get("iss") != AUSSTELLER:
        raise _abgewiesen("falscher Aussteller")
    aud = inhalt.get("aud")
    if aud != EMPFAENGER and not (isinstance(aud, list) and EMPFAENGER in aud):
        raise _abgewiesen("Token gilt nicht für den Briefkasten")
    try:
        ablauf = float(inhalt["exp"])
    except (KeyError, TypeError, ValueError) as exc:
        raise _abgewiesen("Token ohne Ablauf") from exc
    if time.time() > ablauf + UHR_SPIEL_S:
        raise _abgewiesen("Token abgelaufen")
    sub = inhalt.get("sub")
    if not sub or not isinstance(sub, str):
        raise _abgewiesen("Token ohne Konto")
    return sub
