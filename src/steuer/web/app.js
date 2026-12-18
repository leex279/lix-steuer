"use strict";

// Names, titles and notes come from strangers. They enter the page as text only, never as markup.

const VIEWS = ["start", "verwaltung"];
const page = {
  key: null,
  started: null, // start time of the server: a new one means that the program was renewed
  info: null, // answer of /api/stand
  checked: 0, // when the checks were last asked for
  loaded: 0, // when numbers and documents were last asked for
  offline: false,
  archive: true, // whether the archive answers
  numbers: null, // answer of /api/zahlen
  choices: null, // answer of /api/belege/offen
  documents: null, // the open ones in the order of the list, which stays the same while the person works
  current: null, // the document in the form, as it was when it came there
  drafts: new Map(), // typed but not saved, by document
  decided: 0,
  undo: null,
  change: 0, // counts decisions, so that an older answer cannot bring a document back
  picture: null, // address of the shown picture
  files: [],
  jobs: null, // answer of /api/auftrag
  timer: 0, // of the next look at the running task
  place: null, // the property that gets more numbers, null for a new one
  confirm: false, // whether the next click saves an address without a house number
  boxes: null, // answer of /api/postfaecher
};

// helpers ---------------------------------------------------------------------

const $ = (id) => document.getElementById(id);

function make(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name in node) node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

function icon(name) {
  const space = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(space, "svg");
  const use = document.createElementNS(space, "use");
  svg.setAttribute("class", "i");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}

function daysAgo(time) {
  const midnight = (date) => new Date(date).setHours(0, 0, 0, 0);
  const days = Math.round((midnight(Date.now()) - midnight(time)) / 864e5);
  return days < 1 ? "heute" : days === 1 ? "gestern" : `vor ${days} Tagen`;
}

function euro(text) {
  // "11757.83" from Python. Never through a number, which would lose cents.
  const [whole, cents] = text.split(".");
  return `${whole.replace(/\B(?=(\d{3})+$)/g, ".")},${cents}`;
}

function clock(time) {
  return new Date(time).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
}

// the server ------------------------------------------------------------------

function takeKey() {
  // Browsers do not send the part after #. It also leaves the address bar, so that nobody copies it by accident.
  const given = new URLSearchParams(location.hash.slice(1)).get("schluessel");
  if (given) {
    localStorage.setItem("schluessel", given);
    history.replaceState(null, "", "/");
  }
  page.key = localStorage.getItem("schluessel");
}

async function api(method, path, body) {
  const options = { method, headers: { "X-Schluessel": page.key } };
  if (body) options.body = body instanceof Blob ? body : JSON.stringify(body);
  let answer;
  try {
    answer = await fetch(path, options);
  } catch {
    setOffline(true);
    throw Object.assign(new Error("Die Startseite antwortet gerade nicht."), { status: 0 });
  }
  setOffline(false);
  if (answer.status === 401) {
    showKeyPage();
    throw Object.assign(new Error("Der Schlüssel passt nicht."), { status: 401 });
  }
  const started = answer.headers.get("X-Gestartet");
  if (page.started && started && page.started !== started) location.reload();
  page.started = started || page.started;
  if (!answer.headers.get("Content-Type").startsWith("application/json")) return answer;
  const data = await answer.json();
  if (!answer.ok) throw Object.assign(new Error(data.error), { status: answer.status, data });
  return data;
}

function quiet(promise) {
  // For work in the background: what the server refuses shows up elsewhere, a mistake in this file must not hide.
  return promise.catch((error) => {
    if (error.status === undefined) throw error;
  });
}

function setOffline(offline) {
  if (offline && !page.offline) setTimeout(retry, 3000);
  page.offline = offline;
}

async function retry() {
  // The server was renewed or ended. With its first answer the page loads itself again.
  try {
    await api("GET", "/api/stand");
  } catch (error) {
    if (!error.status) setTimeout(retry, 3000);
  }
}

// side bar and checks -----------------------------------------------------------

// Short text, link and what it does, by the name of the check. Never by its German sentence.
const FINDINGS = {
  einrichtung: () => ["Die Einrichtung ist noch nicht fertig"],
  ordner: () => ["Mit einem Ordner stimmt etwas nicht", "Ansehen", "laeuft"],
  eingang: () => ["Im Eingang ist etwas liegen geblieben", "Ansehen", "laeuft"],
  platz: () => ["Der Speicherplatz wird knapp", "Ansehen", "laeuft"],
  sicherung: () => [page.info.backup ? `Letzte Sicherung ${daysAgo(page.info.backup)}` : "Noch keine Sicherung",
    "Jetzt sichern", "sicherung"],
  startseite: () => ["Auf der Startseite gab es Fehler", "Ansehen", "laeuft"],
  modelle: () => ["Ein Sprachmodell fehlt", "Ansehen", "laeuft"],
  docker: () => ["Docker Desktop läuft nicht"],
  archiv: () => ["Das Archiv antwortet nicht", "Ansehen", "laeuft"], // seen by this page, not by a check
  dienste: () => ["Ein Dienst läuft nicht", "Ansehen", "laeuft"],
  pruefen: () => ["Das Archiv braucht einen Blick", "Ansehen", "laeuft"],
};

