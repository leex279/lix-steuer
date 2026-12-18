# Architecture and contract

Paperless-ngx owns every document and every value. Folder tree, Excel and chat are derived and can be rebuilt.

## Rules that always hold

1. Document content is processed only by the Ollama on this PC. No cloud model, no telemetry.
2. Existing folders (`IMPORT_DIRS`) are opened read-only. The drop folder (`INBOX_DIR`) is the one place where files are taken away after they are archived.
3. No command, log line or error message prints passwords, tokens, file names or document text. Counts, Paperless ids and local report files are fine.
4. Values a person set are never overwritten. A document whose `Prüfstatus` is set is finished for the worker.
5. Only `automatisch geprüft` and `von Hand geprüft` count in sums (`model.COUNTED`).
6. The chat can only read.

## Data

Names live in `src/steuer/model.py`, never as string copies elsewhere. Categories come from `config/kategorien.yaml`, rented properties from `config/objekte.yaml` (personal, not in Git). Always find the folder with `settings.config_dir()`: test installations have their own copy (`CONFIG_DIR`).

| Field | Set by |
|---|---|
| Steuerkategorie, Brutto, Netto, MwSt, Rechnungsnummer, title, sender, date, document type | Paperless-AI (`leser`) |
| Objekt, Steuerjahr, Prüfstatus | worker, by rules without AI |

A document belongs to a property when its address or one of its references (loan number, property tax number, …) is in the text. Rental categories need exactly one property.

| Document type | Prüfstatus |
|---|---|
| Rechnung, Gutschrift | `automatisch geprüft` if the gross amount is in the text, the date is plausible, the category is not `Unklar`, net + VAT = gross (±2 cents, if both are present) and a rental category has exactly one property. Otherwise `prüfen`, also if the text names instalments or earlier part invoices, and for every Rechnung with a category of income |
| Bescheinigung, Abrechnung with a rental category or a rented property in the text | always `prüfen`: interest, WEG and water statements hold deductible costs, but several amounts and often the year before |
| Bescheinigung, Abrechnung otherwise, Sonstiges | `nur abgelegt`; `prüfen` if the category is `Unklar` or a Bescheinigung, Abrechnung has the heading of a bill |

## Ways in

Mail rule, drop folder (`INBOX_DIR`), `steuer import` and the Paperless web page. A workflow adds the tag `ki-lesen` to every new document. Spreadsheets get the tag `Excel` instead. Zip and `.eml` files are not taken, because their content would be lost; they stay in the drop folder and the doctor counts them.

## Services (`compose.yaml`)

`paperless`, `db`, `broker`, `tika`, `gotenberg` start first. `steuer up` then creates fields, users and tokens and starts the profile `apps`: `leser` (Paperless-AI), `worker`, `chat` (Open WebUI), `sicherung`.

Accounts in Paperless: `ADMIN_USER` (the person), `ki` (view, change), `worker` (view, add, change), `chat` (view only). Nobody but the person can delete.

## Modules

Every module in `src/steuer` listed in `cli.MODULES` has `register(commands)`, which adds its subcommands and sets `run=<function(args) -> int | None>`.

| Module | Commands | Functions others call |
|---|---|---|
| `up` | `up [--non-interactive]` | – |
| `wizard` | `config set NAME VALUE`, `privat` | `ask(settings) -> dict`, `check_dirs(settings) -> list[str]` (problems in plain German), `yes(question, default)`, `need_window()` |
| `hardware` | `models [--check] [--simulate-vram N]` | `choose(settings) -> Profile`, `pull(settings)` |
| `doctor` | `doctor` | `run(settings) -> int`, `compose(*args, capture)`: every Docker Compose call of this installation |
| `provision` | `provision` | `run(settings) -> None`: idempotent; writes tokens to `.env` and `DATA_DIR/leser.env`, so load the settings again afterwards |
| `properties` | `objekt add`, `objekt list` | `ask_all(settings)` |
| `mail` | `mail add`, `mail list` | `add(settings)` interactive |
| `checks` | – | `judge(document, values, properties, today) -> Verdict` pure, no I/O |
| `worker` | `worker [--once]`, `pruefen --nochmal` | `cycle(paperless, settings)` |
| `importer` | `import [FOLDER] [--year N] [--go]` | `sync_workbooks(paperless, settings)` |
| `report` | `excel bericht` | `write_reports(paperless, settings) -> list[int]` (years written) |
| `workbook` | `excel connect`, `excel list` | `sync_rows(paperless, settings)` |
| `backup` | `backup`, `restore FOLDER` | `last_success(settings) -> datetime | None`, `prepare_dir(settings)` |
| `chat_setup` | – | `run(settings) -> None`: idempotent setup of tools and preset |
| `smoke` | `smoke [--model M] [--chat] [--yes]` | – |

`excel` is one command with subcommands from two modules: `report.register` creates it and stores the subparsers as `commands.excel`; `workbook.register` uses that.

## Test documents

`tests/fixtures/erwartet.json` is a list; one entry per file in `tests/fixtures/belege/`:

```json
{"datei": "01-dach.pdf", "art": "pdf|scan|foto|xlsx|eml", "typ": "Rechnung", "kategorie": "Vermietung Instandhaltung",
 "objekt": "Lindenstraße 12", "absender": "…", "datum": "2025-03-14", "jahr": 2025, "nummer": "…",
 "brutto": "1190.00", "netto": "1000.00", "mwst": "190.00", "status": ["automatisch geprüft"],
 "eingang": "drop|mail|import", "zweck": "what this file tests"}
```

Missing values are `null`. `status` lists every acceptable state. `tests/fixtures/objekte.yaml` has the made-up properties in the format of `config/objekte.example.yaml`.
