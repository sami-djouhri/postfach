#!/usr/bin/env bash
set -euo pipefail

PROJEKT_DIR=/home/user/docker/postfach
ZIEL_ENV=$PROJEKT_DIR/.env
QUELLE_ENV=/home/user/docker/saganta/apps/auth-service/.env

for datei in "$ZIEL_ENV" "$QUELLE_ENV"; do
  if [[ ! -f "$datei" ]]; then
    echo "FEHLER: $datei fehlt, nichts geaendert." >&2
    exit 1
  fi
done

echo "1/3 Geheimnis uebernehmen (Wert wird nicht angezeigt)"
python3 - "$QUELLE_ENV" "$ZIEL_ENV" <<'PY'
import os
import re
import sys

quelle, ziel = sys.argv[1], sys.argv[2]
QUELL_NAME = "SAGANTA_BACKEND_SECRET"
ZIEL_NAME = "POSTFACH_SAGANTA_BACKEND_SECRET"


def muster(name):
    return re.compile(rf"^\s*(export\s+)?{re.escape(name)}\s*=(.*)$")


wert = None
with open(quelle, encoding="utf-8") as f:
    for zeile in f:
        treffer = muster(QUELL_NAME).match(zeile.rstrip("\n"))
        if treffer:
            wert = treffer.group(2).strip()
            if len(wert) >= 2 and wert[0] == wert[-1] and wert[0] in "\"'":
                wert = wert[1:-1]
            break
if not wert or wert == "change-me":
    sys.exit(f"FEHLER: {QUELL_NAME} fehlt oder ist leer in {quelle}, nichts geaendert.")

with open(ziel, encoding="utf-8") as f:
    zeilen = f.read().splitlines()
neu = [z for z in zeilen if not muster(ZIEL_NAME).match(z)]
ersetzt = len(neu) != len(zeilen)
neu.append(f"{ZIEL_NAME}={wert}")
rechte = os.stat(ziel).st_mode & 0o777
zwischen = ziel + ".neu"
fd = os.open(zwischen, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, rechte)
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.write("\n".join(neu) + "\n")
os.replace(zwischen, ziel)
print(f"   {ziel}: {ZIEL_NAME} {'ersetzt' if ersetzt else 'angehaengt'}")
PY

echo "2/3 Briefkasten neu erstellen"
zustand=$(docker inspect --format '{{.State.Status}}' briefkasten 2>/dev/null || echo fehlt)
if [[ "$zustand" != running ]]; then
  echo "   briefkasten laeuft nicht ($zustand). Der Wert wirkt beim naechsten"
  echo "   Start ueber: bash $PROJEKT_DIR/tresor/start.sh"
  exit 0
fi
# tresor/start.sh prueft den Tresor und macht `docker compose up -d`; Compose
# erstellt den Container neu, weil sich seine Umgebung geaendert hat.
bash "$PROJEKT_DIR/tresor/start.sh"

echo "3/3 Gegenprobe (nur Statuscodes)"
docker exec briefkasten python -c '
import os, urllib.error, urllib.request
print("   Geheimnis im Container gesetzt:",
      "ja" if os.environ.get("POSTFACH_SAGANTA_BACKEND_SECRET") else "NEIN")
def status(kopf):
    anfrage = urllib.request.Request("http://localhost:8000/api/app/start", headers=kopf)
    try:
        return urllib.request.urlopen(anfrage, timeout=10).status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:
        return type(e).__name__
proben = (
    ("GET /api/app/start ohne Bearer (soll 401)", {}, 401),
    ("GET /api/app/start mit kaputtem Bearer (soll 401)", {"Authorization": "Bearer a.b.c"}, 401),
)
gut = bool(os.environ.get("POSTFACH_SAGANTA_BACKEND_SECRET"))
for text, kopf, soll in proben:
    ist = status(kopf)
    gut &= ist == soll
    print(f"   {text}: {ist}")
print("   Ergebnis:", "gruen" if gut else "ROT")
raise SystemExit(0 if gut else 1)
'