function findings() {
  const bad = page.info.checks.lines.filter((line) => !line.ok).map((line) => line.check);
  if (!page.archive && !bad.includes("docker")) bad.unshift("archiv");
  return [...new Set(bad)];
}

function renderState() {
  const { checks } = page.info;
  const items = findings().map((name) => {
    const [text, link, target] = (FINDINGS[name] || (() => ["Etwas stimmt nicht", "Ansehen", "laeuft"]))();
    const button = link && make("button", { type: "button", className: "link", textContent: link, onclick: () => go(target) });
    return make("li", { className: "bad" }, icon("warn"), make("span", {}, text, button));
  });
  const calm = (name, text) => items.push(make("li", {}, icon(name), text));
  const reading = page.numbers && !isOff() ? page.numbers.reading : 0;
  if (reading) calm("clock", reading === 1 ? "Ein Beleg wird gelesen" : `${reading} Belege werden gelesen`);
  const fine = (name) => checks.lines.some((line) => line.check === name) && !findings().includes(name);
  if (!checks.time) calm("clock", "Wird gerade geprüft");
  else if (findings().includes("docker")) {
    if (fine("ordner") && fine("platz")) calm("ok", "Ordner und Laufwerke in Ordnung");
  } else calm("ok", findings().length ? "Alles andere läuft" : "Alles läuft");
  $("state").replaceChildren(...items);
}

function renderChecks() {
  const { checks, backup } = page.info;
  $("last-backup").textContent = backup ? `Zuletzt ${daysAgo(backup)}` : "Noch keine Sicherung";
  $("checked").textContent = checks.running ? "Wird gerade geprüft." : checks.time ? `Zuletzt geprüft um ${clock(checks.time)} Uhr.` : "";
  $("checks").replaceChildren(
    ...checks.lines.map((line) => make("li", { className: line.ok ? "" : "bad" }, icon(line.ok ? "ok" : "warn"),
      make("span", {}, line.text))),
  );
}

async function loadState(check) {
  if (check) page.checked = Date.now();
  page.info = await api(check ? "POST" : "GET", "/api/stand");
  document.title = page.info.name;
  $("name").textContent = page.info.name;
  $("chat").href = page.info.chat;
  $("archive").href = page.info.archive;
  renderState();
  renderChecks();
  renderExcel();
  renderStart();
  if (page.info.checks.running) setTimeout(() => quiet(loadState(false)), 1000);
}

// start: headline and numbers ---------------------------------------------------

function isOff() {
  return ["docker", "archiv"].find((name) => findings().includes(name)) || "";
}

function headline() {
  const off = isOff();
  if (off) return off === "docker" ? "Docker Desktop läuft nicht" : "Das Archiv antwortet nicht";
  if (!page.documents) return $("headline").textContent;
  const open = page.documents.length;
  if (open) {
    const those = open === 1 ? "Ein Beleg braucht" : `${open} Belege brauchen`;
    const left = open === 1 ? "Noch ein Beleg braucht" : `Noch ${open} Belege brauchen`;
    return page.decided ? `${left} einen Blick` : `${those} einen Blick von Ihnen`;
  }
  if (!page.numbers) return $("headline").textContent;
  const { counted, year, documents } = page.numbers;
  if (!documents) return "Hier ist noch kein Beleg";
  return `Alles erledigt, ${counted === 1 ? "ein Beleg zählt" : `${counted || "noch keine"} Belege zählen`} für ${year}`;
}

function renderStart() {
  const off = isOff();
  const ready = !off && page.documents !== null;
  const open = ready ? page.documents.length : 0;
  $("headline").textContent = headline();
  $("count").textContent = open;
  $("count").hidden = !open;
  $("off").hidden = !off;
  $("off").firstElementChild.textContent = off === "docker"
    ? "Belege und Zahlen sind erst wieder da, wenn Docker läuft. Es ist nichts verloren."
    : "Vielleicht startet es gerade noch, das dauert einige Minuten. Belege und Zahlen kommen dann von selbst. Es ist nichts verloren.";
  $("desk").hidden = !open;
  $("drop").hidden = !ready || open > 0;
  for (const id of ["table", "strips", "year"]) $(id).hidden = Boolean(off) || !page.numbers;
  $("add").hidden = !ready;
  if (off) $("done").hidden = true;
}

function mark(ids, place) {
  if (!ids || !ids.length) return null;
  return make("button", {
    type: "button", className: "tag", textContent: `${ids.length} offen`, "aria-label": `${ids.length} offen: ${place}`,
    onclick: () => choose(ids),
  });
}

function excelYear() {
  // Without the archive the last workbook still opens.
  return page.numbers ? page.numbers.year : Math.max(...Object.keys(page.info ? page.info.reports : {}));
}

function renderExcel() {
  const [label, time] = $("excel").querySelectorAll("span, small");
  const year = excelYear();
  const written = page.info && page.info.reports[year];
  const today = written && new Date(written).toDateString() === new Date().toDateString();
  const day = { day: "2-digit", month: "2-digit" };
  label.textContent = year > 0 ? `Excel ${year}` : "Excel";
  time.textContent = !written ? "" : today ? clock(written) : new Date(written).toLocaleDateString("de-DE", day);
}

