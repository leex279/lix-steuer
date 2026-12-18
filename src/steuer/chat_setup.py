"""Sets up Open WebUI: the tools, the assistant "Steuer" as the only choice, and a plain interface.

The shapes follow Open WebUI 0.14.2 (routers tools.py, models.py, configs.py, auths.py). Safe to repeat.
"""

from __future__ import annotations

import base64
import time
from typing import Any

import httpx

from . import model
from .settings import DEFAULTS, ROOT, Settings

ID = "steuer"
EMAIL = "steuer@localhost.local"  # WEBUI_ADMIN_EMAIL in compose.yaml
# Open WebUI adds its own tools and menus unless each is switched off. They crowd a small model, and it called them
# with wrong arguments. Nothing here may reach the internet or write anything.
CAPABILITIES = (
    "builtin_tools",
    "code_interpreter",
    "file_upload",
    "image_generation",
    "memory",
    "terminal",
    "video_generation",
    "vision",
    "web_search",
)
# Open WebUI refuses SVG here. The picture is stored inside the assistant, so a photo would slow down every page.
LOGO_TYPES = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".gif": "gif"}
LOGO_SIZE = 300_000
# Areas of Open WebUI that a person with tax questions does not need.
FEATURES = (
    "ENABLE_API_KEYS",
    "ENABLE_APPS",
    "ENABLE_ARTIFACTS",
    "ENABLE_AUTOMATIONS",
    "ENABLE_AUTOMATION_WEBHOOKS",
    "ENABLE_CALENDAR",
    "ENABLE_CALENDAR_CALDAV",
    "ENABLE_CALENDAR_PUBLISHING",
    "ENABLE_CALENDAR_SUBSCRIPTIONS",
    "ENABLE_CANVAS",
    "ENABLE_CHANNELS",
    "ENABLE_COMMENTS",
    "ENABLE_COMMUNITY_SHARING",
    "ENABLE_FOLDERS",
    "ENABLE_MEMORIES",
    "ENABLE_MEMORY_SYSTEM_CONTEXT",
    "ENABLE_MESSAGE_RATING",
    "ENABLE_NOTES",
    "ENABLE_SIGNUP",
    "ENABLE_TASKS",
    "ENABLE_TEAMS",
    "ENABLE_TETHER",
    "ENABLE_USER_STATUS",
    "ENABLE_USER_WEBHOOKS",
)


def run(settings: Settings) -> None:
    with httpx.Client(base_url=f"http://127.0.0.1:{settings['PORT_CHAT']}", timeout=60, trust_env=False) as chat:
        _sign_in(chat, settings["ADMIN_PASSWORD"])
        _save(chat, "tools/", "tools/create", f"tools/id/{ID}/update", _tool())
        _save(chat, "models/all", "models/create", "models/model/update", _assistant(settings))
        _tidy(chat)


def _call(chat: httpx.Client, method: str, path: str, data: Any = None) -> Any:
    r = chat.request(method, "/api/v1/" + path, json=data)
    if r.is_error:
        raise RuntimeError(f"Der Chat hat einen Schritt der Einrichtung abgelehnt (Fehler {r.status_code}, {path}).")
    return r.json()


def _sign_in(chat: httpx.Client, password: str, wait: float = 300) -> None:
    end = time.monotonic() + wait
    while True:
        try:
            if chat.get("/health", timeout=5).is_success:
                break
        except httpx.TransportError:
            pass  # still starting
        if time.monotonic() > end:
            raise RuntimeError("Der Chat startet nicht. Bitte start.cmd noch einmal ausführen.")
        time.sleep(2)
    r = chat.post("/api/v1/auths/signin", json={"email": EMAIL, "password": password})
    if r.is_client_error and r.status_code != 429:
        raise RuntimeError(
            "Der Chat nimmt das Passwort nicht an, vermutlich wurde es im Chat geändert.\n"
            "Bitte dort unter Einstellungen > Konto wieder das Passwort aus data/zugangsdaten.txt eintragen."
        )
    if r.is_error:
        raise RuntimeError("Die Anmeldung am Chat klappt gerade nicht. Bitte in fünf Minuten noch einmal starten.")
    chat.headers["Authorization"] = f"Bearer {r.json()['token']}"


