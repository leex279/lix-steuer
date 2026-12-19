// Screens of the setup. Every fact on them comes from `steuer programm`, see src/steuer/program.py.
"use strict";

const { invoke, Channel } = window.__TAURI__.core;
const $ = (id) => document.getElementById(id);
const gigabytes = (bytes) => (bytes / 1e9).toLocaleString("de-DE", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const spoken = (model) => model.replace(/^qwen([\d.]+):(\w+)$/, "Qwen $1 ($2)");
const names = (programs) => new Intl.ListFormat("de").format(programs.map((program) => program.name));
const minutes = (n) => (n === 1 ? "1 Minute" : `${n} Minuten`);
const choices = {};
let page = null; // the last answer to "zustand"
let retry = null; // what "Noch einmal versuchen" does

function make(tag, values = {}, ...inside) {
  const element = Object.assign(document.createElement(tag), values);
  element.append(...inside);
  return element;
}

function icon(name, more = "") {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", `i ${more}`);
  svg.setAttribute("aria-hidden", "true");
  svg.append(document.createElementNS("http://www.w3.org/2000/svg", "use"));
  svg.firstChild.setAttribute("href", `#i-${name}`);
  return svg;
}

function show(id) {
  for (const screen of document.querySelectorAll("main")) screen.hidden = screen.id !== id;
  const title = $(id).querySelector("h1[tabindex]");
  if (title) title.focus();
}

function wait(text) {
  $("wait").querySelector("p").textContent = text;
  show("wait");
}

// One command of the assistant. `each` gets every line, the promise ends with the last one.
function ask(what, given = {}, each = null) {
  return new Promise((resolve, reject) => {
    const events = new Channel();
    events.onmessage = (event) => {
      if (each) each(event);
      if (event.end || !each) resolve(event);
    };
    // A line can arrive a little later than the end of the command.
    invoke("assistant_run", { what, choices: given, events }).then(() => setTimeout(resolve, 1500, null), reject);
  });
}

function fail(text, again) {
  retry = again;
  $("reason").textContent = text || "Es kam keine Antwort. Bitte noch einmal versuchen.";
  $("back").hidden = !page || !page.base;
  show("failed");
}

// A fault of this page must not leave the person in front of a screen that waits for ever.
window.addEventListener("unhandledrejection", (event) => fail(`Im Programm ist ein Fehler aufgetreten. Meldung: ${event.reason?.message || event.reason}`, begin));

const notReady = (error) =>
  `Die Vorbereitung ist nicht gelungen. Beim ersten Mal wird eine Internetverbindung gebraucht.${error ? ` Meldung: ${error}` : ""}`;

// first page --------------------------------------------------------------------

async function begin() {
  wait("Ihr PC wird angesehen. Beim ersten Mal kann das eine Minute dauern.");
  let state;
  try {
    state = await ask("zustand");
  } catch (error) {
    return fail(notReady(error), begin);
  }
  if (!state || state.end) return fail(state && state.text, begin);
  page = state;
  document.title = state.name;
  const again = location.search === "?neu"; // a button of the start page
  if (state.state === "new") return overview();
  if (state.state === "ready" && !again) return openPage();
  return setUp({}, state.state === "outdated" ? "aktualisiert" : again ? "neu gestartet" : ""); // the answers are saved, so it goes on at once
}

async function change(given) {
  const before = { ...choices };
  Object.assign(choices, given);
  $("go").disabled = true;
  try {
    const state = await ask("zustand", choices);
    if (!state || state.end) throw state ? state.text : "";
    page = state;
  } catch (error) {
    for (const name of Object.keys(given)) if (name in before) choices[name] = before[name]; else delete choices[name];
    return fail(error, () => change({}).then(() => show("overview")));
  }
  fill();
}

function list(element, texts) {
  element.replaceChildren(...texts.map((text) => make("li", {}, text)));
  element.hidden = !texts.length;
}

function fill() {
  $("base").textContent = page.base || page.folders.map((folder) => folder.path).join(", ");
  $("main-folder").textContent = page.base;
  $("backup").textContent = page.backup;
  $("model").textContent = spoken(page.model) +
    (page.memory ? `, passend zu Ihrer Grafikkarte mit ${page.memory} GB` : ", ohne Grafikkarte dauert das Lesen länger");
  const programs = page.programs.filter((program) => !program.windows); // the others are parts of Windows
  const missing = programs.filter((program) => !program.there), there = programs.filter((program) => program.there);
  const off = page.programs.filter((program) => program.windows && !program.there);
  $("programs").textContent = [
    off.length && `In Windows wird zuerst die „${names(off)}“ eingeschaltet, danach ist ein Neustart nötig.`,
    missing.length && `${names(missing)} ${missing.length > 1 ? "werden" : "wird"} installiert.`,
    there.length && `${names(there)} ${there.length > 1 ? "sind" : "ist"} schon da.`,
  ].filter(Boolean).join(" ");
  $("terms").hidden = !missing.length;
  $("terms").replaceChildren("Mit „Jetzt einrichten“ stimmen Sie den Bedingungen der Hersteller zu: ", ...missing.flatMap((program, n) => [
    n ? ", " : "", make("a", { className: "link", target: "_blank", rel: "noopener", href: program.web }, program.name)]));
  $("licence").hidden = !page.steuerllm;
  $("steuerllm").checked = page.licensed;
  const icons = ["folder", "in", "table"];
  $("folders").replaceChildren(...page.folders.map((folder, n) =>
    make("li", {}, icon(icons[n]), make("div", {}, make("b", {}, folder.label), make("p", { className: "path" }, folder.path)))));
  list($("problems"), page.problems);
  list($("change-problems"), page.problems);
  list($("hints"), [...page.hints, ...(page.notice ? [page.notice] : [])]);
  $("go").disabled = page.problems.length > 0;
}

function overview() {
  fill();
  show("overview");
}

async function pick(name, title) {
  const folder = await invoke("choose_folder", { title });
  if (folder) await change({ [name]: folder });
}

// setup -------------------------------------------------------------------------

async function setUp(given, repeated = "") {
  $("run").querySelector("h1").textContent = `${page.name} wird ${repeated || "eingerichtet"}`;
  $("steps").replaceChildren(...page.steps.map((step) => make("li", {}, make("span", { className: "mark" }), step)));
  $("run-note").hidden = true;
  const work = watch();
  show("run");
  let end;
  try {
    end = await ask("einrichten", given, work.line);
  } catch (error) {
    return fail(notReady(error), () => setUp(given, repeated));
  } finally {
    work.stop();
  }
  if (!end || end.end === "failed") return fail(end && end.text, () => setUp(given, repeated));
  if (end.end === "reboot") return show("reboot");
  if (repeated && !end.open.length) return openPage();
  $("done").querySelector("h1").textContent = `${page.name} läuft`;
  list($("open").querySelector("ul"), end.open);
  $("open").hidden = !end.open.length;
  return show("done");
}

// Follows the lines of one setup. Between them it only tells how long the step has been running.
function watch() {
  const bar = document.querySelector("progress");
  let since = Date.now(), first = null;
  const step = (name) => {
    const at = page.steps.indexOf(name);
    [...$("steps").children].forEach((row, n) => {
      row.className = n < at ? "past" : n === at ? "now" : "";
      row.firstChild.replaceWith(n < at ? icon("ok", "ok") : make("span", { className: "mark" }));
      if (n === at) row.setAttribute("aria-current", "step"); else row.removeAttribute("aria-current");
    });
    [since, first] = [Date.now(), null];
    $("doing").textContent = name;
    $("percent").textContent = "";
    bar.removeAttribute("value");
    tick();
  };
  const tick = () => {
    if (first) return;
    const running = Math.floor((Date.now() - since) / 60000);
    $("amount").textContent = running ? `Läuft seit ${minutes(running)}. Beim ersten Mal wird hier viel geladen.` : "";
  };
  const count = ({ model, done, total }) => {
    const now = Date.now();
    if (!first || first.model !== model) first = { model, done, now };
    const percent = Math.floor((done * 100) / total);
    $("doing").textContent = `${spoken(model)} wird geladen`;
    $("percent").textContent = `${percent} %`;
    bar.value = percent;
    const speed = (done - first.done) / (now - first.now);
    const left = now - first.now > 8000 && speed > 0 ? Math.ceil((total - done) / speed / 60000) : 0;
    $("amount").textContent = `${gigabytes(done)} von ${gigabytes(total)} GB${left ? `, noch etwa ${minutes(left)}` : ""}`;
  };
  const timer = setInterval(tick, 5000);
  step(page.steps[0]);
  return {
    stop: () => clearInterval(timer),
    line: (event) => {
      if (event.step) step(event.step);
      if ("note" in event) [$("run-note").textContent, $("run-note").hidden] = [event.note, !event.note];
      else if (event.step) $("run-note").hidden = true;
      if (event.total) count(event);
    },
  };
}

async function openPage() {
  wait("Die Startseite wird geöffnet.");
  try {
    const end = await ask("oeffnen", {}, () => {}); // the window goes to the start page by itself
    fail(end && end.text, openPage);
  } catch (error) {
    fail(error, openPage);
  }
}

// buttons -----------------------------------------------------------------------

for (const button of document.querySelectorAll("[data-show]")) button.onclick = () => show(button.dataset.show);
$("pick-base").onclick = () => pick("base", "Hauptordner für Ihre Belege");
$("pick-backup").onclick = () => pick("backup", "Ordner für die Sicherung");
$("pick-memory").onclick = () => {
  const select = $("memory").querySelector("select");
  const sizes = [...select.options].map((option) => Number(option.value));
  select.value = Math.max(...sizes.filter((size) => size <= page.memory));
  $("memory").hidden = false;
  $("pick-memory").hidden = true;
  select.focus();
};
$("memory").querySelector("select").onchange = (event) => change({ memory: Number(event.target.value) });
$("steuerllm").onchange = (event) => change({ steuerllm: event.target.checked });
$("go").onclick = () => setUp({ ...choices, base: choices.base || page.base, backup: page.backup, steuerllm: $("steuerllm").checked && page.steuerllm });
$("again").onclick = () => retry();
$("back").onclick = () => overview();
$("log").onclick = () => ask("datei", { file: "log" });
$("passwords").onclick = () => ask("datei", { file: "passwords" });
$("start").onclick = openPage;
$("later").onclick = () => window.__TAURI__.window.getCurrentWindow().close();
$("restart").onclick = async () => {
  $("restart").disabled = true;
  const end = await ask("neustart");
  if (end) fail(end.text, () => show("reboot"));
};
begin();
