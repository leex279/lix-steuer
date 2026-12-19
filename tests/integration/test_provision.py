"""The archive after `provision`, checked against a real Paperless."""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import replace
from functools import partial

import openpyxl
import pytest

from steuer import model, provision
from steuer import settings as steuer_settings
from steuer.paperless import Paperless, PaperlessError

HOUSE, SLASH, DOT = "Lindenstraße 12", "Haus 3/4: Süd", "Hof Nr."
PROPERTIES = model.Properties(("Musterweg 1",), tuple(model.Property(n, (n,), "", ()) for n in (HOUSE, SLASH, DOT)))


@pytest.fixture(scope="module")
def archive(settings, admin):
    """Paperless with made-up properties. Afterwards everything fits config/ again."""
    before = {d["id"] for d in admin.all("documents/")}
    admin.post("trash/", {"action": "empty"})  # options are never removed while a document is in the trash
    users = provision.setup(admin, model.categories(), PROPERTIES)
    yield users
    remove(admin, [d["id"] for d in admin.all("documents/") if d["id"] not in before])
    provision.setup(admin, model.categories(), model.properties())
    provision.write_reader_env(settings.data_dir / "leser.env", model.categories(), model.properties())


@pytest.fixture(scope="module")
def accounts(settings, admin, archive) -> dict[str, Paperless]:
    url = settings.paperless_url
    return {name: Paperless(url, provision.user_token(admin, settings, name, id)) for name, id in archive.items()}


@pytest.fixture
def upload(tmp_path, accounts):
    """As the importer does it: the document first belongs to the account `worker`."""

    def run(name: str = "beleg.txt", client: Paperless | None = None, **form) -> int:
        client = client or accounts["worker"]
        file = tmp_path / name
        if not file.exists():
            file.write_text(f"Testbeleg {time.time_ns()}", "utf-8")
        task = client.wait_task(client.upload(file, **form))
        assert str(task["status"]).lower() == "success", task["result_data"]
        return task["related_document_ids"][0]

    return run


def remove(admin: Paperless, ids: list[int]) -> None:
    for id in ids:
        admin.delete(f"documents/{id}/")
    if ids:
        admin.post("trash/", {"action": "empty", "documents": ids})


def tags(admin: Paperless, document_id: int) -> set[str]:
    names = {t["id"]: t["name"] for t in admin.all("tags/")}
    return {names[t] for t in admin.get(f"documents/{document_id}/")["tags"]}


def drop(settings, admin, name: str, content: bytes) -> int:
    """Put a file into the drop folder and return the id of its document."""
    known = {d["id"] for d in admin.all("documents/")}
    target = settings.dir("INBOX_DIR") / name
    target.write_bytes(content)
    end = time.monotonic() + 90
    while time.monotonic() < end:
        new = [d["id"] for d in admin.all("documents/") if d["id"] not in known and d["original_file_name"] == name]
        if new:
            return new[0]
        time.sleep(1)
    raise AssertionError(f"{name} did not arrive")


def wait_for_file(settings, admin, document: int, expected: str) -> None:
    """Paperless moves it in the background."""
    end = time.monotonic() + 20
    while (name := admin.get(f"documents/{document}/metadata/")["media_filename"]) != expected:
        assert time.monotonic() < end, f"{name} != {expected}"
        time.sleep(0.5)
    assert (settings.dir("ARCHIVE_DIR") / "documents" / "originals" / expected).is_file()


def refused(call) -> bool:
    try:
        call()
    except PaperlessError as e:
        return e.status == 403
    return False


def test_second_run_writes_nothing(settings, admin, archive, monkeypatch):
    monkeypatch.setattr(provision, "admin", lambda *_, **__: admin)  # saves one of five logins per minute
    monkeypatch.setattr(model, "properties", lambda: PROPERTIES)
    provision.run(settings)
    env = steuer_settings.env_path()
    before = env.read_bytes()
    writes = []
    original = Paperless.request

    def recorded(self, method, path, **kwargs):
        if method != "GET":
            writes.append((method, path))
        return original(self, method, path, **kwargs)

    monkeypatch.setattr(Paperless, "request", recorded)
    provision.run(steuer_settings.load())
    assert writes == []
    assert env.read_bytes() == before