function renderNumbers() {
  const { year, years, columns, properties, total, purchase, outside, elsewhere } = page.numbers;
  $("year").replaceChildren(...years.map((y) => make("option", { value: y, textContent: `Steuerjahr ${y}` })));
  $("year").value = year;
  renderExcel();

  const table = $("table").firstElementChild;
  const cell = (text, ...before) => make("td", { className: "n" }, ...before, text);
  const head = (text, className) => make("th", { scope: "col", className }, text);
  table.style.minWidth = `${Math.max(920, 150 + 128 * (columns.length + 1))}px`;
  table.tHead.replaceChildren(
    make("tr", {}, head("Immobilie", ""), ...columns.map((c) => head(c.short, "n")), head("Überschuss", "n")),
  );
  table.tBodies[0].replaceChildren(...properties.map((row) => {
    const name = row.property || "Noch ohne Immobilie";
    const sum = cell(euro(row.surplus));
    sum.classList.add("e");
    return make("tr", { className: row.property ? "" : "loose" }, make("th", { scope: "row" }, name),
      ...columns.map((c) => cell(euro(row.amounts[c.name]), mark(row.open[c.name], `${name}, ${c.short}`))), sum);
  }));
  table.tFoot.replaceChildren(make("tr", {}, make("th", { scope: "row" }, "Alle Immobilien"),
    ...columns.map((c) => cell(euro(total.amounts[c.name]))), cell(`${euro(total.surplus)} €`)));
  $("table").hidden = !properties.length;

  const strip = (title, items, place) => items.length
    ? make("section", { className: "more" }, make("h2", {}, title), ...items.map((item) => make("span", {}, `${item.name || "Noch ohne Immobilie"} `,
      mark(item.open, place(item)), make("b", {}, `${euro(item.amount)} €`))))
    : null;
  const several = elsewhere.length > 1;
  const rest = elsewhere.length
    ? make("p", { className: "rest" },
      make("button", { type: "button", className: "link", onclick: () => choose(elsewhere) }, make("b", {}, String(elsewhere.length)),
        several ? " weitere offene Belege" : " weiterer offener Beleg"),
      several ? " gehören in ein anderes Jahr oder haben noch keine Kategorie." : " gehört in ein anderes Jahr oder hat noch keine Kategorie.")
    : null;
  $("strips").replaceChildren(...[
    strip("Anschaffung, nicht im Überschuss", purchase, (item) => `${item.name || "Noch ohne Immobilie"}, Anschaffung`),
    strip("Außerhalb der Vermietung", outside, (item) => item.name),
    rest,
  ].filter(Boolean));
}

async function loadNumbers() {
  const change = page.change;
  const year = localStorage.getItem("jahr");
  const numbers = await api("GET", `/api/zahlen${year ? `?jahr=${year}` : ""}`);
  if (change !== page.change) return;
  page.numbers = numbers;
  renderNumbers();
  if (!page.info) return;
  renderState();
  renderStart();
}

async function refresh() {
  // Numbers and documents as they are now. The form keeps what is in it.
  page.loaded = Date.now();
  try {
    await Promise.all([loadNumbers(), loadDocuments()]);
    if (!page.archive) quiet(loadState(true)); // it answers again, so the last checks are old
    page.archive = true;
  } catch (error) {
    if (error.status === undefined) throw error;
    if (error.status === 503) page.archive = false;
    else if (error.status && error.status !== 401) say(error.message, "warn");
  }
  if (page.info) {
    renderState();
    renderStart();
  }
}

// start: the desk ---------------------------------------------------------------

const NAMES = ["gross", "category", "property", "year", "type", "net", "vat", "number"];

function choose(ids) {
  // From a mark in the table: the first document of that place.
  const found = page.documents.find((d) => ids.includes(d.id));
  if (!found) {
    refresh();
    return;
  }
  openDocument(found);
  $("desk").scrollIntoView({ block: "nearest" });
  $("form").gross.focus();
}

function typed() {
  return Object.fromEntries(NAMES.map((name) => [name, $("form")[name].value]));
}

function keepDraft() {
  if (!page.current) return;
  const now = typed();
  const { id, values } = page.current;
  if (NAMES.some((name) => now[name] !== values[name])) page.drafts.set(id, { document: page.current, values: now });
  else page.drafts.delete(id);
}

function fill(select, names, value, empty) {
  const options = names.map((name) => make("option", { value: name, textContent: name }));
  if (value && !names.includes(value)) options.unshift(make("option", { value, textContent: value }));
  if (empty) options.unshift(make("option", { value: "", textContent: empty }));
  select.replaceChildren(...options);
  select.value = value;
}

function fillChoices(values) {
  const form = $("form");
  fill(form.category, page.choices.categories.map((c) => c.name), values.category, values.category ? "" : "Bitte wählen");
  fill(form.property, page.choices.properties, values.property, "Ohne Immobilie");
  fill(form.type, page.choices.types, values.type, values.type ? "" : "Unbekannt");
}

function openDocument(document) {
  // A click on the one that is open already must not bring back its old values.
  if (!page.current || page.current.id !== document.id) select(document);
}

