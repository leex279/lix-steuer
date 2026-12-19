"use strict";

// Names, titles and notes come from strangers. They enter the page as text only, never as markup.

const VIEWS = ["start", "verwaltung"];
const page = {
  key: null,
  started: null, // start time of the server: a new one means that the program was renewed
  info: null, // answer of /api/stand
  checked: 0, // when the checks were last asked for
  loaded: 0, // when numbers and documents were last asked for
  refreshing: false,
  stale: false, // whether something changed while numbers and documents were being asked for
  arrived: [], // finished since then, they fly to their place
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
  jobs: null, // answer of /api/auftrag
  timer: 0, // of the next look at the running task
  excel: null, // the overview that is written right now, to be opened afterwards
  places: null, // answer of /api/immobilien
  open: null, // what is being changed under Verwaltung: { list, title, node }, title is null for something new
  goal: null, // part of Verwaltung that was asked for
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
  durchgang: () => ["Beim letzten Durchgang hat etwas nicht geklappt", "Ansehen", "laeuft"],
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
  const { moving } = way.now;
  if (moving && !isOff()) calm("clock", several(moving, "Ein Beleg ist unterwegs", "Belege sind unterwegs"));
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

function renderVersion() {
  // Only a program from a setup file can renew itself, the others have no such part.
  const { version, update } = page.info;
  $("version").textContent = `Version ${version}`;
  $("programm").hidden = !update;
  $("newer").hidden = !update || !update.newer;
  if (!update) return;
  const { newer, running, failed, time } = update;
  const [title, note] = $("release").querySelectorAll("b, small");
  const [more, button] = $("release").querySelectorAll("a, button");
  $("newer").textContent = newer ? `Version ${newer.version} ist da` : "";
  $("release").className = newer ? "sug" : "";
  title.textContent = newer ? `Version ${newer.version} ist da` : `Version ${version}`;
  note.textContent = running ? "Es wird nachgesehen."
    : failed ? failed
    : newer ? `Sie haben Version ${version}. Das Fenster schließt sich und öffnet sich danach von selbst.`
    : time ? `Das ist die neueste. Nachgesehen ${daysAgo(time)} um ${clock(time)} Uhr.` : "";
  more.hidden = !newer;
  if (newer) more.href = newer.notes;
  button.textContent = newer ? "Jetzt aktualisieren" : "Nach neuer Version suchen";
  button.className = newer ? "pri" : "sec";
  button.disabled = running || Boolean(page.jobs && page.jobs.current);
  button.onclick = newer ? () => startJob("aktualisieren") : lookForVersion;
}

async function lookForVersion() {
  $("note").hidden = true;
  try {
    page.info = await api("POST", "/api/version");
  } catch (error) {
    say(error.message, "warn");
    return;
  }
  quiet(loadState(false));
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
  renderVersion();
  renderExcel();
  renderStart();
  if (page.info.checks.running || (page.info.update && page.info.update.running)) setTimeout(() => quiet(loadState(false)), 1000);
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
  const busy = way.now.moving + way.now.halted > 0;
  if (!documents) return busy ? "Die ersten Belege sind unterwegs" : "Hier ist noch kein Beleg";
  const count = counted === 1 ? "ein Beleg zählt" : `${counted || "noch keine"} Belege zählen`;
  return busy ? `${count[0].toUpperCase()}${count.slice(1)} für ${year}` : `Alles erledigt, ${count} für ${year}`;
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
  time.textContent = page.excel ? (page.excel.started ? "wird geschrieben" : "kommt gleich")
    : !written ? "" : today ? clock(written) : new Date(written).toLocaleDateString("de-DE", day);
}

async function openExcel() {
  // The overview appears by itself after every change. Who is faster gets it written now.
  const year = excelYear();
  if (!(year > 0)) {
    open("berichte");
    return;
  }
  if (page.excel) return;
  try {
    await api("POST", "/api/oeffnen", { what: "bericht", year });
  } catch (error) {
    if (error.status !== 404) {
      say(error.message, "warn");
      return;
    }
    page.excel = { year, asked: false, started: false };
    renderExcel();
    if (page.jobs && page.jobs.current) say(`Die Excel-Übersicht für ${year} kommt, sobald ${JOBS[page.jobs.current].name} fertig ist.`, "ok");
    writeExcel();
  }
}

async function writeExcel() {
  // Called with every news about the tasks: starts when nothing else runs, and opens the file when it is written.
  const wanted = page.excel;
  const { current, jobs } = page.jobs;
  if (!wanted || (current && current !== "excel")) return;
  if (current) {
    wanted.started = true;
    renderExcel();
  } else if (!wanted.started) {
    if (wanted.asked) return;
    wanted.asked = true;
    await startJob("excel");
    wanted.asked = false;
  } else {
    const { ok, lines } = jobs.excel;
    page.excel = null;
    renderExcel();
    if (ok || lines.at(-1) === "Es wurde keine Übersicht geschrieben.") open("bericht", wanted.year);
    else say(`Die Excel-Übersicht ließ sich nicht schreiben. ${lines.at(-1) || ""}`, "warn");
  }
}

function renderNumbers() {
  const { year, years, columns, properties, total, purchase, outside, elsewhere } = page.numbers;
  $("year").replaceChildren(...years.map((y) => make("option", { value: y, textContent: `Steuerjahr ${y}` })));
  $("year").value = year;
  renderExcel();

  const table = $("table").firstElementChild;
  const cell = (text, ...before) => make("td", { className: "n" }, ...before, text);
  const at = (node, property, category) => Object.assign(node.dataset, { property: property || "", category }) && node;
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
      ...columns.map((c) => at(cell(euro(row.amounts[c.name]), mark(row.open[c.name], `${name}, ${c.short}`)), row.property, c.name)), sum);
  }));
  table.tFoot.replaceChildren(make("tr", {}, make("th", { scope: "row" }, "Alle Immobilien"),
    ...columns.map((c) => cell(euro(total.amounts[c.name]))), cell(`${euro(total.surplus)} €`)));
  $("table").hidden = !properties.length;

  const strip = (title, items, place, goes) => items.length
    ? make("section", { className: "more" }, make("h2", {}, title), ...items.map((item) => make("span", {}, `${item.name || "Noch ohne Immobilie"} `,
      mark(item.open, place(item)), at(make("b", {}, `${euro(item.amount)} €`), ...goes(item)))))
    : null;
  const several = elsewhere.length > 1;
  const rest = elsewhere.length
    ? make("p", { className: "rest" },
      make("button", { type: "button", className: "link", onclick: () => choose(elsewhere) }, make("b", {}, String(elsewhere.length)),
        several ? " weitere offene Belege" : " weiterer offener Beleg"),
      several ? " gehören in ein anderes Jahr oder haben noch keine Kategorie." : " gehört in ein anderes Jahr oder hat noch keine Kategorie.")
    : null;
  $("strips").replaceChildren(...[
    strip("Anschaffung, nicht im Überschuss", purchase, (item) => `${item.name || "Noch ohne Immobilie"}, Anschaffung`,
      (item) => [item.name, "Vermietung Anschaffung"]),
    strip("Außerhalb der Vermietung", outside, (item) => item.name, (item) => ["", item.name]),
    rest,
  ].filter(Boolean));
}