def test_all_fields_exist_with_their_type(admin, archive):
    fields = admin.by_name("custom_fields/")
    assert {n: fields[n]["data_type"] for n in model.FIELDS} == model.FIELDS
    assert fields[model.BRUTTO]["extra_data"]["default_currency"] == "EUR"
    labels = [o["label"] for o in fields[model.STATUS]["extra_data"]["select_options"]]
    assert labels == list(model.STATES)


@pytest.mark.parametrize("web", [False, True], ids=["api", "web-page"])
def test_upload_is_queued_for_the_reader(admin, upload, web):
    document = upload(**({"from_webui": "true"} if web else {}))
    assert tags(admin, document) == {model.TAG_READ}
    assert admin.get(f"documents/{document}/")["storage_path"] == admin.by_name("storage_paths/")["Steuer"]["id"]


def test_rights(accounts, upload):
    document = f"documents/{upload()}/"
    for name in ("chat", "ki", "worker"):
        assert accounts[name].get(document)["content"].startswith("Testbeleg"), name
        assert refused(lambda name=name: accounts[name].delete(document)), name
        assert refused(lambda name=name: accounts[name].get("mail_accounts/")), name
    accounts["ki"].patch(document, {"title": "vom Leser"})
    accounts["worker"].set_values(int(document.split("/")[1]), {model.JAHR: 2025})
    accounts["worker"].post(f"{document}notes/", {"note": "Hinweis"})
    assert refused(lambda: accounts["chat"].patch(document, {"title": "vom Chat"}))
    assert accounts["chat"].get(document)["title"] == "vom Leser"


def test_every_account_sees_the_shared_names(accounts):
    for name, client in accounts.items():
        assert {model.TAG_READ, model.TAG_EXCEL} <= set(client.by_name("tags/")), name
        assert set(model.DOCUMENT_TYPES) <= set(client.by_name("document_types/")), name
        assert set(model.FIELDS) <= set(client.by_name("custom_fields/")), name


def test_reader_can_create_senders_but_no_categories(admin, accounts):
    sender = accounts["ki"].post("correspondents/", {"name": "Dach Muster GmbH", "owner": None})
    try:
        assert "Dach Muster GmbH" in accounts["chat"].by_name("correspondents/")
        assert refused(lambda: accounts["ki"].post("document_types/", {"name": "Neu"}))
        field = admin.by_name("custom_fields/")[model.KATEGORIE]
        assert refused(lambda: accounts["ki"].patch(f"custom_fields/{field['id']}/", {"name": "Neu"}))
    finally:
        admin.delete(f"correspondents/{sender['id']}/")


def test_spreadsheets_are_not_read_by_the_ai(settings, admin, upload, tmp_path):
    book = openpyxl.Workbook()
    book.active.append(["Test", time.time()])
    book.save(tmp_path / "Liste.XLSX")
    assert tags(admin, upload("Liste.XLSX")) == {model.TAG_EXCEL}
    assert tags(admin, upload("werte.csv")) == {model.TAG_EXCEL}
    # Only the last part of the name counts.
    assert tags(admin, upload("liste.xlsx.txt")) == {model.TAG_READ}


def test_drop_folder(settings, admin, accounts, tmp_path):
    book = openpyxl.Workbook()
    book.active.append(["Eingang", time.time()])
    book.save(tmp_path / "x.xlsx")
    table = drop(settings, admin, "Eingang Übersicht.xlsx", (tmp_path / "x.xlsx").read_bytes())
    letter = drop(settings, admin, "Eingang Brief.txt", f"Eingang {time.time()}".encode())
    assert tags(admin, table) == {model.TAG_EXCEL}
    assert tags(admin, letter) == {model.TAG_READ}
    assert accounts["chat"].get(f"documents/{letter}/")["id"] == letter