function select(document) {
  if (page.current && page.current.id !== document.id) keepDraft();
  const draft = page.drafts.get(document.id);
  page.current = draft ? draft.document : document;
  const values = draft ? draft.values : document.values;
  const form = $("form");
  $("reason").textContent = document.reason;
  fillChoices(values);
  for (const name of NAMES) form[name].value = values[name];
  $("link").href = document.link;
  showProblems(form, {});
  checkParts();
  renderList();
  showPicture(document);
}

function label(document) {
  const { category, property } = document.values;
  const about = page.choices.categories.find((c) => c.name === category);
  const parts = [document.title];
  if (property) parts.push(property);
  else if (!category) parts.push("ohne Kategorie");
  else parts.push(about && about.rental ? "noch ohne Immobilie" : category);
  if (page.numbers && document.year !== page.numbers.year) parts.push(`Steuerjahr ${document.year}`);
  return parts.join(", ");
}

function renderList() {
  $("list").replaceChildren(...page.documents.map((document) => {
    const item = make("li", {}, make("button", { type: "button", onclick: () => openDocument(document) },
      make("b", {}, document.sender || "Absender unbekannt"),
      make("b", { className: "n" }, document.values.gross || "ohne Betrag"), make("small", {}, label(document))));
    if (page.current && page.current.id === document.id) item.setAttribute("aria-current", "true");
    return item;
  }));
}

async function loadDocuments() {
  const change = page.change;
  const answer = await api("GET", "/api/belege/offen");
  if (change !== page.change) return; // asked before the last decision
  page.choices = answer;
  takeDocuments(answer.documents);
  if (page.info) renderStart(); // the numbers of a large archive take longer, the list does not wait for them
}

function takeDocuments(documents) {
  const fresh = new Map(documents.map((d) => [d.id, d]));
  const kept = (page.documents || []).filter((d) => fresh.has(d.id)).map((d) => fresh.get(d.id));
  for (const d of kept) fresh.delete(d.id);
  page.documents = [...kept, ...fresh.values()];
  for (const id of page.drafts.keys()) if (!page.documents.some((d) => d.id === id)) page.drafts.delete(id);
  const still = page.current && page.documents.some((d) => d.id === page.current.id);
  if (still) {
    // The form stays as it is. Only the choices may have grown, for example by a new property.
    fillChoices(typed());
    renderList();
  } else {
    page.current = null;
    renderList();
    if (page.documents.length) select(page.documents[0]);
  }
}

async function showPicture(document) {
  if (page.picture && page.picture.id === document.id) return;
  if (page.picture) URL.revokeObjectURL(page.picture.address);
  page.picture = { id: document.id, address: "" };
  const mine = page.picture;
  const name = `Beleg von ${document.sender || "unbekannt"}`;
  const parts = [];
  const load = async (more = "") => (await api("GET", `/api/belege/${document.id}/bild${more}`)).blob();
  $("paper").replaceChildren();
  try {
    const picture = await load().catch((error) => {
      if (error.status !== 415) throw error;
      parts.push(make("p", {}, "Für diese Datei gibt es hier nur ein kleines Bild. ",
        make("a", { className: "link", href: document.link, target: "_blank", rel: "noopener" }, "Im Archiv öffnen")));
      return load("?klein=1");
    });
    const isPdf = picture.type === "application/pdf";
    // The frame gets the shape of the first page, otherwise the dark desk of the PDF viewer shows beside it.
    const shape = isPdf && (await load("?klein=1").then(createImageBitmap).catch(() => null));
    if (mine !== page.picture) return;
    mine.address = URL.createObjectURL(picture);
    const address = `${mine.address}${isPdf ? "#toolbar=0&navpanes=0&view=FitH" : ""}`;
    const sheet = isPdf
      ? make("div", { className: "pic sheet" }, make("iframe", { title: name, src: address }))
      : make("img", { className: "pic", alt: name, src: address });
    if (shape) sheet.style.aspectRatio = `${shape.width} / ${shape.height}`;
    parts.push(sheet);
  } catch (error) {
    if (mine !== page.picture) return;
    mine.id = null; // the next look tries again
    parts.push(make("p", {}, `Der Beleg lässt sich gerade nicht anzeigen. ${error.message}`));
  }
  $("paper").replaceChildren(...parts);
}

function showProblems(form, fields) {
  // What is wrong stands below its field and is read out with it.
  const known = [...form.elements].filter((field) => field.name && field.nextElementSibling);
  for (const field of known) {
    const { name } = field;
    const text = field.nextElementSibling;
    text.id = `${form.id}-${name}`;
    text.textContent = fields[name] || "";
    text.hidden = !fields[name];
    if (fields[name]) {
      field.setAttribute("aria-invalid", "true");
      field.setAttribute("aria-describedby", text.id);
    } else {
      field.removeAttribute("aria-invalid");
      field.removeAttribute("aria-describedby");
    }
  }
  const first = known.find((field) => fields[field.name]);
  if (!first) return;
  if ($("more").contains(first)) $("more").open = true;
  first.focus();
}

