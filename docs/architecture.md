# Architecture and contract

Paperless-ngx owns every document and every value. Folder tree, Excel, start page and chat are derived and can be rebuilt.

## Rules that always hold

1. Document content is processed only by the Ollama on this PC. No cloud model, no telemetry.
2. Existing folders (`IMPORT_DIRS`) are opened read-only. The drop folder (`INBOX_DIR`) is the one place where files are taken away after they are archived.
3. No command, log line or error message prints passwords, tokens, file names or document text. Counts, Paperless ids and local report files are fine.
4. Values a person set are never overwritten. A document whose `Prüfstatus` is set is finished for the worker. Worker and start page read the document again right before they write. If a field they rely on has changed since then, nothing is written.
5. Only `automatisch geprüft` and `von Hand geprüft` count in sums (`model.COUNTED`).
6. The chat can only read.
7. The start page has no data of its own, gives the browser no Paperless token and cannot delete documents. It can take a property off the list and disconnect a mailbox; documents and mailbox stay as they are.

## Data

Names live in `src/steuer/model.py`, never as string copies elsewhere. Categories come from `config/kategorien.yaml`, rented properties from `config/objekte.yaml` (personal, not in Git). Always find the folder with `settings.config_dir()`: test installations have their own copy (`CONFIG_DIR`).

| Field | Set by |
|---|---|
| Steuerkategorie, Brutto, Netto, MwSt, Rechnungsnummer, title, sender, date, document type | Paperless-AI (`leser`) |
| Objekt, Steuerjahr, Prüfstatus | worker, by rules without AI |

A document belongs to a property when its address or one of its references (loan number, property tax number, …) is in the text. Rental categories need exactly one property.

**Identity of a property:** documents store the id of a choice of the field Objekt, not its name. When a property gets a new name, `objekte.yaml` remembers this id (`archiv`), so documents, sums, file paths and connected workbooks follow. A deleted property loses its place in the list, its choice stays as long as a document has it. The list changes first and the archive some seconds later, so everything that compares names asks `Properties.settled(options)` whether a name means the same house on both sides.

**Suggestions:** `suggest` finds a house that is missing in the list, by rules without AI. The person sees the line of the document and decides. The reader knows only the houses in the list and may file a bill for another one as private, so `worker` does not count a bill or statement with such an address: it goes to "prüfen" until the house is in the list or refused. While the own address is missing, the page asks for it instead. There is no suggestion for addresses the person has refused (`nicht_meine`), or if the new property would not find this very document.

| Document type | Prüfstatus |
|---|---|
| Rechnung, Gutschrift | `automatisch geprüft` if the gross amount is in the text, the date is plausible, the category is not `Unklar`, net + VAT = gross (±2 cents, if both are present) and a rental category has exactly one property. Otherwise `prüfen`, also if the text names instalments or earlier part invoices, and for every Rechnung with a category of income |
| Bescheinigung, Abrechnung with a rental category or a rented property in the text | always `prüfen`: interest, WEG and water statements hold deductible costs, but several amounts and often the year before |
| Bescheinigung, Abrechnung otherwise, Sonstiges | `nur abgelegt`; `prüfen` if the category is `Unklar` or a Bescheinigung, Abrechnung has the heading of a bill |

## Ways in

Mail rule, drop folder (`INBOX_DIR`), `steuer import` and the Paperless web page. A workflow adds the tag `ki-lesen` to every new document. Spreadsheets get the tag `Excel` instead. Zip and `.eml` files are not taken, because their content would be lost; they stay in the drop folder and the doctor counts them.

## Services (`compose.yaml`)

`paperless`, `db`, `broker`, `tika`, `gotenberg` start first. `steuer up` then creates fields, users and tokens and starts the profile `apps`: `leser` (Paperless-AI), `worker`, `chat` (Open WebUI), `sicherung`. Only one start works at a time on a PC, another one waits for it (`up.alone`).

