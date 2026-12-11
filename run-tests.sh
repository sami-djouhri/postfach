#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

IMAGE="${IMAGE:-postfach-briefkasten}"

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "Image '$IMAGE' fehlt. Erst bauen:"
  echo "  python3 interne Notiz bau"
  exit 1
fi

# --user 0:0 nur fuer den Lauf: die Testdateien tragen im Quellbaum 660, der
# Dienst-Nutzer koennte sie sonst nicht lesen. Der Container ist ein
# Wegwerfstueck, die Rechte im Baum bleiben unangetastet.
# DATABASE_URL zeigt ins Nirgendwo: diese Tests fassen keine Datenbank an, und
# ein Tippfehler soll nicht aus Versehen die echte oeffnen.
exec docker run --rm --user 0:0 \
  --network none \
  -v "$PWD/tests:/pruefung:ro" \
  -e DATABASE_URL=sqlite:////tmp/nicht-benutzt.db \
  -w /app \
  "$IMAGE" \
  python -m unittest discover -s /pruefung -t /pruefung -v