function checkParts() {
  // Only a hint, because some invoices are wrong themselves.
  const cents = (name) => {
    const match = /^(-?)(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?$/.exec($("form")[name].value.replace(/\s|€/g, ""));
    return match && Number(`${match[1]}${match[2].replaceAll(".", "")}${(match[3] || "").padEnd(2, "0")}`);
  };
  const [gross, net, vat] = ["gross", "net", "vat"].map(cents);
  $("parts").hidden = [gross, net, vat].includes(null) || Math.abs(Math.abs(net) + Math.abs(vat) - Math.abs(gross)) <= 2;
}

function say(text, kind, undo = null) {
  const line = $("verwaltung").hidden ? $("done") : $("note");
  line.className = `done ${kind === "warn" ? "warn" : ""}`;
  line.querySelector("use").setAttribute("href", kind === "warn" ? "#i-warn" : "#i-ok");
  line.querySelector("span").textContent = text;
  page.undo = undo;
  $("undo").hidden = !undo;
  line.hidden = false;
  line.scrollIntoView({ block: "nearest" });
}

function busy(on) {
  for (const button of $("form").querySelectorAll("button")) button.disabled = on;
  $("undo").disabled = on;
}

async function decide(status) {
  const { id, values } = page.current;
  const place = page.documents.findIndex((d) => d.id === id);
  busy(true);
  try {
    const answer = await api("POST", `/api/belege/${id}`, { status, seen: values, values: { ...typed(), status } });
    const document = page.documents[place];
    const year = page.numbers && answer.year !== page.numbers.year && status === "von Hand geprüft" ? ` Er zählt für ${answer.year}.` : "";
    remove(id);
    page.decided += 1;
    say(answer.message + year, "ok", { ...answer.undo, id, document, place });
    if (page.documents.length) {
      select(page.documents[Math.min(place, page.documents.length - 1)]);
      $("form").gross.focus();
    } else $("headline").focus();
  } catch (error) {
    if (error.status === undefined) throw error;
    if (error.status === 422) showProblems($("form"), error.data.fields);
    else if (error.status === 409 && "document" in error.data) {
      page.change += 1;
      takeBack(id, error.data.document);
      say(error.message, "warn");
    } else say(error.message, "warn");
  } finally {
    busy(false);
  }
  renderStart();
  refresh();
}

function remove(id) {
  page.change += 1;
  page.drafts.delete(id);
  page.documents = page.documents.filter((d) => d.id !== id);
  page.current = null;
  renderList();
}

function takeBack(id, document) {
  // Somebody else has changed the document: show it as it is now, or go on if it is no longer open.
  if (document && document.values.status === "prüfen") {
    page.drafts.delete(id);
    page.documents = page.documents.map((d) => (d.id === id ? document : d));
    page.current = null;
    select(document);
  } else {
    remove(id);
    if (page.documents.length) select(page.documents[0]);
  }
}

async function undo() {
  const { id, document, place, seen, status, values } = page.undo;
  busy(true);
  try {
    const answer = await api("POST", `/api/belege/${id}`, { status, seen, values });
    page.change += 1;
    page.decided -= 1;
    page.documents = page.documents.filter((d) => d.id !== id);
    page.documents.splice(place, 0, document);
    say(answer.message, "ok");
    select(document);
    $("form").gross.focus();
  } catch (error) {
    say(error.message, "warn");
  } finally {
    busy(false);
  }
  renderStart();
  refresh();
}

// new documents -----------------------------------------------------------------

function renderFiles() {
  $("files").hidden = !page.files.length;
  $("files").firstElementChild.replaceChildren(...page.files.map((file) => make("li", { className: file.ok === false ? "bad" : "" },
    icon(file.ok === undefined ? "clock" : file.ok ? "ok" : "warn"), make("b", {}, file.name), make("span", {}, file.text))));
}

async function addFiles(files, folders = []) {
  location.hash = "#start";
  const entries = files.map((file) => ({ name: file.name, text: "wird übertragen", file }));
  page.files.push(...entries);
  renderFiles();
  for (const entry of entries) {
    try {
      if (folders.includes(entry.name)) throw new Error("Einen Ordner bitte unter Verwaltung einlesen.");
      if (entry.file.size > page.info.max_upload) throw new Error("Die Datei ist zu groß, möglich sind 200 MB.");
      const answer = await api("POST", `/api/belege?name=${encodeURIComponent(entry.name)}`, entry.file);
      entry.text = "wird ins Archiv aufgenommen";
      follow(entry, answer.task);
    } catch (error) {
      entry.ok = false;
      entry.text = error.message;
    }
    delete entry.file;
    renderFiles();
  }
}

async function follow(entry, task) {
  // A long scan takes the archive minutes, so no request waits for it.
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 2000));
    try {
      const answer = await api("GET", `/api/belege/aufnahme/${task}`);
      if (!answer.done) continue;
      entry.ok = answer.ok;
      entry.text = answer.text;
      break;
    } catch (error) {
      if (!error.status || error.status === 503) continue;
      entry.ok = false;
      entry.text = error.message;
      break;
    }
  }
  renderFiles();
  refresh();
}

