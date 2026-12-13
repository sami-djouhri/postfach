"""Schmaler Zugang fuer die native App "Saganta Post" (`de.saganta.post`).

Die App spricht den Briefkasten mit Bearer (aud=postfach-api, siehe
``app/backend_auth.py``) und nur ueber diese Routen. Eigene Routen statt der
Web-Antworten, weil die App einen festen, kleinen Vertrag braucht: die
Web-Oberflaeche aendert ihre Antworten mit jeder Runde, eine ausgelieferte APK
nicht.

Gerechnet wird hier nichts Neues. Liste und Suche kommen aus
``LetterService.list_all``, Fristen aus der Route ``/api/letters/fristen``,
Erledigt aus ``frist_service``, Aendern aus ``LetterService.update`` und das
Anhaengen von Dateien aus ``routes_letters.datei_anhaengen``; ein zweiter
Rechenweg fuer das Handy waere eine zweite Wahrheit.

Hier zaehlt nur der Bearer. Ein Sitzungs-Cookie oder ein ``X-Saganta-Sub``
daneben wird nicht angesehen, auch nicht als Rueckfall: der Vhost der App
steht ohne vorgeschaltete Anmeldung im LAN.

Loeschen gibt es in der App bewusst nicht.
"""
from __future__ import annotations

import os
from datetime import date, datetime

from fastapi import (APIRouter, BackgroundTasks, Depends, File, Form, Header,
                     HTTPException, Query, UploadFile)
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy.orm import Session

from app.api import routes_letters
from app.auth import _postfach_zum_sub
from app.backend_auth import sub_aus_bearer
from app.config import settings
from app.db import get_db
from app.domain import DomainError
from app.models import Letter, User
from app.schemas import FristenOut, LetterListOut, LetterOut
from app.services import frist_service
from app.services.letter_service import LetterService
from app.tenant_auth import Mandant

PRAEFIX = "/api/app"
router = APIRouter(prefix=PRAEFIX, tags=["app"])

DATEIEN_HOECHSTENS = 20
DATEI_GROESSE_HOECHSTENS = 15 * 1024 * 1024
SEITE_HOECHSTENS = 100

# Erkennung an den ersten Bytes. Der mitgeschickte Content-Type ist eine
# Behauptung des Absenders, die Datei selbst nicht.
_MAGIC = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"%PDF-", "application/pdf"),
)
# Ein Absender, der den Typ nicht kennt, darf ihn offenlassen; einen falschen
# behaupten darf er nicht.
_UNBESTIMMT = {"", "application/octet-stream"}


# --- Kopfzeile no-store --------------------------------------------------------

class KeinSpeichernFuerApp:
    """ASGI-Schicht: jede Antwort unter /api/app traegt ``Cache-Control: no-store``.

    Als Middleware statt je Route, damit auch 401, 404 und 422 sie tragen: die
    entstehen ausserhalb der Route und kaemen an einem Response-Parameter
    vorbei.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        pfad = scope.get("path", "") if scope["type"] == "http" else ""
        if not (pfad == PRAEFIX or pfad.startswith(PRAEFIX + "/")):
            await self.app(scope, receive, send)
            return

        async def senden(nachricht):
            if nachricht["type"] == "http.response.start":
                kopf = [(k, v) for k, v in nachricht.get("headers", [])
                        if k.lower() not in (b"cache-control", b"pragma")]
                kopf.append((b"cache-control", b"no-store"))
                kopf.append((b"pragma", b"no-cache"))
                nachricht = {**nachricht, "headers": kopf}
            await send(nachricht)

        await self.app(scope, receive, senden)


# --- Anmeldung ----------------------------------------------------------------

def app_nutzer(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    """Das Postfach zum Bearer. Ohne gueltigen Bearer 401, ohne Rueckfall.

    Ein per Token nachgewiesener sub gilt als nachgewiesen wie ein signierter
    ``X-Saganta-Sub``: er darf sich sein leeres Postfach anlegen lassen.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Bearer-Token erforderlich (aud=postfach-api)",
                            headers={"WWW-Authenticate": "Bearer"})
    sub = sub_aus_bearer(authorization)
    return _postfach_zum_sub(db, Mandant(sub=sub, nachgewiesen=True))