**How new documents move:** the reader looks every minute (`LESER_INTERVAL`). The worker looks every 20 seconds whether anything has changed (number of documents, newest change, documents the reader has given up, list of properties) and only then works. Excel follows when nothing has changed between two looks. Every `WORKER_SECONDS` everything runs once, whatever the looks say. `LESER_KEY` opens the status pages of the reader, only `reader.py` knows them. Without an answer the worker goes on with time limits.

Accounts in Paperless: `ADMIN_USER` (the person), `ki` (view, change), `worker` (view, add, change), `chat` (view only). Nobody but the person can delete.

## Start page

A process on the PC, not a service: it also has to say that Docker is stopped, and it starts commands of this program. `steuer startseite` starts it without a window on `127.0.0.1:PORT_START`. `steuer up` renews it first of all, so that it runs the program on disk. It ends by itself when port or key in `.env` change, after the running task, because nobody can find it any more.

- **Who may ask:** A container reaches 127.0.0.1 of the PC and can fake every header. So every route that returns data or does something needs `START_KEY` in the header `X-Schluessel`. The key comes to the browser once, in the part of the address after `#`, which is never sent. There are no cookies, so another web page cannot use the browser's access. Without the key there are only the empty page, its script, style and logo.
- **Who gets the key:** This program sends or opens an address with the key only after the server has proven that it knows it (`/ping`). The address is always `http://127.0.0.1`: at `localhost` another program could answer on `[::1]`.
- **What it may start:** `jobs.STEPS` is the fixed list of tasks, `post_open` the one of folders and files. Nothing from a request becomes a command, only an import folder as one argument.
- **Where a document is:** `pipeline` stores nothing. Each look asks drop folder, tasks of the archive, documents and reader, and decides from that alone at which of the five stations every document stands and why it is stuck. A document that can be seen twice is one item. It changes one thing: after every change in the drop folder the archive can miss what comes in that moment, and then finds it only after five minutes. The date of change of such a file is moved by two seconds, once, 30 seconds after it came, so that the archive looks again.
- **Errors:** The page gets a German sentence, the memory of the server type and time. Titles, file names and values stand in neither.
- **Shortcuts:** `AUTOSTART` decides. They start `starter.py` with the `pythonw.exe` behind `.venv`, because the one in `.venv` opens a console window. With `STEUER_ENV` set they are never written.

## Desktop program

A window in `desktop/` (Rust, Tauri) for people who do not want to see a console. It decides nothing: it runs `steuer programm WHAT` with the bundled `uv.exe`, writes the choices as one JSON object to stdin and passes on every line of stdout, which is one JSON object each. `start.cmd` and the program share `bootstrap.ps1` and `up`, so both do the same.

- **Windows first:** Docker Desktop needs the Windows feature `VirtualMachinePlatform` and WSL, and its own setup does not always bring them. While Docker does not answer, `bootstrap.ps1` looks for both without admin rights. It turns the feature on before any program is installed, with one question of Windows to the person, and then ends with the code for a restart. Where Docker runs, nothing is looked at or changed.
- **Two kinds of pages:** Only the page inside the program may call its two commands, run the assistant and choose a folder. The start page opens in the same window from `127.0.0.1` and may call nothing. All other addresses open in the normal browser.
- **Name and logo:** The program hands over its own path as `STEUER_PROGRAMM`. `APP_NAME` becomes the name that people see, unless they have chosen their own: the `title` in `marke.json` beside the program, otherwise the name of the file. With this variable the buttons and messages of the start page lead to the program, called with `--neu`, and not to `start.cmd`. This repository has a neutral name, `scripts/paket.py --brand` gives a release its own. Windows finds an installed program by the internal `name` for registry, folder and file, so that one never changes. Window, shortcuts, the list of apps and the setup window show the `title`.
- **Progress:** `data/programm.txt` holds the version that was set up last. Another version in the program means one more `up`, the same version opens the start page at once.
- **What gets in:** `scripts/paket.py` packs the files of a commit, never the working folder, and stops at files of an installation.
- **Updates:** A release has `updates` in `marke.json`: an address and a public key. The start page asks that address at its start and then once a day, or after a click, and sends nothing about the person or the installation. The answer is one line of JSON and its signature (`update.announced`). Only a click installs: the task `aktualisieren` loads the setup file, compares size and checksum with the signed line and starts it like a double click. What Python loads carries no mark of the internet, so Windows does not warn. That is why a checksum beside the file is not enough. An older version is never offered. Without them, after a start with `start.cmd` or in this repository, nothing is asked and the page shows no such part.
- **Own files:** An update and a removal keep `config/mailregeln.yaml`, because the manual invites to change it.
- **Removal:** `steuer programm beenden` stops page and containers. `.env`, `data`, `config/objekte.yaml`, all documents and the database stay.