function watchForFiles() {
  const hasFiles = (event) => event.dataTransfer && [...event.dataTransfer.types].includes("Files");
  addEventListener("dragover", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault(); // otherwise the browser opens the file instead of this page
    document.body.classList.add("dropping");
  });
  addEventListener("dragleave", (event) => {
    if (!event.relatedTarget) document.body.classList.remove("dropping");
  });
  addEventListener("drop", (event) => {
    document.body.classList.remove("dropping");
    if (!hasFiles(event)) return;
    event.preventDefault();
    if (isOff()) return;
    // A folder can be dropped too, but the browser cannot send it.
    const dropped = [...event.dataTransfer.items].map((item) => item.webkitGetAsEntry && item.webkitGetAsEntry());
    const folders = dropped.filter((entry) => entry && entry.isDirectory).map((entry) => entry.name);
    addFiles([...event.dataTransfer.files], folders);
  });
  $("add").onclick = $("choose").onclick = () => $("chosen").click();
  $("chosen").onchange = () => {
    addFiles([...$("chosen").files]);
    $("chosen").value = "";
  };
  $("files").lastElementChild.onclick = () => {
    page.files = page.files.filter((file) => file.ok === undefined);
    renderFiles();
  };
}

async function open(what, year) {
  try {
    await api("POST", "/api/oeffnen", { what, year });
  } catch (error) {
    say(error.message, "warn");
  }
}

// Verwaltung: tasks -------------------------------------------------------------

const JOBS = {
  sichern: {
    name: "die Sicherung", running: "Die Sicherung läuft",
    ok: "Die Sicherung ist fertig.", failed: "Die Sicherung hat nicht geklappt.",
  },
  vorschau: {
    name: "die Vorschau", running: "Der Ordner wird durchgesehen",
    failed: "Das hat nicht geklappt.",
  },
  import: {
    name: "das Einlesen", running: "Der Ordner wird durchgesehen",
    failed: "Nicht alles wurde übernommen.",
  },
  nochmal: {
    name: "die Prüfung", running: "Die offenen Belege werden noch einmal geprüft",
    ok: "Die offenen Belege sind noch einmal geprüft.", failed: "Die Prüfung hat nicht geklappt.",
  },
  uebernehmen: {
    name: "das Übernehmen",
    running: "Gespeichert. Die neuen Angaben werden übernommen, das dauert etwa zwei Minuten.",
    ok: "Gespeichert und übernommen. Die offenen Belege sind noch einmal geprüft.",
    failed: "Gespeichert, aber noch nicht überall übernommen.",
  },
};
const COUNT = /^(\d+) von (\d+) Dateien$/;

function whatToShow(name, job) {
  // Title, text, progress and buttons for one task, from what the program has written.
  const texts = JOBS[name];
  // Here a button does what the program says about its command.
  const lines = job.lines.map((line) => line.replace(/[^.?!]*Befehl[^.]*\./, "").trim())
    .filter((line) => line && !line.startsWith("=="));
  const at = lines.findLastIndex((line) => COUNT.test(line));
  const count = at < 0 ? null : COUNT.exec(lines[at]).slice(1).map(Number);
  const counted = count && `${count[0].toLocaleString("de-DE")} von ${count[1].toLocaleString("de-DE")} Dateien`;
  const again = { text: "Weiter einlesen", run: () => startJob("import", job.folder) };

  if (job.running) {
    if (name !== "import") return { title: texts.running };
    return { title: counted ? `${counted} übernommen` : texts.running, count, buttons: [{ text: "Anhalten", run: stopJob }] };
  }
  if (job.stopped) {
    return { title: counted ? `Angehalten bei ${counted}` : "Angehalten", text: "Später geht es dort weiter.", buttons: [again] };
  }
  if (name === "vorschau" && job.ok) {
    const end = lines.findIndex((line) => line.startsWith("Die vollständige Liste"));
    const some = !/^Gefunden: 0 /.test(lines[0]);
    const buttons = [{ text: "Liste ansehen", run: () => open("importliste") }];
    if (some) buttons.unshift({ text: "Einlesen", run: () => startJob("import", job.folder), first: true });
    return { title: lines[0], text: lines.slice(1, end).join("\n"), buttons };
  }
  if (name === "import") {
    const [title, ...text] = lines.slice(at + 1);
    const buttons = [];
    if (text.some((line) => line.includes("Sie stehen in"))) buttons.push({ text: "Liste ansehen", run: () => open("importfehler") });
    else if (!job.ok || text.some((line) => line.includes("verarbeitet das Archiv noch"))) buttons.push(again);
    return { title: count ? title : texts.failed, text: (count ? text : lines.slice(-2)).join("\n"), buttons, bad: !job.ok && !count };
  }
  if (job.ok) return { title: texts.ok, text: name === "nochmal" ? lines.at(-1) : "" };
  const buttons = name === "uebernehmen" ? [{ text: "Noch einmal", run: () => startJob(name) }] : [];
  return { title: texts.failed, text: lines.slice(-3).join("\n"), buttons, bad: true };
}

