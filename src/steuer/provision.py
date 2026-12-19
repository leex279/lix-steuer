"""Set up Paperless through its API: fields, tags, views, users, rights and workflows. Safe to repeat."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path

from . import model, reader_prompt
from . import settings as config
from .paperless import Paperless, PaperlessError

# Paperless refuses a select field without options, so a PC without rented properties needs one.
NO_PROPERTY = "(noch kein Objekt angelegt)"
# Sender and title are cut: with a file name over 255 bytes Paperless silently leaves the file where it is, and Windows
# programs cannot open paths over 260 characters.
STORAGE_PATH = (
    f"{{{{ custom_fields|get_cf_value('{model.JAHR}','Unsortiert') }}}}/"
    f"{{{{ custom_fields|get_cf_value('{model.KATEGORIE}','Unsortiert') }}}}/"
    f"{{% if custom_fields|get_cf_value('{model.OBJEKT}') %}}"
    f"{{{{ custom_fields|get_cf_value('{model.OBJEKT}') }}}}/{{% endif %}}"
    "{{ created }}{% if correspondent %} {{ correspondent|truncate(40, True, '', 0) }}{% endif %}"
    " {{ title|truncate(70, True, '', 0) }}"
)
VIEW = [f"view_{x}" for x in ("document", "tag", "correspondent", "documenttype", "storagepath", "customfield")]
VIEW += ["view_uisettings", "view_user", "view_group"]
RIGHTS = {
    # The reader creates senders it meets for the first time.
    "ki": [*VIEW, "change_document", "add_correspondent", "change_correspondent"],
    # The worker uploads documents, follows their tasks and leaves notes.
    "worker": [
        *VIEW,
        *(f"{verb}_{x}" for verb in ("add", "change") for x in ("document", "tag", "correspondent", "note")),
        "view_note",
        "view_paperlesstask",
    ],
    "chat": VIEW,
}
ALL_SOURCES = [1, 2, 3, 4]  # drop folder, API, mail, web page
CONSUMPTION, ASSIGN, REMOVE = 1, 1, 2


def admin(settings: config.Settings, wait: float = 90) -> Paperless:
    """Client of the person's account. Waits while Paperless starts or limits logins (5 per minute)."""
    url = settings.paperless_url
    return Paperless(url, Paperless.token(url, settings["ADMIN_USER"], settings["ADMIN_PASSWORD"], wait=wait))


def run(settings: config.Settings) -> None:
    """Writes the tokens to .env, so callers must load the settings again afterwards."""
    from . import mail  # builds on this module

    paperless = admin(settings)
    categories, properties = model.categories(), model.properties()
    users = setup(paperless, categories, properties)
    tokens = {f"{name.upper()}_TOKEN": user_token(paperless, settings, name, users[name]) for name in RIGHTS}
    if any(settings.get(key) != value for key, value in tokens.items()):
        config.save(tokens)
    write_reader_env(settings.data_dir / "leser.env", categories, properties)
    mail.sync_rules(paperless)
    brand(paperless, settings)


def setup(paperless: Paperless, categories: dict[str, model.Category], properties: model.Properties) -> dict[str, int]:
    """Everything inside Paperless. Returns the user ids by name."""
    choices = {
        model.KATEGORIE: dict.fromkeys(categories, ""),
        model.OBJEKT: properties.remembered,
        model.STATUS: dict.fromkeys(model.STATES, ""),
    }
    fields = ensure_fields(paperless, choices)

    # An object without owner is visible to every account; otherwise it would belong to the admin only.
    shared = {"owner": None, "matching_algorithm": 0}
    tags = paperless.by_name("tags/")
    read = ensure(paperless, "tags/", tags, model.TAG_READ, {**shared, "color": "#1d3fc4"})["id"]
    excel = ensure(paperless, "tags/", tags, model.TAG_EXCEL, {**shared, "color": "#1d6f42"})["id"]
    types = paperless.by_name("document_types/")
    for name in model.DOCUMENT_TYPES:
        ensure(paperless, "document_types/", types, name, shared)
    paths = paperless.by_name("storage_paths/")
    path = ensure(paperless, "storage_paths/", paths, "Steuer", {**shared, "path": STORAGE_PATH})["id"]

    users = ensure_users(paperless)
    ensure_workflows(paperless, read, excel, path, users)
    ensure_views(paperless, fields)
    paperless.refresh()
    return users