def _save(chat: httpx.Client, listing: str, create: str, update: str, form: dict) -> None:
    exists = any(x["id"] == form["id"] for x in _call(chat, "GET", listing))
    _call(chat, "POST", update if exists else create, form)


def _tool() -> dict:
    return {
        "id": ID,
        "name": "Steuer",
        "content": (ROOT / "chat" / "steuer_tools.py").read_text("utf-8"),
        "meta": {"description": "Eigene Belege und Steuerrecht"},
    }


def system_prompt() -> str:
    """The prompt names the valid categories. Properties are missing on purpose: asked about "Lindenstraße",
    a small model picked one of two houses from the list. The tool knows them and asks back."""
    text = (ROOT / "chat" / "systemprompt.md").read_text("utf-8")
    # Names only: with the hints, small models answered tax questions from them instead of asking the tool.
    categories = ", ".join(model.categories())
    return text.replace("{kategorien}", categories)


def _logo(settings: Settings) -> dict[str, str]:
    """The picture of the assistant. Only decoration, so a wrong file is reported and stops nothing."""
    if not settings.get("APP_LOGO"):
        return {}
    path = settings.dir("APP_LOGO")
    kind = LOGO_TYPES.get(path.suffix.lower())
    if not kind:
        print("Der Chat nimmt als Logo nur PNG, JPG und GIF. Er zeigt deshalb kein eigenes Logo.")
        return {}
    try:
        image = path.read_bytes()
    except OSError:
        print("Das Logo aus APP_LOGO lässt sich nicht öffnen. Der Chat zeigt deshalb kein eigenes Logo.")
        return {}
    if len(image) > LOGO_SIZE:
        print("Das Logo ist für den Chat zu groß, erlaubt sind 300 KB. Er zeigt deshalb kein eigenes Logo.")
        return {}
    return {"profile_image_url": f"data:image/{kind};base64,{base64.b64encode(image).decode()}"}


def _assistant(settings: Settings) -> dict:
    properties = model.properties().items
    questions = [
        f"Was habe ich dieses Jahr für {properties[0].name} ausgegeben, nach Kategorie?"
        if properties
        else "Was habe ich dieses Jahr ausgegeben, nach Kategorie?",
        "Welche Belege zur Grundsteuer gibt es?",
        "Wie lange muss ich Rechnungen aufbewahren?",
        "Kann ich die Kosten für ein neues Dach auf mehrere Jahre verteilen?",
    ]
    own_name = settings["APP_NAME"] != DEFAULTS["APP_NAME"]
    return {
        "id": ID,
        "name": settings["APP_NAME"] if own_name else "Steuer",
        "base_model_id": settings["READ_MODEL"],
        "is_active": True,
        "meta": {
            "description": "Fragen zu Ihren Belegen und zum Steuerrecht. Keine Steuerberatung.",
            "toolIds": [ID],
            "hidden": False,
            "capabilities": dict.fromkeys(CAPABILITIES, False),
            "suggestion_prompts": [{"content": q, "title": [q, ""]} for q in questions],
            **_logo(settings),
        },
        "params": {
            "system": system_prompt(),
            "function_calling": "native",
            "think": False,
            "temperature": 0,
            "num_ctx": 8192,
        },
    }


def _tidy(chat: httpx.Client) -> None:
    """Every other model stays usable for the assistant but disappears from the list, also one installed later."""
    models = _call(chat, "GET", "configs/models")
    defaults = (models.get("DEFAULT_MODEL_METADATA") or {}) | {"hidden": True}
    chosen = {"DEFAULT_MODELS": ID, "MODEL_ORDER_LIST": [ID], "DEFAULT_MODEL_METADATA": defaults}
    _call(chat, "POST", "configs/models", models | chosen)

    _call(chat, "POST", "auths/admin/config", _call(chat, "GET", "auths/admin/config") | dict.fromkeys(FEATURES, False))
    code = _call(chat, "GET", "configs/code_execution")
    _call(
        chat,
        "POST",
        "configs/code_execution",
        code | {"ENABLE_CODE_EXECUTION": False, "ENABLE_CODE_INTERPRETER": False},
    )

    # Without its own version the interface greets the person with English release notes.
    version = chat.get("/api/version").json()["version"]
    _call(chat, "POST", "users/user/settings/update", {"ui": {"version": version, "showChangelog": False}})