function renderJobs() {
  const { current, waiting, jobs } = page.jobs;
  const wait = current ? `Wartet, bis ${JOBS[current].name} fertig ist.` : "";
  for (const button of document.querySelectorAll("[data-start], #folder button")) button.disabled = Boolean(current);
  for (const text of document.querySelectorAll("[data-wait]")) text.textContent = current === text.dataset.wait ? "" : wait;
  for (const box of document.querySelectorAll("[data-job]")) {
    const name = box.dataset.job;
    const job = jobs[name];
    // Preview and import belong to one folder: only the later one is shown.
    const other = { vorschau: jobs.import, import: jobs.vorschau }[name];
    const shown = name === "uebernehmen" && waiting
      ? { title: `Gespeichert. Die neuen Angaben werden übernommen, sobald ${JOBS[current].name} fertig ist.` }
      : job && !(other && other.started > job.started) ? whatToShow(name, job) : null;
    box.hidden = !shown;
    const state = JSON.stringify([shown, Boolean(current)]);
    if (!shown || box.dataset.shown === state) continue;
    box.dataset.shown = state; // a button that is replaced every second cannot be clicked
    const { title, text, count, buttons = [], bad } = shown;
    box.replaceChildren(
      make("div", {}, make("b", { className: bad ? "bad" : "" }, title), text ? make("p", {}, text) : null,
        count && make("progress", { max: count[1], value: count[0], "aria-label": title })),
      ...buttons.map((b) => make("button", {
        type: "button", className: b.first ? "pri" : "sec", textContent: b.text, onclick: b.run, disabled: Boolean(current) && b.run !== stopJob,
      })),
    );
  }
}

function takeJobs(answer) {
  const before = page.jobs && page.jobs.current;
  page.jobs = answer;
  renderJobs();
  if (before && before !== answer.current) {
    // Sums, documents, checks and choices may all be different now.
    refresh();
    quiet(loadState(true));
    if (before === "uebernehmen") quiet(loadPlaces());
  }
}

async function watchJobs() {
  clearTimeout(page.timer);
  await quiet(api("GET", "/api/auftrag").then(takeJobs));
  if (page.jobs && page.jobs.current) page.timer = setTimeout(watchJobs, 1000);
}

async function startJob(name, folder = "") {
  $("note").hidden = true;
  try {
    takeJobs(await api("POST", "/api/auftrag", { name, folder }));
  } catch (error) {
    say(error.message, "warn");
  }
  watchJobs();
}

async function stopJob() {
  try {
    await api("POST", "/api/auftrag/anhalten", {});
  } catch (error) {
    say(error.message, "warn");
  }
  watchJobs();
}

// Verwaltung: properties and mailboxes --------------------------------------------

function row(title, text, button, run) {
  return make("li", {}, make("span", {}, make("b", {}, title), make("small", {}, text)),
    make("button", { type: "button", className: "sec", textContent: button, "aria-label": `${button}: ${title}`, onclick: run }));
}

async function loadPlaces() {
  showPlaces((await api("GET", "/api/immobilien")).properties);
}

function showPlaces(properties) {
  $("places").replaceChildren(...properties.map((p) => {
    const numbers = p.numbers === 1 ? "1 Nummer" : `${p.numbers || "noch keine"} Nummern`;
    const about = [...p.addresses.filter((address) => address !== p.name), p.place, numbers];
    return row(p.name, about.filter(Boolean).join(", "), "Nummer ergänzen", () => openPlace(p));
  }));
}

function openForm(form, title, isOpen = true) {
  form.hidden = !isOpen;
  $(`new-${form.id}`).hidden = isOpen;
  form.reset();
  showProblems(form, {});
  form.querySelector("h3").textContent = title;
}

function openPlace(place) {
  const form = $("place");
  page.place = place;
  page.confirm = false;
  openForm(form, place ? `Ergänzen: ${place.name}` : "Neue Immobilie");
  for (const label of form.querySelectorAll("[data-new]")) label.hidden = Boolean(place);
  form.elements.addresses.previousElementSibling.textContent = place ? "Weitere Anschrift" : "Straße und Hausnummer";
  form.elements[place ? "numbers" : "name"].focus();
}

async function send(form, path, data) {
  // The answer, or null after showing what is wrong.
  const button = form.querySelector(".pri");
  button.disabled = true;
  $("note").hidden = true;
  try {
    const answer = await api("POST", path, { ...Object.fromEntries(new FormData(form)), ...data });
    openForm(form, "", false);
    return answer;
  } catch (error) {
    if (error.status === undefined) throw error;
    const fields = (error.data && error.data.fields) || {};
    showProblems(form, fields);
    page.confirm = Boolean(error.data && error.data.confirm);
    if (!Object.keys(fields).length) say(error.message, "warn");
    return null;
  } finally {
    button.disabled = false;
  }
}

async function savePlace(event) {
  event.preventDefault();
  const old = page.place ? { name: page.place.name, existing: true } : {};
  const answer = await send($("place"), "/api/immobilien", { ...old, confirmed: page.confirm });
  if (!answer) return;
  showPlaces(answer.properties);
  watchJobs();
}