def brand(paperless: Paperless, settings: config.Settings) -> None:
    """Name and logo of the archive. Only decoration, so a wrong file is reported and stops nothing."""
    current = paperless.get("config/")[0]
    url, name = f"config/{current['id']}/", settings["APP_NAME"]
    if current["app_title"] != name:
        try:
            paperless.patch(url, {"app_title": name})
        except PaperlessError:
            print("Der Name in APP_NAME ist zu lang für das Archiv, erlaubt sind 48 Zeichen.")
    if not settings.get("APP_LOGO"):
        return
    path = settings.dir("APP_LOGO")
    if not path.is_file():
        print("Das Logo aus APP_LOGO wurde nicht gefunden. Das Archiv behält das bisherige.")
        return
    image = path.read_bytes()
    # The checksum in the file name tells whether this picture is already there.
    mark = f"logo-{hashlib.sha256(image).hexdigest()[:12]}"
    if mark in (current["app_logo"] or ""):
        return
    try:
        paperless.request("PATCH", url, files={"app_logo": (mark + path.suffix.lower(), image)})
    except PaperlessError:
        print("Das Archiv nimmt das Logo nicht an. Erlaubt sind PNG, JPG, GIF und SVG.")


def ensure(paperless: Paperless, path: str, existing: dict[str, dict], name: str, wanted: dict, key="name") -> dict:
    """Create an object or correct what differs. Nothing is written when everything fits."""
    current = existing.get(name)
    if current is None:
        return paperless.post(path, {key: name, **wanted})
    changes = {k: v for k, v in wanted.items() if not same(current.get(k), v)}
    return paperless.patch(f"{path}{current['id']}/", changes) if changes else current


def same(current, wanted) -> bool:
    """Compare only what we set: Paperless adds many more keys to its answers."""
    if isinstance(wanted, dict):
        return isinstance(current, dict) and all(same(current.get(k), v) for k, v in wanted.items())
    if isinstance(wanted, list):
        return isinstance(current, list) and len(current) == len(wanted) and all(map(same, current, wanted))
    return current == wanted


# fields ----------------------------------------------------------------------


def ensure_fields(paperless: Paperless, choices: dict[str, dict[str, str]]) -> dict[str, dict]:
    existing = paperless.by_name("custom_fields/")
    return {name: ensure_field(paperless, existing, name, choices.get(name, {})) for name in model.FIELDS}


def ensure_field(paperless: Paperless, existing: dict[str, dict], name: str, choices: Mapping[str, str]) -> dict:
    """`choices` are the labels of a select field, each with the id the list remembers for it."""
    kind = model.FIELDS[name]
    wanted: dict = {"data_type": kind}
    if kind == "monetary":
        wanted["extra_data"] = {"default_currency": "EUR"}
    elif kind == "select":
        options = select_options(paperless, existing.get(name), choices or {NO_PROPERTY: ""})
        wanted["extra_data"] = {"select_options": options}
    return ensure(paperless, "custom_fields/", existing, name, wanted)


def sync_properties(paperless: Paperless, properties: model.Properties) -> None:
    """Only the field "Objekt", so a changed list reaches the documents within seconds. `setup` does the same later."""
    ensure_field(paperless, paperless.by_name("custom_fields/"), model.OBJEKT, properties.remembered)


def select_options(paperless: Paperless, field: dict | None, choices: Mapping[str, str]) -> list[dict]:
    if field is None:
        return merge_options([], choices, lambda _: False)
    return merge_options(
        field["extra_data"]["select_options"], choices, lambda option: option_in_use(paperless, field["id"], option)
    )


def merge_options(current: list[dict], wanted: Mapping[str, str], in_use: Callable[[str], bool]) -> list[dict]:
    """Documents store the id of an option. `wanted` are the labels with the id each remembers: it keeps that one, also
    under a new label. The others keep the id of their label. Used options stay even if the file drops them."""
    own = model.own_choices(wanted, {o["label"]: o["id"] for o in current})
    options = [{"label": label, "id": own[label]} if label in own else {"label": label} for label in wanted]
    labels = set(wanted)
    for option in current:
        if option["id"] in own.values() or not in_use(option["id"]):
            continue
        label = option["label"]
        while label in labels:  # two options with one label could not be told apart any more
            label += " (früher)"
        labels.add(label)
        options.append({**option, "label": label})
    return options


def option_in_use(paperless: Paperless, field_id: int, option: str) -> bool:
    # Documents in the trash can be restored, and the trash does not tell their values.
    return bool(documents_with(paperless, field_id, option) or paperless.get("trash/", page_size=1)["count"])


def documents_with(paperless: Paperless, field: int | str, option: str) -> int:
    """How many documents have this option of a field, given by number or name."""
    query = json.dumps([field, "exact", option])
    return paperless.get("documents/", custom_field_query=query, page_size=1)["count"]


# users -----------------------------------------------------------------------