def _nicht_gefunden() -> HTTPException:
    return HTTPException(404, "Brief nicht gefunden")


def _eigener_brief(db: Session, letter_id: int, user: User) -> Letter:
    """Eigener, nicht geloeschter Brief, sonst 404.

    Fremd und nicht vorhanden sehen gleich aus. Briefe im Papierkorb zeigt die
    App nicht: loeschen kann sie nicht, also auch nicht wiederherstellen.
    """
    try:
        letter = LetterService(db).get(letter_id, user.id)
    except DomainError:
        raise _nicht_gefunden() from None
    if letter.deleted_at is not None:
        raise _nicht_gefunden()
    return letter


# --- Lesen --------------------------------------------------------------------

@router.get("/start")
def start(
    db: Session = Depends(get_db),
    user: User = Depends(app_nutzer),
):
    """Alles, was der Startbildschirm zeigt, in einer Antwort."""
    fristen: FristenOut = routes_letters.fristen(db=db, user=user)
    return {
        "konto": {"anzeige": user.display_name},
        "fristen": fristen.model_dump(mode="json"),
        "offen": LetterService(db).count_offen(user.id),
    }


@router.get("/briefe")
def briefe(
    q: str | None = Query(None, max_length=200),
    ansicht: str = Query("offen", pattern="^(offen|erledigt|archiv)$"),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=SEITE_HOECHSTENS),
    db: Session = Depends(get_db),
    user: User = Depends(app_nutzer),
):
    """Briefliste einer Ansicht, neueste zuerst, optional mit Volltextsuche.

    offen: nicht archiviert, nicht erledigt, nicht zurueckgestellt (wie die
    Web-Liste). erledigt: nicht archiviert, erledigt. archiv: archiviert.
    ``q`` sucht wie ``GET /api/letters?q=`` (FTS5, sonst LIKE) innerhalb der
    Ansicht. Ein Eintrag mehr als verlangt wird geholt, um ``mehr`` zu kennen.
    """
    filter_ = {
        "offen": {"is_archived": False, "status": "offen"},
        "erledigt": {"is_archived": False, "status": "erledigt", "include_snoozed": True},
        "archiv": {"is_archived": True, "include_snoozed": True},
    }[ansicht]
    items = LetterService(db).list_all(
        user_id=user.id, q=q, skip=offset, limit=limit + 1, **filter_,
    )
    seite = items[:limit]
    return {
        "briefe": [
            routes_letters._letter_list_out(i["letter"], i["file_count"]).model_dump(mode="json")
            for i in seite
        ],
        "mehr": len(items) > limit,
    }


@router.get("/briefe/{letter_id}", response_model=LetterOut)
def brief(
    letter_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(app_nutzer),
):
    return routes_letters._letter_out(_eigener_brief(db, letter_id, user))


@router.get("/briefe/{letter_id}/dateien/{datei_id}")
def datei(
    letter_id: int,
    datei_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(app_nutzer),
):
    """Die Datei selbst, inline. Fremd und nicht vorhanden sind beide 404."""
    letter = _eigener_brief(db, letter_id, user)
    gefunden = next((f for f in letter.files if f.id == datei_id), None)
    if gefunden is None:
        raise HTTPException(404, "Datei nicht gefunden")
    pfad = os.path.join(settings.FILES_DIR, str(user.id), gefunden.filename)
    if not os.path.isfile(pfad):
        raise HTTPException(404, "Datei nicht gefunden")
    return FileResponse(
        pfad,
        media_type=gefunden.content_type,
        filename=gefunden.original_filename,
        content_disposition_type="inline",
        headers={"X-Content-Type-Options": "nosniff"},
    )


# --- Aendern ------------------------------------------------------------------

@router.post("/briefe/{letter_id}/erledigt", response_model=LetterOut)
def erledigen(
    letter_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(app_nutzer),
):
    letter = _eigener_brief(db, letter_id, user)
    frist_service.erledigen(letter)
    db.commit()
    db.refresh(letter)
    return routes_letters._letter_out(letter)


@router.delete("/briefe/{letter_id}/erledigt", response_model=LetterOut)
def wieder_oeffnen(
    letter_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(app_nutzer),
):
    letter = _eigener_brief(db, letter_id, user)
    frist_service.wieder_oeffnen(letter)
    db.commit()
    db.refresh(letter)
    return routes_letters._letter_out(letter)


