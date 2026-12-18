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

    def file(self, path: str) -> tuple[str, bytes]:
        """Type and content of a preview or a thumbnail."""
        r = self.http.get(path)
        if r.status_code >= 400:
            raise PaperlessError(r.status_code, "GET", path)
        return r.headers.get("content-type", "").split(";")[0].strip().lower(), r.content

    def post(self, path: str, data: dict) -> Any:
        return self.request("POST", path, json=data)

    def patch(self, path: str, data: dict) -> Any:
        return self.request("PATCH", path, json=data)

    def delete(self, path: str) -> None:
        self.request("DELETE", path)

    def all(self, path: str, page_size: int = 100, **params) -> Iterator[dict]:
        page = 1
        while True:
            data = self.get(path, page=page, page_size=page_size, **params)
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
            if task := self.finished_task(task_id):
                return task
            time.sleep(1)
        raise TimeoutError("Paperless hat ein Dokument nicht rechtzeitig verarbeitet.")

    def finished_task(self, task_id: str) -> dict | None:
        """One look at an upload: None while it is still being processed."""
        data = self.get("tasks/", task_id=task_id)
        tasks = data["results"] if isinstance(data, dict) else data
        done = tasks and str(tasks[0]["status"]).upper() in ("SUCCESS", "FAILURE", "REVOKED")
        return tasks[0] if done else None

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
        result = self.stored(document)
        for name, kind in model.FIELDS.items():
            if kind == "select" and result[name] is not None:
                result[name] = self._labels[self.fields[name]["id"]].get(result[name])
            elif kind == "monetary":
                result[name] = money(result[name])
        return result

    def stored(self, document: dict) -> dict[str, Any]:
        """Custom fields by name as Paperless keeps them. Also shows values that `values` cannot read."""
        raw = {c["field"]: c["value"] for c in document["custom_fields"]}
        return {name: raw.get(self.fields[name]["id"]) if name in self.fields else None for name in model.FIELDS}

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

        Reads the document first, because Paperless replaces the whole list of fields. `expected` holds what the caller
        has seen, in the form of `stored`. If one of these fields is different by now, nothing is written and the
        answer is None.
        """
        document = self.get(f"documents/{document_id}/")
        raw = {c["field"]: c["value"] for c in document["custom_fields"]}
        now = self.stored(document)
        for name, seen in (expected or {}).items():
            # A field that somebody has emptied is as good as one that was never set.
            if now[name] != seen and not (now[name] in (None, "") and seen in (None, "")):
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