def ensure_users(paperless: Paperless) -> dict[str, int]:
    existing = {
        u["username"]: {**u, "user_permissions": sorted(u["user_permissions"])} for u in paperless.all("users/")
    }
    return {
        name: ensure(paperless, "users/", existing, name, {"user_permissions": sorted(rights)}, key="username")["id"]
        for name, rights in RIGHTS.items()
    }


def user_token(paperless: Paperless, settings: config.Settings, name: str, user_id: int) -> str:
    url, token = settings.paperless_url, settings.get(f"{name.upper()}_TOKEN")
    if token and token_belongs_to(url, token, name):
        return token
    # A new user has no password yet, and after a restore the users still have the old ones.
    password = settings[f"{name.upper()}_PASSWORD"]
    paperless.patch(f"users/{user_id}/", {"password": password})
    return Paperless.token(url, name, password, wait=90)


def token_belongs_to(url: str, token: str, name: str) -> bool:
    try:
        return Paperless(url, token).get("ui_settings/")["user"]["username"] == name
    except PaperlessError as e:
        if e.status in (401, 403):
            return False
        raise


# workflows and views ---------------------------------------------------------


def ensure_workflows(paperless: Paperless, read: int, excel: int, path: int, users: dict[str, int]) -> None:
    existing = paperless.by_name("workflows/")
    trigger = {"type": CONSUMPTION, "sources": ALL_SOURCES, "matching_algorithm": 0}
    assign = {
        "type": ASSIGN,
        "assign_tags": [read],
        "assign_storage_path": path,
        "assign_view_users": [users["chat"]],
        "assign_change_users": sorted([users["ki"], users["worker"]]),
    }
    # Paperless insists on a file pattern for this kind of trigger.
    wanted = {"order": 1, "enabled": True, "triggers": [{**trigger, "filter_filename": "*"}], "actions": [assign]}
    ensure(paperless, "workflows/", existing, "Neuer Beleg", wanted)
    # Runs second and takes the first one's tag back, before the document is stored. A trigger takes one file pattern.
    wanted = {
        "order": 2,
        "enabled": True,
        "triggers": [{**trigger, "filter_filename": f"*{suffix}"} for suffix in model.SPREADSHEETS],
        "actions": [{"type": REMOVE, "remove_tags": [read]}, {"type": ASSIGN, "assign_tags": [excel]}],
    }
    ensure(paperless, "workflows/", existing, "Tabellen", wanted)


def ensure_views(paperless: Paperless, fields: dict[str, dict]) -> None:
    existing = paperless.by_name("saved_views/")
    states = {o["label"]: o["id"] for o in fields[model.STATUS]["extra_data"]["select_options"]}
    ensure_view(
        paperless, existing, fields, "Zu prüfen", "exclamation-triangle", (model.STATUS, "exact", states[model.PRUEFEN])
    )
    # "From this year on", so the view stays useful in January until the setup runs again.
    ensure_view(paperless, existing, fields, "Aktuelles Jahr", "calendar", (model.JAHR, "gte", date.today().year))


def ensure_view(paperless: Paperless, existing: dict, fields: dict, name: str, icon: str, condition: tuple) -> None:
    field, operator, value = condition
    query = json.dumps(["AND", [[fields[field]["id"], operator, value]]])
    rules = [{"rule_type": 42, "value": query}]
    if name in existing:
        # Columns, order and place in the menu may have been changed by the person.
        ensure(paperless, "saved_views/", existing, name, {"filter_rules": rules})
        return
    columns = [f"custom_field_{fields[f]['id']}" for f in (model.KATEGORIE, model.OBJEKT, model.BRUTTO)]
    view = {
        "name": name,
        "icon": icon,
        "filter_rules": rules,
        "sort_field": "added",
        "sort_reverse": True,
        "display_mode": "table",
        "display_fields": ["created", "correspondent", "title", *columns],
        "show_in_sidebar": True,
        "show_on_dashboard": True,
    }
    # Only version 9 of the API can place a new view in the menu and on the start page in one step.
    paperless.request("POST", "saved_views/", json=view, headers={"Accept": "application/json; version=9"})


# reader ----------------------------------------------------------------------


def write_reader_env(path: Path, categories: dict[str, model.Category], properties: model.Properties) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(reader_prompt.env_file(categories, properties), "utf-8", newline="\n")


def register(commands) -> None:
    parser = commands.add_parser("provision", help="Archiv einrichten oder nach einer Änderung auffrischen")
    parser.set_defaults(run=command)


def command(args) -> int:
    run(config.load())
    print('Das Archiv ist eingerichtet. Damit auch der KI-Leser Änderungen übernimmt, bitte "start.cmd" ausführen.')
    return 0