class AppBriefAenderung(BaseModel):
    """Was die App an einem Brief aendern darf, und nichts sonst (422).

    Wie im Web: ein explizites ``null`` bei ``frist_bis`` oder
    ``snoozed_until`` entfernt den Wert, ein fehlendes Feld laesst ihn stehen.
    ``is_archived`` kennt kein ``null``.
    """

    model_config = ConfigDict(extra="forbid")

    is_archived: bool | None = None
    frist_bis: date | None = None
    snoozed_until: datetime | None = None

    @model_validator(mode="after")
    def _archiv_nicht_leer(self):
        if "is_archived" in self.model_fields_set and self.is_archived is None:
            raise ValueError("is_archived darf nicht null sein")
        return self


@router.patch("/briefe/{letter_id}", response_model=LetterOut)
def aendern(
    letter_id: int,
    body: AppBriefAenderung,
    db: Session = Depends(get_db),
    user: User = Depends(app_nutzer),
):
    _eigener_brief(db, letter_id, user)
    letter = LetterService(db).update(letter_id, user.id, **body.model_dump(exclude_unset=True))
    return routes_letters._letter_out(letter)


# --- Anlegen ------------------------------------------------------------------

def _art_aus_inhalt(kopf: bytes) -> str | None:
    for magie, art in _MAGIC:
        if kopf.startswith(magie):
            return art
    return None


def _pruefe_datei(upload: UploadFile) -> str:
    """Prueft Groesse und Typ einer Datei, ohne sie ganz zu lesen. Liefert den Typ."""
    name = upload.filename or "upload"
    datei = upload.file
    datei.seek(0, os.SEEK_END)
    groesse = datei.tell()
    datei.seek(0)
    if groesse == 0:
        raise HTTPException(422, f"{name} ist leer")
    if groesse > DATEI_GROESSE_HOECHSTENS:
        raise HTTPException(413, f"{name} ist zu gross (hoechstens 15 MB)")
    art = _art_aus_inhalt(datei.read(16))
    datei.seek(0)
    if art is None:
        raise HTTPException(415, f"{name}: erlaubt sind JPEG, PNG und PDF")
    behauptet = (upload.content_type or "").split(";")[0].strip().lower()
    if behauptet not in _UNBESTIMMT and behauptet != art:
        raise HTTPException(415, f"{name}: Inhalt passt nicht zum angegebenen Typ")
    return art


@router.post("/briefe", response_model=LetterOut, status_code=201)
def anlegen(
    background: BackgroundTasks,
    titel: str = Form(..., min_length=1, max_length=300),
    absender: str | None = Form(None, max_length=300),
    dateien: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(app_nutzer),
):
    """Neuer Brief mit ein bis zwanzig Seiten, OCR und Analyse im Hintergrund.

    Erst werden alle Dateien geprueft, dann wird angelegt: eine abgewiesene
    Datei hinterlaesst keinen halben Brief.
    """
    titel = titel.strip()
    if not titel:
        raise HTTPException(422, "Titel fehlt")
    absender = (absender or "").strip() or None
    if not dateien or len(dateien) > DATEIEN_HOECHSTENS:
        raise HTTPException(422, f"Ein bis {DATEIEN_HOECHSTENS} Dateien")
    arten = [_pruefe_datei(d) for d in dateien]

    svc = LetterService(db)
    letter = svc.create(
        user_id=user.id,
        title=titel,
        sender=absender,
        received_date=date.today().isoformat(),
    )
    # Einzeln lesen und ablegen: so liegt immer nur eine Datei im Speicher.
    # Scheitert eine Datei, gehen Brief und schon abgelegte Dateien wieder weg.
    with routes_letters.neuer_brief_oder_nichts(db, letter.id, user.id) as geschrieben:
        for upload, art in zip(dateien, arten):
            routes_letters.datei_anhaengen(
                db, letter, user.id, upload.file.read(), upload.filename or "upload", art,
                geschrieben=geschrieben,
            )
        db.commit()
    # Den Absender verknuepft die Analyse im Hintergrund (_apply_llm_result).
    background.add_task(routes_letters._post_upload_background, letter.id, user.id)
    return routes_letters._letter_out(svc.get(letter.id, user.id))