def test_folders_and_file_names_on_windows(settings, admin, upload):
    document = upload(title="Nichts gesetzt", created="2025-03-14")
    sender = admin.post("correspondents/", {"name": "Müßig & Söhne GmbH", "owner": None, "matching_algorithm": 0})["id"]
    stored = partial(wait_for_file, settings, admin, document)

    try:
        stored("Unsortiert/Unsortiert/2025-03-14 Nichts gesetzt.txt")
        admin.set_values(document, {model.JAHR: 2025, model.KATEGORIE: "Krankheitskosten"})
        stored("2025/Krankheitskosten/2025-03-14 Nichts gesetzt.txt")
        admin.patch(f"documents/{document}/", {"correspondent": sender, "title": 'Öl/Größe: a?b "c".'})
        stored("2025/Krankheitskosten/2025-03-14 Müßig & Söhne GmbH Öl-Größe- a-b -c-.txt")
        admin.patch(f"documents/{document}/", {"title": "Öl"})
        for name, folder in {HOUSE: HOUSE, SLASH: "Haus 3-4- Süd", DOT: "Hof Nr"}.items():
            admin.set_values(document, {model.OBJEKT: name})
            stored(f"2025/Krankheitskosten/{folder}/2025-03-14 Müßig & Söhne GmbH Öl.txt")
        admin.set_values(document, {model.OBJEKT: None})
        stored("2025/Krankheitskosten/2025-03-14 Müßig & Söhne GmbH Öl.txt")
        admin.patch(f"documents/{document}/", {"title": "Ü" * 128})
        stored(f"2025/Krankheitskosten/2025-03-14 Müßig & Söhne GmbH {'Ü' * 70}.txt")
    finally:
        admin.delete(f"correspondents/{sender}/")


def test_changed_categories_and_properties_keep_values(admin, archive, upload):
    document = upload()
    unused = {"Test ungenutzt": model.Category("Test ungenutzt", "", "neutral", False)}
    used = {"Test genutzt": model.Category("Test genutzt", "", "neutral", False)}
    added = {"Test neu": model.Category("Test neu", "", "neutral", False)}
    base = model.categories()
    provision.setup(admin, {**base, **unused, **used}, PROPERTIES)
    ids = options(admin, model.KATEGORIE)
    admin.set_values(document, {model.KATEGORIE: "Test genutzt", model.OBJEKT: HOUSE})

    # "Test genutzt" is renamed to "Test neu", the other one is dropped, and the house is sold.
    provision.setup(admin, {**added, **base}, replace(PROPERTIES, items=PROPERTIES.items[1:]))
    time.sleep(3)  # Paperless clears values of removed options in the background
    after = options(admin, model.KATEGORIE)
    values = admin.values(admin.get(f"documents/{document}/"))
    assert values[model.KATEGORIE] == "Test genutzt"
    assert values[model.OBJEKT] == HOUSE
    assert "Test neu" in after
    assert "Test ungenutzt" not in after
    assert all(after[name] == ids[name] for name in base)

    # A document in the trash can come back, so its category is still in use.
    admin.delete(f"documents/{document}/")
    provision.setup(admin, base, PROPERTIES)
    assert "Test genutzt" in options(admin, model.KATEGORIE)
    admin.post("trash/", {"action": "empty", "documents": [document]})
    provision.setup(admin, base, PROPERTIES)
    assert options(admin, model.KATEGORIE) == {name: ids[name] for name in base}


def test_documents_and_files_follow_a_new_name(settings, admin, accounts, upload):
    documents = {title: upload(f"{title}.txt", title=title, created="2025-03-14") for title in ("Eins", "Zwei")}
    ids = options(admin, model.OBJEKT)
    for document, house in zip(documents.values(), (HOUSE, SLASH), strict=True):
        admin.set_values(document, {model.JAHR: 2025, model.KATEGORIE: "Krankheitskosten", model.OBJEKT: house})

    with pytest.raises(PaperlessError) as e:
        provision.sync_properties(accounts["worker"], named("Haus am Park", SLASH, ids))
    assert e.value.status == 403, "only the person may change a field"
    try:
        for names in (("Haus am Park", "Haus Süd"), ("Haus Süd", "Haus am Park")):  # and then swapped
            provision.sync_properties(admin, named(*names, ids))
            admin.refresh()
            for (title, document), name in zip(documents.items(), names, strict=True):
                assert admin.values(admin.get(f"documents/{document}/"))[model.OBJEKT] == name
                wait_for_file(settings, admin, document, f"2025/Krankheitskosten/{name}/2025-03-14 {title}.txt")
    finally:
        provision.sync_properties(admin, named(HOUSE, SLASH, ids))
    assert options(admin, model.OBJEKT) == ids


def named(first: str, second: str, ids: dict[str, str]) -> model.Properties:
    """The made-up properties, the first two with these names and the ids they had from the start."""
    house, slash, *others = PROPERTIES.items
    items = (replace(house, name=first, option=ids[HOUSE]), replace(slash, name=second, option=ids[SLASH]), *others)
    return replace(PROPERTIES, items=items)