## Modules

Every module in `src/steuer` listed in `cli.MODULES` has `register(commands)`, which adds its subcommands and sets `run=<function(args) -> int | None>`.

| Module | Commands | Functions others call |
|---|---|---|
| `up` | `up [--non-interactive]`, `up --apply` (only after a changed list, for the start page) | – |
| `startpage` | `startseite [--open] [--stop]` | `start(settings)`, `stop(settings)`, `renew(settings)`, `open_page(settings)`, `running(settings) -> bool`, `shortcuts(settings)` |
| `desk` | – | `open_documents(…)`, `decide(…)`: the open documents on the start page with the houses that are missing in the list, what a person decides and takes back |
| `pipeline` | – | `look(paperless, reader, settings)`: the station of every new document; `stations(…)` pure, no I/O |
| `reader` | – | `of(settings) -> Reader` with `status()` and `problems()`, both None without an answer |
| `jobs` | – | `Jobs`: the longer tasks of the start page, one at a time, each as a process of its own |
| `program` | `programm WHAT` | what the desktop program asks for, see above |
| `starter` | – | what the shortcuts start, standard library only |
| `update` | `update` | `Updates`: what the start page knows about a newer version; `announced(text, key) -> Release` believes only the maker |
| `wizard` | `config set NAME VALUE`, `privat` | `ask(settings) -> dict`, `check_dirs(settings) -> list[str]` (problems in plain German), `yes(question, default)`, `need_window()` |
| `hardware` | `models [--check] [--simulate-vram N]` | `choose(settings) -> Profile`, `pull(settings)` |
| `doctor` | `doctor` | `run(settings) -> int`, `compose(*args, capture)`: every Docker Compose call of this installation |
| `provision` | `provision` | `run(settings) -> None`: idempotent; writes tokens to `.env` and `DATA_DIR/leser.env`, so load the settings again afterwards |
| `properties` | `objekt add`, `objekt list`, `objekt abgleichen` (the names into the archive, for the start page) | `ask_all(settings)`, `problems(entry, data, old)` and `save(entry)` for dialog and start page; `change`, `remove`, `set_own` and `reject` for the start page, with what the person saw, so that nothing newer is overwritten |
| `suggest` | – | `suggest(text, properties, refused) -> Suggestion \| None` pure, no I/O |
| `mail` | `mail add`, `mail list` | `add(settings)` interactive, `attach(…)` and `accounts(paperless)` for dialog and start page, `disconnect(paperless, address)` |
| `checks` | – | `judge(document, values, properties, today) -> Verdict` pure, no I/O |
| `records` | – | `read(paperless, settings) -> list[Record]`: the documents as Excel and start page add them up |
| `worker` | `worker [--once]`, `pruefen --nochmal` | `cycle(paperless, settings)` |
| `importer` | `import [FOLDER] [--year N] [--go]` | `sync_workbooks(paperless, settings)` |
| `report` | `excel bericht` | `write_reports(paperless, settings) -> list[int]` (years written), `rental_sums(…)`, `category_sums(…)`: the sums of Excel and start page |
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
