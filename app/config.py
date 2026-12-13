from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DATABASE_URL: str = "sqlite:///./app.db"
    LLM_BASE_URL: str = "http://localhost:8080"
    LLM_TIMEOUT_SEC: int = 180
    MAX_UPLOAD_SIZE: int = 20 * 1024 * 1024  # 20 MB
    # Ganzer Anfragekoerper, vor jedem Parsen (app/anfrage_grenze.py). Liegt
    # knapp ueber dem App-Vhost (120m), damit nginx vorne zuerst greift.
    MAX_REQUEST_SIZE: int = 125 * 1024 * 1024
    FILES_DIR: str = "/app/data/files"
    SESSION_EXPIRE_HOURS: int = 72
    KG_INTERNAL_TOKEN: str = ""
    STT_URL: str = ""  # Basisadresse des STT-Dienstes, /api/stt wird angehaengt
    # Zusaetzliche Wurzel fuer einen STT-Dienst hinter einer eigenen CA. Sie
    # ergaenzt den Systemspeicher, ersetzt ihn nicht. Leer: nur Systemspeicher.
    STT_CA_FILE: str = ""
    # Wenn gesetzt: Bild-Uploads werden vor dem Ablegen entzerrt und zu PDF
    # gewandelt. Erwartet einen Dienst mit /scan, z.B. eine eigene Instanz auf
    # einem Rechner mit Beschleuniger. Leer lassen heisst: das Original-Foto
    # wird abgelegt.
    VISION_SCAN_URL: str = ""
    VISION_SCAN_TIMEOUT: int = 30
    SAGANTA_SESSION_TOKEN: str = ""
    SAGANTA_SESSION_USER: str = "Polylemmata"
    # Mandant aus der Saganta-Anmeldung (app/tenant_auth.py). Der Sub loest
    # mittelfristig SAGANTA_SESSION_TOKEN ab: der meldet naemlich JEDEN Aufrufer
    # als denselben Nutzer an (SAGANTA_SESSION_USER), was mit einem zweiten
    # Konto bedeutet, dass beide dieselbe Post sehen.
    #
    # Bewusst KEIN DEFAULT_OWNER_SUB hier, anders als in kalender/lager/fitness/
    # mealprep. Die Kennung eines konkreten Menschen gehoert nicht in ein Repo,
    # das veroeffentlicht werden soll. Zugeordnet wird mit
    # scripts/postfach-binden.py, einmal und sichtbar.
    POSTFACH_TENANT_SECRET: str = ""
    TENANT_HEADER_ENFORCE: int = 0
    # Native App "Saganta Post" (Bearer, aud=postfach-api, app/backend_auth.py).
    # Das Geheimnis ist das SAGANTA_BACKEND_SECRET des auth-service. Leer heisst:
    # jeder Bearer bekommt 401. Setzt `werkzeug/app-anmeldung-einrichten.sh`.
    POSTFACH_SAGANTA_BACKEND_SECRET: str = ""
    # Bewusst LEER statt einer Adresse aus dem Netz, in dem dieser Dienst
    # entstanden ist. Eine Vorbelegung, die auf einen bestimmten Rechner zeigt,
    # ist fuer jeden anderen falsch, und zwar auf die stille Art: der Dienst
    # startet, die Uebernahme aus Paperless laeuft in einen Timeout, und der
    # Grund steht in keiner Fehlermeldung. Leer heisst: die Funktion ist aus.
    PAPERLESS_PROXY_URL: str = ""
    PAPERLESS_API_TOKEN: str = ""
    PAPERLESS_INTEL_KG_TOKEN: str = ""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()
