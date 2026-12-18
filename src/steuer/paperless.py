"""Small client for the Paperless-ngx API (version 10). Errors never contain document content."""

from __future__ import annotations

import time
from collections.abc import Iterator
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from types import EllipsisType
from typing import Any

import httpx

from . import model


class PaperlessError(RuntimeError):
    def __init__(self, status: int, method: str, path: str, detail: str = ""):
        super().__init__(f"Paperless antwortet mit {status} auf {method} {path.split('?')[0]}")
        self.status, self.detail = status, detail


def money(value: Any) -> Decimal | None:
    """Paperless stores 'EUR1415.86'. An amount in another currency is no amount in euros, so it is missing."""
    number = str(value or "").removeprefix("EUR")
    if not number or number[0].isalpha():
        return None
    return Decimal(number).quantize(Decimal("0.01"))


class Paperless:
    def __init__(self, url: str, token: str, timeout: float = 60):
        self.http = httpx.Client(
            base_url=url.rstrip("/") + "/api/",
            headers={"Authorization": f"Token {token}", "Accept": "application/json; version=10"},
            timeout=timeout,
        )

    @staticmethod
    def token(url: str, user: str, password: str, wait: float = 0) -> str:
        """Log in. With `wait`, keep trying while Paperless is still starting."""
        end = time.monotonic() + wait
        while True:
            try:
                r = httpx.post(
                    f"{url.rstrip('/')}/api/token/", json={"username": user, "password": password}, timeout=15
                )
                if r.status_code == 200:
                    return r.json()["token"]
                error: Exception = PaperlessError(r.status_code, "POST", "token/")
                if r.status_code in (400, 401, 403):
                    raise error
            except httpx.TransportError as e:
                error = e
            if time.monotonic() > end:
                raise error
            time.sleep(2)

    def request(self, method: str, path: str, **kwargs) -> Any:
        r = self.http.request(method, path, **kwargs)
        if r.status_code >= 400:
            raise PaperlessError(r.status_code, method, path, r.text[:500])
        return r.json() if r.content and "json" in r.headers.get("content-type", "") else None

    def get(self, path: str, **params) -> Any:
        return self.request("GET", path, params=params)

    def post(self, path: str, data: dict) -> Any:
        return self.request("POST", path, json=data)

    def patch(self, path: str, data: dict) -> Any:
        return self.request("PATCH", path, json=data)

    def delete(self, path: str) -> None:
        self.request("DELETE", path)

    def all(self, path: str, **params) -> Iterator[dict]:
        page = 1
        while True:
            data = self.get(path, page=page, page_size=100, **params)
            yield from data["results"]
            if not data["next"]:
                return
            page += 1

    def by_name(self, path: str) -> dict[str, dict]:
        return {x["name"]: x for x in self.all(path)}

    # documents ---------------------------------------------------------------

    def upload(self, file: Path, **form) -> str:
        """Upload a copy; returns the task id. `form` takes title, created, correspondent, document_type, tags."""
        with file.open("rb") as f:
            return self.request("POST", "documents/post_document/", data=form, files={"document": (file.name, f)})

    def wait_task(self, task_id: str, timeout: float = 180) -> dict:
        """Wait until an upload is finished; returns the task with its status and related document."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            data = self.get("tasks/", task_id=task_id)
            tasks = data["results"] if isinstance(data, dict) else data
            if tasks and str(tasks[0]["status"]).upper() in ("SUCCESS", "FAILURE", "REVOKED"):
                return tasks[0]
            time.sleep(1)
        raise TimeoutError("Paperless hat ein Dokument nicht rechtzeitig verarbeitet.")

    # custom fields -----------------------------------------------------------

    @cached_property
    def fields(self) -> dict[str, dict]:
        return self.by_name("custom_fields/")

    @cached_property
    def _labels(self) -> dict[int, dict[str, str]]:
        return {
            f["id"]: {o["id"]: o["label"] for o in f["extra_data"]["select_options"]}
            for f in self.fields.values()
            if f["data_type"] == "select"
        }

    def refresh(self) -> None:
        """Forget cached field definitions, for example after a category was added."""
        self.__dict__.pop("fields", None)
        self.__dict__.pop("_labels", None)

    def values(self, document: dict) -> dict[str, Any]:
        """Custom fields by name: select values as labels, money as Decimal, everything missing as None."""
        raw = {c["field"]: c["value"] for c in document["custom_fields"]}
        result: dict[str, Any] = {}
        for name, kind in model.FIELDS.items():
            definition = self.fields.get(name)
            value = raw.get(definition["id"]) if definition else None
            if kind == "select":
                value = self._labels[definition["id"]].get(value) if value is not None else None
            elif kind == "monetary":
                value = money(value)
            result[name] = value
        return result

    def options(self, field: str) -> dict[str, str]:
        """The ids of a select field by label."""
        return {label: key for key, label in self._labels[self.fields[field]["id"]].items()}

    def set_values(
        self,
        document_id: int,
        changes: dict[str, Any],
        expected: dict[str, Any] | None = None,
        document_type: int | None | EllipsisType = ...,
    ) -> dict | None:
        """Set some custom fields by name, and the type if one is given, in one request.

        Reads the document first, because Paperless replaces the whole list of fields. `expected` holds the values the
        caller has seen, None for a missing or emptied field. If one of them is different by now, nothing is written
        and the answer is None.
        """
        document = self.get(f"documents/{document_id}/")
        raw = {c["field"]: c["value"] for c in document["custom_fields"]}
        now = self.values(document)
        for name, seen in (expected or {}).items():
            # An option this client does not know yet is a value too, although it has no label.
            empty = raw.get(self.fields[name]["id"]) in (None, "")
            if empty != (seen in (None, "")) or not (empty or now[name] == seen):
                return None
        for name, value in changes.items():
            definition = self.fields[name]
            if value is not None and definition["data_type"] == "select":
                value = self.options(name)[value]
            elif isinstance(value, Decimal):
                value = f"EUR{value:.2f}"
            raw[definition["id"]] = value
        data: dict[str, Any] = {"custom_fields": [{"field": k, "value": v} for k, v in raw.items()]}
        if document_type is not ...:
            data["document_type"] = document_type
        return self.patch(f"documents/{document_id}/", data)