def test_deleted_property_keeps_its_documents_and_gets_them_back(admin, accounts, upload):
    document = upload()
    ids = options(admin, model.OBJEKT)
    admin.set_values(document, {model.OBJEKT: HOUSE})

    def house() -> str | None:
        time.sleep(3)  # Paperless clears values of removed options in the background
        admin.refresh()
        return admin.values(admin.get(f"documents/{document}/"))[model.OBJEKT]

    provision.sync_properties(admin, replace(PROPERTIES, items=PROPERTIES.items[1:]))
    assert house() == HOUSE
    assert provision.documents_with(accounts["worker"], model.OBJEKT, ids[HOUSE]) >= 1, "the start page may ask this"
    try:
        # Another one gets its name. The page refuses that, but the archive must not mix them up in any case.
        left = named("x", HOUSE, ids)
        provision.sync_properties(admin, replace(left, items=left.items[1:]))
        assert house() == f"{HOUSE} (früher)"
        assert options(admin, model.OBJEKT)[HOUSE] == ids[SLASH]
    finally:
        provision.sync_properties(admin, named(HOUSE, SLASH, ids))
    provision.sync_properties(admin, replace(PROPERTIES, items=PROPERTIES.items[1:]))
    provision.sync_properties(admin, PROPERTIES)  # created again under the same name
    assert house() == HOUSE and options(admin, model.OBJEKT) == ids


def test_no_properties_still_gives_a_field(admin, archive):
    provision.setup(admin, model.categories(), model.Properties((), ()))
    assert provision.NO_PROPERTY in options(admin, model.OBJEKT)
    provision.setup(admin, model.categories(), PROPERTIES)
    assert provision.NO_PROPERTY not in options(admin, model.OBJEKT)


def options(admin: Paperless, field: str) -> dict[str, str]:
    admin.refresh()
    return {o["label"]: o["id"] for o in admin.fields[field]["extra_data"]["select_options"]}


def test_view_shows_only_what_needs_a_look(admin, archive, upload):
    check, done = upload("a.txt"), upload("b.txt")
    admin.set_values(check, {model.STATUS: model.PRUEFEN})
    admin.set_values(done, {model.STATUS: model.AUTO})
    view = admin.by_name("saved_views/")["Zu prüfen"]
    found = {d["id"] for d in admin.all("documents/", custom_field_query=view["filter_rules"][0]["value"])}
    assert check in found and done not in found
    assert (view["sort_field"], view["sort_reverse"]) == ("added", True)
    shown = admin.get("ui_settings/")["settings"]["saved_views"]
    assert view["id"] in shown["sidebar_views_visible_ids"]
    assert view["id"] in shown["dashboard_views_visible_ids"]


def test_reader_settings_arrive_unchanged_in_a_container(settings, tmp_path):
    """Compose reads leser.env with its own rules for quotes, line breaks and `$`."""
    nasty = model.Properties(("Am Öltor 3",), (model.Property('O\'Brien "Hof" $HOME ${X} #1 €', ("A\\'b 1",), "", ()),))
    provision.write_reader_env(tmp_path / "leser.env", model.categories(), nasty)
    compose = {
        "name": settings["COMPOSE_PROJECT_NAME"] + "-env",
        "services": {
            "leser": {
                "image": "docker.io/valkey/valkey:9-alpine",
                "network_mode": "none",
                "env_file": [(tmp_path / "leser.env").as_posix()],
                "entrypoint": ["printenv"],
            }
        },
    }
    (tmp_path / "compose.yaml").write_text(json.dumps(compose), "utf-8")

    def value(key: str) -> str:
        command = ["docker", "compose", "-f", str(tmp_path / "compose.yaml"), "run", "--rm", "leser", key]
        done = subprocess.run(command, capture_output=True, check=True, cwd=tmp_path)
        return done.stdout.decode("utf-8").replace("\r\n", "\n").removesuffix("\n")

    from steuer import reader_prompt

    assert value("SYSTEM_PROMPT") == reader_prompt.system_prompt(model.categories(), nasty).replace("\\", "/")
    assert json.loads(value("CUSTOM_FIELDS")) == json.loads(reader_prompt.custom_fields())