async function loadBoxes() {
  const text = $("no-boxes");
  try {
    page.boxes = await api("GET", "/api/postfaecher");
  } catch (error) {
    if (error.status === undefined) throw error;
    text.textContent = error.status === 503 ? "Die Liste ist wieder da, wenn das Archiv läuft." : error.message;
    return;
  }
  const { accounts, providers } = page.boxes;
  text.textContent = "Noch ist kein Postfach verbunden.";
  text.hidden = accounts.length > 0;
  $("boxes").replaceChildren(...accounts.map((box) => row(box.address,
    providers.some((p) => p.name === box.provider && !p.own_server) ? box.provider : box.host, "Passwort erneuern", () => openBox(box))));
  $("new-box").hidden = !$("box").hidden;
  fill($("box").elements.provider, providers.map((p) => p.name), providers[0].name, "");
}

function openBox(box) {
  const form = $("box");
  openForm(form, box ? `Neues Passwort: ${box.address}` : "Neues Postfach");
  $("box-result").hidden = true;
  for (const name of ["provider", "address", "host", "port", "user"]) if (box) form.elements[name].value = box[name];
  form.elements.address.readOnly = Boolean(box);
  showProvider();
  form.elements[box ? "password" : "provider"].focus();
}

function showProvider() {
  const form = $("box");
  const provider = page.boxes.providers.find((p) => p.name === form.elements.provider.value);
  form.querySelector(".why").textContent = provider.guide;
  for (const label of form.querySelectorAll("[data-own]")) label.hidden = !provider.own_server;
}

async function saveBox(event) {
  event.preventDefault();
  const form = $("box");
  const result = $("box-result");
  result.hidden = false;
  result.replaceChildren(make("b", {}, "Die Verbindung wird geprüft."));
  const sending = send(form, "/api/postfaecher", {});
  form.elements.password.value = ""; // it is needed once and must not stay on the screen's page
  const answer = await sending;
  result.hidden = !answer;
  if (!answer) return;
  result.replaceChildren(make("b", {}, answer.message));
  loadBoxes();
}

function prepareForms() {
  $("new-place").onclick = () => openPlace(null);
  $("new-box").onclick = () => openBox(null);
  $("place").addEventListener("submit", savePlace);
  $("place").addEventListener("input", () => { page.confirm = false; });
  $("box").addEventListener("submit", saveBox);
  $("box").elements.provider.onchange = showProvider;
  for (const form of [$("place"), $("box")]) form.querySelector(".row2 .sec").onclick = () => openForm(form, "", false);
  $("folder").addEventListener("submit", (event) => {
    event.preventDefault();
    const folder = $("folder").elements.folder.value.trim();
    if (folder || page.info.import_dirs) startJob("vorschau", folder);
    else $("folder").elements.folder.focus();
  });
  for (const button of document.querySelectorAll("[data-start]")) button.onclick = () => startJob(button.dataset.start);
}

// views -------------------------------------------------------------------------

function showKeyPage() {
  $("app").hidden = true;
  $("key").hidden = false;
}

function show() {
  const name = location.hash.slice(1);
  const view = VIEWS.includes(name) ? name : "start";
  for (const id of VIEWS) $(id).hidden = id !== view;
  for (const link of document.querySelectorAll("[data-view]")) {
    if (link.dataset.view === view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  $("note").hidden = true;
  if (view === "verwaltung") {
    quiet(loadPlaces());
    if (!page.boxes) loadBoxes(); // needs a login to the archive, which allows only a few in a minute
  }
}

function go(section) {
  // A part of Verwaltung, from a link in the side bar.
  location.hash = "#verwaltung";
  show();
  $(section).scrollIntoView();
}

function start() {
  takeKey();
  if (!page.key) {
    showKeyPage();
    return;
  }
  $("app").hidden = false;
  show();
  watchForFiles();
  prepareForms();
  $("form").addEventListener("submit", (event) => {
    event.preventDefault();
    decide("von Hand geprüft");
  });
  $("form").addEventListener("input", checkParts);
  $("file").onclick = () => decide("nur abgelegt");
  $("undo").onclick = undo;
  $("zoom").onclick = () => {
    const wide = $("desk").classList.toggle("wide");
    $("zoom").textContent = wide ? "Liste zeigen" : "Groß ansehen";
    $("zoom").setAttribute("aria-pressed", wide);
  };
  $("year").onchange = () => {
    localStorage.setItem("jahr", $("year").value);
    loadNumbers().then(renderList).catch((error) => say(error.message, "warn"));
  };
  $("excel").onclick = () => (excelYear() > 0 ? open("bericht", excelYear()) : open("berichte"));
  $("again").onclick = () => {
    quiet(loadState(true));
    refresh();
  };
  for (const button of document.querySelectorAll("[data-open]")) button.onclick = () => open(button.dataset.open);
  addEventListener("hashchange", () => {
    show();
    scrollTo(0, 0);
  });
  quiet(loadState(true));
  refresh();
  watchJobs();
  const look = () => {
    if (document.hidden) return;
    const age = Date.now() - page.loaded;
    const waiting = page.numbers && page.numbers.reading;
    if (age > ((page.info && isOff()) ? 10_000 : waiting ? 60_000 : 300_000)) refresh();
  };
  setInterval(look, 5000);
  addEventListener("focus", () => {
    if (Date.now() - page.checked < 60_000) return;
    quiet(loadState(true));
    refresh();
    watchJobs();
  });
}

start();