async function loadNumbers(arrived = []) {
  const change = page.change;
  const year = localStorage.getItem("jahr");
  const numbers = await api("GET", `/api/zahlen${year ? `?jahr=${year}` : ""}`);
  if (change !== page.change || year !== localStorage.getItem("jahr")) return;
  page.numbers = numbers;
  for (const d of page.documents || []) write(listRow(d.id).querySelector("small"), label(d)); // names other years
  if (page.info) {
    renderState();
    renderStart();
  }
  const counted = arrived.filter((item) => item.goes.category && item.goes.year === numbers.year);
  await Promise.all(counted.slice(0, MOST_FLIGHTS).map((item) => fly(item, placeOf(item.goes))));
  renderNumbers(); // meanwhile there may be newer ones
  if (page.numbers.year === numbers.year) showGrowth(counted);
}

async function refresh(arrived = []) {
  // One after the other: the numbers of a large archive take some seconds, and documents can arrive faster than that.
  page.arrived.push(...arrived);
  page.stale = true;
  if (page.refreshing) return;
  page.refreshing = true;
  try {
    while (page.stale) {
      page.stale = false;
      await refreshOnce(page.arrived.splice(0));
    }
  } finally {
    page.refreshing = false;
  }
}

async function refreshOnce(arrived) {
  // Numbers and documents as they are now. The form keeps what is in it.
  page.loaded = Date.now();
  try {
    await Promise.all([loadNumbers(arrived), loadDocuments(arrived)]);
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

// start: documents on their way ---------------------------------------------------

// Icon, name, what is done there in a few words, and what happens there.
const STATIONS = {
  eingang: ["in", "Eingang", "Datei ist da", "Hier landet alles, was Sie hochladen oder in den Ordner Eingang legen, "
    + "und jede Rechnung aus Ihren Postfächern. Nach ein paar Sekunden holt das Archiv die Datei ab."],
  archiv: ["archive", "Archiv", "Text wird erkannt", "Das Archiv legt den Beleg sicher ab und macht aus Fotos und Scans lesbaren Text."],
  ki: ["eye", "KI liest", "Absender, Betrag, Art", "Das Sprachmodell auf diesem PC liest Absender, Datum, Betrag und Art "
    + "des Belegs. Es nimmt immer einen nach dem anderen."],
  pruefung: ["rule", "Prüfung", "Regeln und Immobilie", "Feste Regeln ohne KI: Passt der Betrag, gibt es den Beleg schon, "
    + "und zu welcher Immobilie gehört er?"],
  fertig: ["ok", "Fertig", "zählt mit oder wartet", "Der Beleg zählt in den Zahlen mit, ist nur abgelegt oder braucht kurz Ihren Blick."],
};
const SHORT = { archiv: "Text wird erkannt", ki: "liest gerade", pruefung: "prüft gerade" };
// What the person can do when something is stuck, by the word of the server.
const WAYS_OUT = {
  neustart: ["Neu starten", () => open("start")],
  eingang: ["Eingang öffnen", () => open("eingang")],
  schliessen: ["Schließen", (reason) => closeReason(reason)],
};
const SOON = "liegt im Eingang und wird gleich übernommen";
const MOST_SHEETS = 6; // at one station
const MOST_FLIGHTS = 5; // at the same moment

const way = {
  answer: null, // of /api/unterwegs
  now: null, // what is drawn: the answer, the files of this browser, without what was closed
  sending: [], // files this browser sends, until the server knows them
  closed: JSON.parse(localStorage.getItem("geschlossen") || "[]"), // failures the person has seen
  sheets: new Map(), // the drawn sheets, by key
  known: new Set(), // keys of the last answer
  moving: new Set(), // keys this page has shown at a station before "Fertig"
  landed: new Set(), // documents that were at "Fertig". They come back when somebody changes them, but count only once
  finished: new Set(), // what is already in list and numbers
  station: null, // the one whose documents are listed
  calm: false, // whether the page was hidden meanwhile
  turn: 0,
  timer: 0,
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const several = (n, one, many) => (n === 1 ? one : `${n} ${many}`);
const total = (reasons) => reasons.reduce((sum, reason) => sum + reason.count, 0);

function write(node, text) {
  if (node.textContent !== text) node.textContent = text; // the same text again would be read out again
}

function draw(box, state, parts) {
  // Only what has changed: a button that is replaced every two seconds cannot be clicked.
  const shown = JSON.stringify(state);
  if (box.dataset.shown === shown) return;
  box.dataset.shown = shown;
  box.replaceChildren(...parts().filter(Boolean));
}

async function watchWay() {
  clearTimeout(way.timer);
  if (document.hidden) return;
  const turn = ++way.turn;
  let answer = null;
  try {
    answer = await api("GET", "/api/unterwegs");
  } catch (error) {
    if (error.status === undefined) throw error;
    if (error.status === 401) return;
    if (!error.status) answer = way.answer; // the server is being renewed
  }
  if (turn !== way.turn) return;
  takeWay(answer);
  way.timer = setTimeout(watchWay, way.now.moving ? 2000 : 5000);
}

function takeWay(answer) {
  const items = answer ? answer.items : [];
  adopt(items);
  way.answer = answer;
  way.known = new Set(items.map((item) => item.key));
  const arrived = [];
  let news = false;
  for (const item of items) {
    if (item.station !== "fertig") {
      way.moving.add(item.key);
      continue;
    }
    const result = JSON.stringify([item.key, item.text, item.amount, item.goes]);
    news = news || !way.finished.has(result);
    way.finished.add(result);
    const moved = way.moving.delete(item.key);
    if (moved && !way.calm && !way.landed.has(item.document)) arrived.push(item);
    if (item.document) way.landed.add(item.document);
  }
  way.calm = false;
  renderWay();
  if (answer && !answer.archive) page.archive = false;
  if (page.info) {
    renderState();
    renderStart();
  }
  if (news || (answer && answer.archive && !page.archive)) refresh(arrived);
}

function adopt(items) {
  // A file from this browser becomes the document of the server, with the same sheet.
  for (const file of way.sending.filter((f) => f.sent)) {
    const item = items.find(({ key }) => !way.known.has(key) && key.slice(0, key.lastIndexOf("#")) === file.name);
    if (!item && Date.now() - file.sent < 10_000) continue;
    way.sending.splice(way.sending.indexOf(file), 1);
    if (!item) continue;
    way.known.add(item.key);
    way.moving.add(item.key);
    const sheet = way.sheets.get(file.key);
    way.sheets.delete(file.key);
    if (sheet) way.sheets.set(item.key, sheet);
  }
}

function onTheWay() {
  const answer = way.answer || { items: [], stations: {}, stuck: [] };
  const open = (id) => !way.closed.includes(id);
  const stuck = [];
  for (const reason of answer.stuck) {
    const left = reason.items && reason.items.filter(([id]) => open(id));
    if (!left) stuck.push(reason);
    else if (left.length) stuck.push({ ...reason, items: left, name: left[0][1], count: left.length });
  }
  for (const file of way.sending.filter((f) => f.state === "stuck")) {
    const same = stuck.find((reason) => reason.mine && reason.text === file.text);
    if (same) same.count += 1;
    else stuck.push({ mine: true, station: "eingang", text: file.text, action: "schliessen", name: file.name, count: 1 });
  }
  const at = Object.fromEntries(Object.keys(STATIONS).map((station) => [station, answer.stations[station] || 0]));
  at.eingang += way.sending.length;
  at.archiv -= answer.stuck.flatMap((reason) => reason.items || []).filter(([id]) => !open(id)).length;
  const halted = total(stuck);
  return {
    items: [...way.sending, ...answer.items.filter((item) => open(item.goes.task))],
    stuck, at, halted,
    moving: Object.values(at).reduce((sum, n) => sum + n) - at.fertig - halted,
  };
}

function closeReason(reason) {
  if (reason.mine) way.sending = way.sending.filter((file) => file.state !== "stuck" || file.text !== reason.text);
  else {
    way.closed = [...way.closed, ...reason.items.map(([id]) => id)].slice(-500);
    localStorage.setItem("geschlossen", JSON.stringify(way.closed));
  }
  renderWay();
  renderStart();
}

function prepareWay() {
  Object.entries(STATIONS).forEach(([station, [name, title]], place) => {
    const stop = make("button", {
      type: "button", className: "stop", id: `at-${station}`, "aria-expanded": "false", "aria-controls": "about",
      onclick: () => {
        way.station = way.station === station ? null : station;
        renderWay();
      },
    }, make("span", { className: "dot" }, icon(name)), make("b", {}, title), make("small"));
    stop.style.left = `${place * 20}%`;
    $("track").append(stop);
  });
  const narrow = matchMedia("(max-width: 860px)");
  narrow.onchange = renderWay;
  way.narrow = () => narrow.matches;
}

function renderWay() {
  way.now = onTheWay();
  const { items, stuck, at, halted, moving } = way.now;
  $("way").hidden = !items.length;
  const [title, side] = $("way").firstElementChild.children;
  write(title, halted ? several(halted, "Ein Beleg kommt nicht weiter", "Belege kommen nicht weiter")
    : moving ? several(moving, "Ein Beleg ist unterwegs", "Belege sind unterwegs") : "Alles ist durch");
  write(side, halted ? (moving ? "Alles andere läuft weiter." : "")
    : moving && at.fertig ? several(at.fertig, "Einer ist schon fertig", "sind schon fertig") : "");
  for (const node of $("track").querySelectorAll(".more-of")) node.remove();
  const drawn = new Set(Object.keys(STATIONS).flatMap(renderStation));
  for (const [key, sheet] of way.sheets) {
    if (drawn.has(key)) continue;
    way.sheets.delete(key);
    sheet.style.opacity = 0;
    setTimeout(() => sheet.remove(), 500);
  }
  draw($("halted"), stuck, () => stuck.map(stuckRow));
  $("halted").hidden = !stuck.length;
  $("now").hidden = way.station !== null;
  $("about").hidden = way.station === null;
  renderDoing();
  renderEnded();
  renderAbout();
}

function renderStation(station, place) {
  // The document at work stands in the middle, the queue as a pile on its left, stuck and finished ones on its right.
  const { items, stuck, at } = way.now;
  const here = (state) => items.filter((item) => item.station === station && item.state === state);
  const [work, wait, done] = ["work", "wait", "done"].map(here);
  const count = at[station];
  const bad = total(stuck.filter((reason) => reason.station === station));
  const queue = count - bad - work.length;
  const looks = done.filter((item) => item.action === "beleg").length;
  const waiting = station === "fertig" && looks && done.length === count ? several(looks, "einer braucht Ihren Blick", "brauchen Ihren Blick") : "";

  const stop = $(`at-${station}`);
  stop.classList.toggle("on", work.length > 0 || (station === "eingang" && queue > 0));
  stop.classList.toggle("halt", bad > 0 || (looks > 0 && looks === count));
  stop.classList.toggle("has", station === "fertig" && count > 0);
  stop.setAttribute("aria-expanded", way.station === station);
  write(stop.querySelector("small"), !count ? STATIONS[station][2]
    : station === "fertig" ? waiting || `${count} fertig`
      : bad && !work.length ? several(bad, "einer hängt", "hängen")
        : station === "eingang" ? several(count - bad, "eine Datei", "Dateien")
          : queue ? several(queue, "einer wartet", "warten") : SHORT[station]);

  const front = [...work, ...here("stuck"), ...done].slice(0, MOST_SHEETS);
  const pile = wait.slice(0, MOST_SHEETS - front.length);
  // On a phone the last station stands close to the edge of the panel.
  const [first, gap, room] = !way.narrow() ? [40, 8, 42] : station === "fertig" ? [8, 3, 6] : [14, 3, 12];
  const step = Math.min(station === "fertig" ? 14 : 40, room / Math.max(1, front.length - 2));
  front.forEach((item, k) => placeSheet(item, place, k ? first + (k - 1) * step : 0, 20 - k, !k));
  const start = front.length ? -first : (pile.length - 1) * gap / 2;
  pile.forEach((item, k) => placeSheet(item, place, start - k * gap, 13 - k, pile.length === 1 && !front.length));
  if (count > MOST_SHEETS) {
    const more = make("span", { className: "more-of" }, `+${count - front.length - pile.length}`);
    more.style.left = `calc(${place * 20 + 10}% + ${(pile.length ? -1 : 1) * (first + (way.narrow() ? 19 : 16))}px)`;
    $("track").append(more);
  }
  return [...front, ...pile].map((item) => item.key);
}

function placeSheet(item, place, offset, level, named) {
  let sheet = way.sheets.get(item.key);
  const left = `calc(${place * 20 + 10}% + ${offset}px)`;
  if (!sheet) {
    sheet = make("div", { className: "leaf" }, make("i"), make("em"), make("span"));
    sheet.style.left = place ? left : "17px";
    sheet.style.opacity = 0;
    $("track").append(sheet);
    way.sheets.set(item.key, sheet);
    sheet.getBoundingClientRect(); // so that the way from there is seen
  } else if (sheet.dataset.station !== item.station && !still()) {
    sheet.animate([{ transform: "none" }, { transform: "translateY(-13px)" }, { transform: "none" }], { duration: 950, easing: "ease-in-out" });
  }
  const kind = { work: "work", wait: "", stuck: "halt", done: item.action === "beleg" ? "look" : "good" }[item.state];
  sheet.dataset.station = item.station;
  sheet.className = `leaf ${kind}${/\.(jpe?g|png|heic|webp|tiff?|gif)#/i.test(item.key) ? " photo" : ""}`;
  write(sheet.querySelector("em"), { halt: "!", look: "!", good: "✓" }[kind] || "");
  write(sheet.querySelector("span"), named ? item.name : "");
  sheet.style.left = left;
  sheet.style.opacity = 1;
  sheet.style.zIndex = level;
}

function stuckRow(reason) {
  const { name, count, station, text, action } = reason;
  const who = count === 1 ? name : `${name} und ${several(count - 1, "ein weiterer", "weitere")}`;
  const waits = station === "ki" ? (count === 1 ? " wartet" : " warten") : "";
  const [label, run] = WAYS_OUT[action];
  return make("li", {}, icon("warn"), make("span", {}, make("b", {}, who), `${waits}: ${text}`),
    make("button", { type: "button", className: "sec", onclick: () => run(reason) }, label));
}

function renderDoing() {
  const { items, stuck, at } = way.now;
  const item = ["ki", "pruefung", "archiv", "eingang"].map((s) => items.find((i) => i.station === s && i.state === "work")).find(Boolean);
  const queue = at.ki - total(stuck.filter((reason) => reason.station === "ki")) - (item && item.station === "ki" ? 1 : 0);
  const late = items.find((i) => i.station === "eingang" && i.state === "wait" && i.text !== SOON);
  const state = item ? [item.name, item.text, queue] : [items.some((i) => i.state === "wait"), stuck.length, queue, late && late.name];
  draw($("doing"), state, () => {
    if (item) {
      const after = queue > 0 ? `Danach ${queue === 1 ? "wartet noch ein Beleg" : `warten noch ${queue} Belege`} auf die KI.` : STATIONS[item.station][2];
      return [make("b", {}, item.name), `${item.station === "archiv" ? ": " : " "}${item.text}.`, make("small", {}, after)];
    }
    if (queue > 0) return [queue === 1 ? "Ein Beleg wartet auf die KI." : `${queue} Belege warten auf die KI.`];
    if (late) return [make("b", {}, late.name), ` ${late.text}.`];
    if (state[0]) return ["Neue Belege sind da und werden gleich übernommen."];
    return [stuck.length ? "Gerade geht es hier nicht weiter. Es ist nichts verloren." : "Gerade ist nichts unterwegs."];
  });
}

function saidOf(item) {
  const { year } = item.goes;
  return year && page.numbers && year !== page.numbers.year ? `${item.text}, Steuerjahr ${year}` : item.text;
}

function renderEnded() {
  const done = way.now.items.filter((item) => item.state === "done").slice(0, 3);
  const before = way.ended || [];
  way.ended = done.map((item) => item.key);
  draw($("ended"), done.map((item) => [item.key, item.name, saidOf(item), item.amount]), () => (done.length ? done.map((item) => {
    const look = item.action === "beleg";
    return make("li", { className: `${look ? "ask" : ""} ${before.includes(item.key) ? "" : "new"}` }, icon(look ? "warn" : "ok"),
      make("b", {}, item.name), make("span", { className: "n" }, item.amount ? `${euro(item.amount)} €` : ""),
      make("span", {}, saidOf(item), look ? " " : null,
        look ? make("button", { type: "button", className: "link", onclick: () => choose([item.goes.document]) }, "Ansehen") : null));
  }) : [make("li", { className: "none" }, "Noch keiner")]));
}

function renderAbout() {
  if (way.station === null) return;
  const order = ["work", "stuck", "done", "wait"];
  const here = way.now.items.filter((item) => item.station === way.station).sort((a, b) => order.indexOf(a.state) - order.indexOf(b.state)).slice(0, 8);
  const more = way.now.at[way.station] - here.length;
  draw($("about"), [way.station, here.map((item) => [item.name, saidOf(item)]), more], () => [
    make("p", {}, STATIONS[way.station][3]),
    make("button", { type: "button", className: "link", onclick: () => $(`at-${way.station}`).click() }, "Schließen"),
    make("ul", {}, ...here.map((item) => make("li", {}, make("b", {}, item.name), make("span", {}, item.state === "stuck" ? "kommt nicht weiter" : saidOf(item)))),
      more > 0 ? make("li", {}, make("span", {}, `und ${several(more, "ein weiterer", "weitere")}`)) : null,
      here.length ? null : make("li", {}, make("span", {}, "Gerade ist hier kein Beleg."))),
  ]);
}

// start: from "Fertig" to where a document counts ------------------------------------

function settled(animations) {
  // In a hidden window an animation may never end, and nothing on this page may wait for one.
  return Promise.race([Promise.allSettled(animations.map((animation) => animation.finished)), sleep(1500)]);
}

async function fly(item, target, box = target) {
  const sheet = way.sheets.get(item.key);
  if (!sheet || !target || still() || document.hidden) return;
  await settled(sheet.getAnimations()); // it may still be on its way to "Fertig"
  const [from, to, inside] = [sheet, target, box].map((node) => node.getBoundingClientRect());
  if (!to.width || to.top < Math.max(0, inside.top) || to.bottom > Math.min(innerHeight, inside.bottom)) return;
  const copy = sheet.cloneNode(true);
  copy.classList.add("flying");
  copy.style.left = `${from.left}px`;
  copy.style.top = `${from.top}px`;
  copy.lastElementChild.remove(); // the name stays
  document.body.append(copy);
  const x = to.left + to.width / 2 - from.left - from.width / 2;
  const y = to.top + to.height / 2 - from.top - from.height / 2;
  await settled([copy.animate([
    { transform: "none", opacity: 1 },
    { transform: `translate(${x * 0.35}px, ${y * 0.25 - 34}px) scale(1.08)`, opacity: 1, offset: 0.35 },
    { transform: `translate(${x}px, ${y}px) scale(.45)`, opacity: 0.25 },
  ], { duration: 1050, easing: "cubic-bezier(.45, 0, .3, 1)" })]);
  copy.remove();
}

function placeOf({ property, category }) {
  // Names are free text, so they are compared and never become part of a selector.
  return [...document.querySelectorAll("[data-category]")]
    .find((cell) => cell.dataset.category === category && cell.dataset.property === (property || ""));
}

function light(node, ...more) {
  node.classList.add("fresh");
  node.prepend(...more);
  setTimeout(() => {
    node.classList.remove("fresh");
    for (const part of more) part.remove();
  }, 4600);
}

function showGrowth(items) {
  const grown = new Map();
  for (const { goes, amount } of items) {
    const cell = placeOf(goes);
    if (cell && amount) grown.set(cell, (grown.get(cell) || 0) + Math.round(Number(amount) * 100));
  }
  for (const [cell, cents] of grown) {
    const text = `${cents < 0 ? "" : "+"}${euro((cents / 100).toFixed(2))}`;
    light(cell, make("span", { className: "plus", "aria-hidden": "true" }, text));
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

function edited() {
  const now = typed();
  return NAMES.some((name) => now[name] !== page.current.values[name]);
}

function keepDraft() {
  if (!page.current) return;
  if (edited()) page.drafts.set(page.current.id, { document: page.current, values: typed() });
  else page.drafts.delete(page.current.id);
}

function fill(select, names, value, empty) {
  const options = names.map((name) => make("option", { value: name, textContent: name }));
  if (value && !names.includes(value)) options.unshift(make("option", { value, textContent: value }));
  if (empty) options.unshift(make("option", { value: "", textContent: empty }));
  const same = options.length === select.length && options.every((option, k) => option.isEqualNode(select.options[k]));
  if (!same) select.replaceChildren(...options); // the person may have it open right now
  if (select.value !== value) select.value = value;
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
  renderHit();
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
  const focused = $("list").contains(document.activeElement) && document.activeElement.parentNode.dataset.id;
  $("list").replaceChildren(...page.documents.map((document) => {
    const item = make("li", {}, make("button", { type: "button", onclick: () => openDocument(document) },
      make("b", {}, document.sender || "Absender unbekannt"),
      make("b", { className: "n" }, document.values.gross || "ohne Betrag"), make("small", {}, label(document))));
    item.dataset.id = document.id;
    if (page.current && page.current.id === document.id) item.setAttribute("aria-current", "true");
    return item;
  }));
  if (focused && listRow(focused)) listRow(focused).firstElementChild.focus();
}

function listRow(id) {
  return [...$("list").children].find((item) => item.dataset.id === String(id));
}

async function loadDocuments(arrived = []) {
  const change = page.change;
  const answer = await api("GET", "/api/belege/offen");
  if (change !== page.change) return; // asked before the last decision
  page.choices = answer;
  takeDocuments(answer.documents);
  renderHit();
  if (page.places) renderPlaces();
  if (page.info) renderStart(); // the numbers of a large archive take longer, the list does not wait for them
  await Promise.all(arrived.filter((item) => item.goes.document).slice(0, MOST_FLIGHTS).map(async (item) => {
    await fly(item, listRow(item.goes.document), $("list"));
    const row = listRow(item.goes.document);
    if (row) light(row);
  }));
}

function takeDocuments(documents) {
  const fresh = new Map(documents.map((d) => [d.id, d]));
  const kept = (page.documents || []).filter((d) => fresh.has(d.id)).map((d) => fresh.get(d.id));
  for (const d of kept) fresh.delete(d.id);
  page.documents = [...kept, ...fresh.values()];
  for (const id of page.drafts.keys()) if (!page.documents.some((d) => d.id === id)) page.drafts.delete(id);
  const now = page.current && page.documents.find((d) => d.id === page.current.id);
  const looks = (d) => JSON.stringify([d.values, d.reason]);
  if (now && !edited() && looks(now) !== looks(page.current)) {
    page.drafts.delete(now.id);
    select(now); // it has got its property meanwhile, for example
  } else if (now) {
    // What somebody has typed stays. Only the choices may have grown, for example by a new property.
    fillChoices(typed());
    renderList();
  } else {
    page.current = null;
    renderList();
    if (page.documents.length) select(page.documents[0]);
  }
}

// a house that is missing in the list -----------------------------------------------

function renderHit() {
  // Above the form, because without this house the document cannot be confirmed.
  const { suggestions, homeless } = page.choices;
  const id = page.current ? page.current.id : 0;
  const hit = suggestions.find((s) => s.documents.includes(id));
  const ask = homeless.includes(id);
  const card = $("hit");
  card.hidden = !hit && !ask;
  $("reason").hidden = !card.hidden && page.choices.told.includes(id);
  const shown = JSON.stringify(hit || ask);
  if (card.hidden || card.dataset.shown === shown) return;
  card.dataset.shown = shown; // a button that is replaced cannot be clicked
  if (ask) {
    card.replaceChildren(
      make("p", {}, "Hier steht vielleicht eine Immobilie, die in Ihrer Liste noch fehlt. Damit nicht Ihr eigenes Zuhause vorgeschlagen wird: Wo wohnen Sie selbst?"),
      make("div", { className: "row2" }, button("Eigene Adresse eintragen", async () => {
        go("eigene");
        if (await quiet(loadPlaces().then(() => true))) openOwn();
      }, { kind: "pri" })));
    return;
  }
  const many = hit.documents.length;
  card.replaceChildren(
    make("p", {}, "Diese Immobilie fehlt noch in Ihrer Liste. Gehört sie Ihnen und ist vermietet?"),
    make("strong", {}, [hit.address, hit.place].filter(Boolean).join("\n")),
    make("p", {}, "Im Beleg steht: ", make("q", {}, hit.line)),
    ...(many > 1 ? [make("p", {}, `Steht auf ${many} Belegen.`)] : []),
    make("div", { className: "row2" }, button("Als Immobilie anlegen", (event) => createPlace(hit, event.target), { kind: "pri" }),
      button("Vorher ändern", () => editHit(hit)), button("Nicht meine", (event) => refuse(hit, event.target))));
}

async function createPlace(hit, pressed) {
  if (!/\d/.test(hit.address) || !/^\d{5} \S/.test(hit.place)) {
    editHit(hit);
    return;
  }
  pressed.disabled = true;
  try {
    const entry = { name: hit.address, addresses: [hit.address], place: hit.place, numbers: [] };
    takePlaces(await api("POST", "/api/immobilien", { seen: null, entry }));
    say(`${hit.address} ist angelegt. ${hit.documents.length > 1 ? "Ihre Belege werden" : "Der Beleg wird"} jetzt zugeordnet.`, "ok");
    watchJobs();
  } catch (error) {
    if (error.status === undefined) throw error;
    if (error.data && error.data.fields) editHit(hit, error.data.fields); // for example a house with this name in another town
    else say(error.message, "warn");
  } finally {
    pressed.disabled = false;
  }
}

async function editHit(hit, fields = {}) {
  go("immobilien");
  if (!await quiet(loadPlaces().then(() => true))) return;
  openPlace(null, { name: hit.address, addresses: [hit.address], place: hit.place, numbers: [], offered: hit.numbers });
  showProblems(page.open.node.firstChild, fields);
}

async function refuse(hit, pressed) {
  pressed.disabled = true;
  try {
    await api("POST", "/api/vorschlaege/ablehnen", { address: hit.address });
    keepHits((other) => other !== hit);
    watchJobs(); // what waited for nothing else counts now
  } catch (error) {
    if (error.status === undefined) throw error;
    say(error.message, "warn");
  } finally {
    pressed.disabled = false;
  }
}

function keepHits(wanted) {
  page.choices.suggestions = page.choices.suggestions.filter(wanted);
  renderHit();
  if (page.places) renderPlaces();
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
  const below = (field) => (field.closest(".chips") || field).nextElementSibling;
  const known = [...form.elements].filter((field) => field.name && below(field));
  for (const field of known) {
    const { name } = field;
    const text = below(field);
    text.id = `${form.id || "edit"}-${name}`;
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

let sentFiles = 0;

async function addFiles(files, folders = []) {
  location.hash = "#start";
  const entries = files.map((file) => ({
    key: `${file.name}#neu${++sentFiles}`, name: file.name, station: "eingang", state: "work", text: "wird übertragen", goes: {}, file,
  }));
  way.sending.push(...entries);
  renderWay();
  for (const entry of entries) {
    try {
      if (folders.includes(entry.name)) throw new Error("Einen Ordner bitte unter Verwaltung einlesen.");
      if (entry.file.size > page.info.max_upload) throw new Error("Die Datei ist zu groß, möglich sind 200 MB.");
      const { name } = await api("POST", `/api/belege?name=${encodeURIComponent(entry.name)}`, entry.file);
      Object.assign(entry, { name, state: "wait", text: SOON, sent: Date.now() });
    } catch (error) {
      if (error.status === undefined && error.constructor !== Error) throw error;
      Object.assign(entry, { state: "stuck", text: error.message });
    }
    delete entry.file;
    renderWay();
    renderStart();
    if (entry === entries[0]) quiet(watchWay()); // from then on it asks often enough by itself
  }
  quiet(watchWay());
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
  excel: { name: "die Excel-Übersicht" },
  aktualisieren: {
    name: "das Laden der neuen Version", running: "Die neue Version wird geladen",
    ok: "Die neue Version wird installiert. Das Fenster öffnet sich gleich von selbst wieder.",
    failed: "Die neue Version wurde nicht installiert.",
  },
  uebernehmen: {
    name: "das Übernehmen",
    running: "Gespeichert. Ihre Belege werden neu zugeordnet.",
    soon: "Gespeichert. Die neuen Angaben werden noch überall übernommen.",
    late: "Ihre Belege sind neu zugeordnet. Der Belegleser wird noch angepasst, Sie können weiterarbeiten.",
    ok: "Gespeichert und übernommen. Die offenen Belege sind noch einmal geprüft.",
    failed: "Gespeichert, aber noch nicht überall übernommen.",
  },
};
const LAST = 3; // step of "uebernehmen", before it the documents have everything new
const COUNT = /^(\d+) von (\d+) (Dateien|MB)$/;

function whatToShow(name, job) {
  // Title, text, progress and buttons for one task, from what the program has written.
  const texts = JOBS[name];
  // Here a button does what the program says about its command.
  const lines = job.lines.map((line) => line.replace(/[^.?!]*Befehl[^.]*\./, "").trim())
    .filter((line) => line && !line.startsWith("=="));
  const at = lines.findLastIndex((line) => COUNT.test(line));
  const [, done, all, unit] = at < 0 ? [] : COUNT.exec(lines[at]);
  const count = unit ? [Number(done), Number(all)] : null;
  const counted = count && `${count[0].toLocaleString("de-DE")} von ${count[1].toLocaleString("de-DE")} ${unit}`;
  const again = { text: "Weiter einlesen", run: () => startJob("import", job.folder) };

  if (job.running) {
    if (name === "uebernehmen" && job.step >= LAST) return { title: job.failed ? texts.soon : texts.late };
    if (name === "aktualisieren") return { title: counted ? `${counted} geladen` : texts.running, count };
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
  const buttons = ["uebernehmen", "aktualisieren"].includes(name) ? [{ text: "Noch einmal", run: () => startJob(name) }] : [];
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
  const applied = ({ jobs }) => (jobs.uebernehmen && jobs.uebernehmen.step >= LAST ? jobs.uebernehmen.started : 0);
  const assigned = page.jobs && applied(answer) > applied(page.jobs);
  page.jobs = answer;
  renderJobs();
  if (page.info) renderVersion();
  writeExcel();
  const ended = before && before !== answer.current;
  if (!ended && !assigned) return;
  // Sums, documents and choices may all be different now, and at the end the checks too.
  refresh();
  quiet(watchWay());
  if (ended) quiet(loadState(true));
  if (page.places && (assigned || before === "uebernehmen")) quiet(loadPlaces());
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

function button(text, run, { kind = "sec", about = "" } = {}) {
  return make("button", { type: "button", className: kind, textContent: text, "aria-label": about ? `${text}: ${about}` : text, onclick: run });
}

function row(title, text, ...buttons) {
  return make("li", {}, make("span", {}, make("b", {}, title), make("small", {}, text)), ...buttons);
}

function change(list, title, node) {
  // Only one thing is changed at a time, in the place of its row.
  const before = page.open;
  const at = before && [...$(before.list).children].indexOf(before.node);
  page.open = node && { list, title, node: make("li", { className: "open" }, node) };
  if (page.places) renderPlaces();
  if (page.boxes) renderBoxes();
  if (node || !before) return;
  // The keyboard goes on where the form was.
  const there = $(before.list).children[at];
  const next = there ? there.querySelector("button") : { places: $("new-place"), boxes: $("new-box") }[before.list];
  if (next) next.focus();
}

function showRows(list, rows) {
  // A form that is open is never taken out of the page, so that the cursor stays in it.
  const open = page.open && page.open.list === list.id ? page.open : null;
  const nodes = rows.map(([title, make]) => (open && open.title === title ? open.node : make()));
  if (open && !nodes.includes(open.node)) nodes.push(open.node);
  if (!open || !list.contains(open.node)) {
    list.replaceChildren(...nodes);
    return;
  }
  for (const child of [...list.children]) if (child !== open.node) child.remove();
  const at = nodes.indexOf(open.node);
  open.node.before(...nodes.slice(0, at));
  open.node.after(...nodes.slice(at + 1));
}

function sure(text, yes, run, no) {
  return make("div", { className: "sure", role: "group", "aria-label": yes },
    make("p", {}, text), make("div", { className: "row2" }, button(yes, run, { kind: "pri" }), button("Doch nicht", no)));
}

async function loadPlaces() {
  takePlaces(await api("GET", "/api/immobilien"));
}

function takePlaces(answer) {
  page.places = answer;
  // The archive is asked again only after all steps, a house that is in the list by now is no suggestion before that.
  const listed = new Set(answer.properties.flatMap((p) => [p.name, ...p.addresses]));
  if (page.choices) keepHits((hit) => !listed.has(hit.address));
  else renderPlaces();
}

function renderPlaces() {
  const { properties, own } = page.places;
  const creating = Boolean(page.open && page.open.list === "places" && page.open.title === null);
  const missing = creating || !page.choices ? [] : page.choices.suggestions;
  const where = ({ documents: [first, ...more] }) => {
    if (more.length) return `${more.length + 1} Belegen`;
    const { sender } = page.documents.find((d) => d.id === first) || {};
    return sender ? `einem Beleg von ${sender}` : "einem Beleg";
  };
  const suggested = missing.map((hit) => [hit, () => {
    const item = row([hit.address, hit.place].filter(Boolean).join(", "), `Steht auf ${where(hit)} und fehlt in Ihrer Liste.`,
      button("Anlegen", (event) => createPlace(hit, event.target), { kind: "pri", about: hit.address }),
      button("Nicht meine", (event) => refuse(hit, event.target), { about: hit.address }));
    item.className = "sug";
    return item;
  }]);
  showRows($("places"), [...suggested, ...properties.map((p) => [p.name, () => {
    const about = [...p.addresses.filter((address) => address !== p.name), p.place,
      p.numbers.length ? several(p.numbers.length, "1 Nummer", "Nummern") : "noch keine Nummern",
      p.documents ? several(p.documents, "1 Beleg", "Belege") : p.documents === 0 ? "noch kein Beleg" : ""];
    return row(p.name, about.filter(Boolean).join(", "), button("Bearbeiten", () => openPlace(p), { about: p.name }));
  }])]);
  $("new-place").hidden = creating;
  showRows($("own"), [["own", () => (own.length
    ? row(own.join(", "), "Nicht vermietet", button("Bearbeiten", openOwn, { about: "own" }))
    : row("Wo wohnen Sie selbst?", "Noch nicht eingetragen", button("Eintragen", openOwn, { about: "own" })))]]);
}

function chips(name, texts, hint, label, separators) {
  // A field for several short texts. Each stands there as a small card that can be taken away.
  const input = make("input", { name, placeholder: hint, "aria-label": label });
  const box = make("div", { className: "chips" }, input);
  const parts = (text) => text.split(separators).map((part) => part.trim()).filter(Boolean);
  const values = () => [...box.querySelectorAll("span")].map((chip) => chip.firstChild.data);
  const add = (text) => {
    if (values().includes(text)) return;
    input.before(make("span", {}, text, make("button", {
      type: "button", "aria-label": `${text} entfernen`, textContent: "×",
      onclick: (event) => {
        event.target.parentNode.remove();
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.focus();
      },
    })));
  };
  texts.forEach(add);
  input.addEventListener("keydown", (event) => {
    if (!input.value.trim() || !["Enter", "Tab"].includes(event.key)) return;
    event.preventDefault(); // otherwise Enter would save, and Tab would leave before the next one can be typed
    parts(input.value).forEach(add);
    input.value = "";
  });
  // What is still in the field counts too, nobody has to know about the Enter key.
  return { box, add, values: () => [...new Set([...values(), ...parts(input.value)])] };
}

function field(text, control) {
  // No <label> around several controls: a click on its text would press the first button in it.
  const error = make("span", { className: "err", hidden: true });
  return make(control.classList.contains("chips") ? "div" : "label", { className: "field" }, text, control, error);
}

function editor(parts, text, save, more = null) {
  const bottom = make("div", { className: "bottom" }, make("button", { type: "submit", className: "pri", textContent: text }),
    button("Abbrechen", () => change()), more);
  const form = make("form", { className: "edit", noValidate: true, autocomplete: "off" }, ...parts, bottom);
  let confirmed = false;
  form.addEventListener("input", () => { confirmed = false; });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const { path, data } = save();
    confirmed = await send(form, path, { ...data, confirmed });
  });
  return form;
}

function openPlace(seen, found = { name: "", addresses: [], place: "", numbers: [] }) {
  const old = seen || found;
  const name = make("input", { name: "name", value: old.name, placeholder: "Lindenstraße 12" });
  const place = make("input", { name: "place", value: old.place, placeholder: "12345 Musterstadt" });
  const addresses = chips("addresses", old.addresses, old.addresses.length ? "weitere Anschrift" : "Lindenstraße 12", "Straße und Hausnummer", /[;\n]/);
  const numbers = chips("numbers", old.numbers, "Darlehen, Zähler, Kassenzeichen", "Nummern auf Rechnungen", /[;,\n]/);
  const parts = [field("Name", name), field("Straße und Hausnummer", addresses.box), field("Ort", place), field("Nummern auf Rechnungen", numbers.box)];
  const save = () => ({
    path: "/api/immobilien",
    data: { seen, entry: { name: name.value, addresses: addresses.values(), place: place.value, numbers: numbers.values() } },
  });
  if (!seen) {
    // Not chosen beforehand: a customer number stands on the documents of every house.
    if (old.offered && old.offered.length) {
      parts.push(make("div", { className: "offer" }, make("p", {}, "Im Beleg steht auch:"), ...old.offered.map(({ label, number }) =>
        button(`+ ${label} ${number}`, (event) => {
          numbers.add(number);
          const offer = event.target.parentNode;
          event.target.remove();
          offer.hidden = !offer.querySelector("button");
        }))));
    }
    change("places", null, editor(parts, "Anlegen", save));
  } else {
    const count = seen.documents;
    if (count) {
      parts.push(make("p", {}, count === 1 ? "Ein Beleg gehört zu dieser Immobilie. Er behält sie auch unter einem neuen Namen."
        : `${several(count, "", "Belege")} gehören zu dieser Immobilie. Sie behalten sie auch unter einem neuen Namen.`));
    }
    const keep = count === 0 ? "" : count === 1 ? " Ihr Beleg behält sie und zählt weiter."
      : ` Ihre ${count ? `${several(count, "", "Belege")} ` : "Belege "}behalten sie und zählen weiter.`;
    const ask = (on) => {
      question.hidden = !on;
      form.querySelector(".bottom").hidden = on;
      (on ? question.querySelector(".sec") : remove).focus();
    };
    const remove = button("Immobilie löschen", () => ask(true), { kind: "sec del" });
    const question = sure(`Neue Belege werden ihr nicht mehr zugeordnet.${keep}`, "Ja, löschen",
      () => send(form, "/api/immobilien/loeschen", { seen }), () => ask(false));
    question.hidden = true;
    const form = editor([...parts, question], "Speichern", save, remove);
    change("places", seen.name, form);
  }
  name.focus();
}

function openOwn() {
  const { own } = page.places;
  const addresses = chips("own", own, own.length ? "weitere Adresse" : "Musterweg 1", "Straße und Hausnummer, wo Sie selbst wohnen", /[;\n]/);
  change("own", "own", editor([field("Straße und Hausnummer", addresses.box)], "Speichern",
    () => ({ path: "/api/eigene-adresse", data: { seen: own, own: addresses.values() } })));
  addresses.box.querySelector("input").focus();
}

async function send(form, path, data) {
  // Saves and shows the new list, or what is wrong. Returns whether the same again would be saved after all.
  const answer = await post(form, path, data);
  if (answer && answer.properties) {
    page.places = answer;
    change();
    watchJobs();
  }
  return answer === CONFIRM;
}

const CONFIRM = "confirm";

async function post(form, path, data) {
  // The answer, or null after showing what is wrong.
  const buttons = [...form.querySelectorAll(".pri, .del")];
  for (const b of buttons) b.disabled = true;
  $("note").hidden = true;
  try {
    return await api("POST", path, data);
  } catch (error) {
    if (error.status === undefined) throw error;
    const { fields = {}, confirm, properties } = error.data || {};
    showProblems(form, fields);
    if (confirm) return CONFIRM;
    if (properties) { // somebody else was faster, these are the new ones
      page.places = error.data;
      change();
    }
    if (!Object.keys(fields).length) say(error.message, "warn");
    return null;
  } finally {
    for (const b of buttons) b.disabled = false;
  }
}

function openForm(form, title, isOpen = true) {
  form.hidden = !isOpen;
  $(`new-${form.id}`).hidden = isOpen;
  form.reset();
  showProblems(form, {});
  form.querySelector("h3").textContent = title;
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
  const { providers } = page.boxes;
  renderBoxes();
  $("new-box").hidden = !$("box").hidden;
  fill($("box").elements.provider, providers.map((p) => p.name), providers[0].name, "");
}

function renderBoxes() {
  const { accounts, providers } = page.boxes;
  const text = $("no-boxes");
  text.textContent = "Noch ist kein Postfach verbunden.";
  text.hidden = accounts.length > 0;
  showRows($("boxes"), accounts.map((box) => [box.address, () => row(box.address,
    providers.some((p) => p.name === box.provider && !p.own_server) ? box.provider : box.host,
    button("Passwort erneuern", () => openBox(box), { about: box.address }),
    button("Trennen", () => askToLeave(box.address), { about: box.address }))]));
}

function askToLeave(address) {
  const question = sure(`Neue Rechnungen aus ${address} kommen dann nicht mehr. Ihre Belege bleiben.`, "Ja, trennen",
    () => leaveBox(question, address), () => change());
  change("boxes", address, question);
  question.querySelector(".sec").focus();
}

async function leaveBox(question, address) {
  const yes = question.querySelector(".pri");
  yes.disabled = true;
  try {
    const { accounts, message } = await api("POST", "/api/postfaecher/trennen", { address });
    page.boxes.accounts = accounts;
    change();
    $("box-result").replaceChildren(make("b", {}, message));
    $("box-result").hidden = false;
  } catch (error) {
    if (error.status === undefined) throw error;
    if (error.data && error.data.accounts) page.boxes.accounts = error.data.accounts;
    change();
    say(error.message, "warn");
  }
}

function openBox(box) {
  const form = $("box");
  change();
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
  const sending = post(form, "/api/postfaecher", Object.fromEntries(new FormData(form)));
  form.elements.password.value = ""; // it is needed once and must not stay on the screen's page
  const answer = await sending;
  result.hidden = !answer;
  if (!answer) return;
  openForm(form, "", false);
  result.replaceChildren(make("b", {}, answer.message));
  loadBoxes();
}

function prepareForms() {
  $("new-place").onclick = () => openPlace(null);
  $("new-box").onclick = () => openBox(null);
  $("box").addEventListener("submit", saveBox);
  $("box").elements.provider.onchange = showProvider;
  $("box").querySelector(".row2 .sec").onclick = () => openForm($("box"), "", false);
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
  // A part of Verwaltung. The browser tells later that the address has changed, and must not scroll back to the top.
  page.goal = location.hash === "#verwaltung" ? null : section;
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
  prepareWay();
  renderWay();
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
    loadNumbers().catch((error) => say(error.message, "warn"));
  };
  $("excel").onclick = openExcel;
  $("newer").onclick = () => go("programm");
  $("again").onclick = () => {
    quiet(loadState(true));
    refresh();
  };
  for (const button of document.querySelectorAll("[data-open]")) button.onclick = () => open(button.dataset.open);
  addEventListener("hashchange", () => {
    show();
    if (page.goal) $(page.goal).scrollIntoView();
    else scrollTo(0, 0);
    page.goal = null;
  });
  quiet(loadState(true));
  refresh();
  watchJobs();
  quiet(watchWay());
  addEventListener("visibilitychange", () => {
    if (document.hidden) way.calm = true;
    else quiet(watchWay());
  });
  const look = () => {
    if (document.hidden) return;
    if (Date.now() - page.loaded > (page.info && isOff() ? 10_000 : 300_000)) refresh();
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
