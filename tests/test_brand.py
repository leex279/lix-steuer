"""Own name and logo. They are decoration: a mistake there must never stop the start."""

import json

import httpx
import pytest

from steuer import provision, settings, wizard
from steuer.paperless import Paperless


class Archive(Paperless):
    def __init__(self, refuse=False):
        super().__init__("http://paperless.test", "x")
        self.http = httpx.Client(base_url="http://paperless.test/api/", transport=httpx.MockTransport(self._answer))
        self.config = {"id": 1, "app_title": None, "app_logo": None}
        self.writes, self.refuse = 0, refuse

    def _answer(self, request):
        if request.method == "GET":
            return httpx.Response(200, json=[self.config])
        self.writes += 1
        if self.refuse:
            return httpx.Response(400, json={})
        if request.headers["content-type"].startswith("multipart"):
            name = request.read().split(b'filename="')[1].split(b'"')[0].decode()
            self.config["app_logo"] = f"/logo/{name}"
        else:
            self.config |= json.loads(request.read())
        return httpx.Response(200, json=self.config)


def test_name_and_logo_are_written_once_and_a_new_picture_replaces_the_old(tmp_path):
    logo, archive = tmp_path / "Mein Logo.PNG", Archive()
    logo.write_bytes(b"eins")
    chosen = settings.Settings({"APP_NAME": "Haus & Hof", "APP_LOGO": str(logo)})
    provision.brand(archive, chosen)
    first = archive.config["app_logo"]
    assert archive.config["app_title"] == "Haus & Hof" and first.endswith(".png")
    provision.brand(archive, chosen)
    assert archive.writes == 2, "the second start has nothing to write"
    logo.write_bytes(b"zwei")
    provision.brand(archive, chosen)
    assert archive.config["app_logo"] != first


def test_without_own_settings_the_archive_gets_the_neutral_name():
    archive = Archive()
    provision.brand(archive, settings.Settings({}))
    assert archive.config == {"id": 1, "app_title": "Steuer-Assistent", "app_logo": None}


@pytest.mark.parametrize("missing", [True, False])
def test_a_wrong_logo_is_reported_and_stops_nothing(tmp_path, capsys, missing):
    logo = tmp_path / "logo.bmp"
    if not missing:
        logo.write_bytes(b"x")
    provision.brand(Archive(refuse=True), settings.Settings({"APP_LOGO": str(logo)}))
    assert "Logo" in capsys.readouterr().out


def test_wrong_values_are_refused_when_they_are_typed(tmp_path):
    current, logo = settings.Settings({}), tmp_path / "logo.png"
    logo.write_bytes(b"x")
    assert wizard.clean("APP_LOGO", f'"{logo}"', current) == str(logo)
    assert wizard.clean("APP_LOGO", "", current) == ""
    wrong = [("APP_LOGO", str(tmp_path / "fehlt.png"))]
    for name, value in [*wrong, *(("APP_NAME", text) for text in ("x" * 49, " ", "Müller's Belege"))]:
        with pytest.raises(ValueError):
            wizard.clean(name, value, current)
