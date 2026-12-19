// Looks at the start page in a real browser: node tests/page.mjs [--only=WORD] [FOLDER FOR PICTURES]
// Every scene has its own made-up installation (page_server.py) and its own Edge without a window.
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import assert from "node:assert/strict";

const only = process.argv.find((a) => a.startsWith("--only="))?.slice(7) || "";
const pictures = process.argv.slice(2).find((a) => !a.startsWith("--"));
const here = import.meta.dirname, root = join(here, "..");
const EDGE = join(process.env["ProgramFiles(x86)"] || "C:\\Program Files (x86)", "Microsoft\\Edge\\Application\\msedge.exe");
const AT_ONCE = 4;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
if (pictures) mkdirSync(pictures, { recursive: true });

// Remembers every sheet that flies and every amount that appears, because both are gone after a moment.
const WATCH = `window.flights = []; window.plus = []; window.jumps = [];
  new MutationObserver((changes) => { for (const { addedNodes } of changes) for (const n of addedNodes) if (n.nodeType === 1) {
    if (n.classList.contains("flying")) flights.push(n.textContent); if (n.classList.contains("plus")) plus.push(n.textContent); } })
    .observe(document, { childList: true, subtree: true });`;

async function open({ width = 1320, height = 1000, calm = false } = {}) {
  const python = spawn("uv", ["run", "python", join(here, "page_server.py")], { cwd: root, stdio: ["pipe", "pipe", "inherit"] });
  const lines = createInterface({ input: python.stdout })[Symbol.asyncIterator]();
  const address = JSON.parse((await lines.next()).value);
  const errors = [];
  const world = new Proxy({}, { get: (_, name) => async (more = {}) => {
    python.stdin.write(`${JSON.stringify({ do: name, ...more })}\n`);
    const answer = JSON.parse((await lines.next()).value);
    errors.splice(0, errors.length, ...answer.errors);
    return answer.result;
  } });

  const profile = mkdtempSync(join(tmpdir(), "seite-"));
  const edge = spawn(EDGE, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-first-run",
    "--disable-sync", "--disable-background-networking", "--disable-component-update", "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
  const port = await new Promise((found, failed) => {
    edge.once("error", failed);
    createInterface({ input: edge.stderr }).on("line", (line) => { const m = /listening on ws:\/\/127\.0\.0\.1:(\d+)/.exec(line); if (m) found(m[1]); });
  });
  const target = (await fetch(`http://127.0.0.1:${port}/json`).then((r) => r.json())).find((t) => t.type === "page");
  const socket = new WebSocket(target.webSocketDebuggerUrl), waiting = new Map(), problems = [], asked = [];
  await new Promise((ready) => (socket.onopen = ready));
  let last = 0;
  const send = (method, params = {}) => new Promise((done) => { waiting.set(++last, done); socket.send(JSON.stringify({ id: last, method, params })); });
  socket.onmessage = ({ data }) => {
    const { id, result, method, params, error } = JSON.parse(data);
    if (id) waiting.get(id)(result || { error });
    if (method === "Runtime.exceptionThrown") problems.push(params.exceptionDetails.exception?.description || params.exceptionDetails.text);
    if (method === "Runtime.consoleAPICalled" && params.type === "error") problems.push(params.args.map((a) => a.value || a.description).join(" "));
    // An answer such as 415 is no mistake of the page. Everything else is, above all a break of its security rules.
    if (method === "Log.entryAdded" && params.entry.level === "error" && params.entry.source !== "network") problems.push(params.entry.text);
    if (method === "Network.requestWillBeSent") asked.push(params.request.url);
  };
  for (const part of ["Runtime", "Log", "Page", "Network"]) await send(`${part}.enable`);
  await send("Page.addScriptToEvaluateOnNewDocument", { source: WATCH });
  const size = (w, h, scale = 1) => send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: scale, mobile: false });
  const motion = (off) => send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: off ? "reduce" : "no-preference" }] });
  await size(width, height);
  await motion(calm);

  const run = async (code) => {
    const { result, exceptionDetails } = await send("Runtime.evaluate", { expression: code, awaitPromise: true, returnByValue: true });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  };
  const until = async (code, what = code) => {
    for (let n = 0; n < 100; n++) { if (await run(code).catch(() => false)) return; await sleep(80); }
    throw new Error(`never ${what}, shows: ${await run("document.body.innerText").catch(String)}`);
  };
  const page = {
    world, run, until, size, motion, send,
    async load() {
      await send("Page.navigate", { url: address });
      await until(`page.info && page.numbers && page.documents && way.answer && !page.refreshing`, "loaded");
    },
    async reload() {
      await run("void (window.old = true)");
      await send("Page.reload");
      await until(`!window.old && page.info && page.numbers && page.documents && way.answer && !page.refreshing`, "loaded again");
    },
    // Now and not in a few seconds. If the page asks by itself at that moment, its own answer is the one that counts.
    look: () => run("(async () => { let turn; do { turn = way.turn + 1; await watchWay(); } while (turn !== way.turn); })()"),
    quiet: () => until(`!page.refreshing && !document.querySelector(".flying")`, "quiet"),
    text: (selector) => run(`document.querySelector(${JSON.stringify(selector)}).innerText`),
    texts: (selector) => run(`[...document.querySelectorAll(${JSON.stringify(selector)})].map((n) => n.innerText)`),
    click: (selector) => run(`(() => { const b = document.querySelector(${JSON.stringify(selector)}); if (b.disabled || !b.offsetParent) throw new Error("not clickable"); b.click(); })()`),
    // The button with this text that can be seen.
    press: (text) => run(`(() => { const b = [...document.querySelectorAll("button")].find((b) => b.offsetParent && b.textContent.trim() === ${JSON.stringify(text)}); if (!b || b.disabled) throw new Error("not clickable: ${text}"); b.click(); })()`),
    async type(name, text) {
      await run(`(() => { const f = document.querySelector("main:not([hidden]) .open [name=${name}]"); f.focus(); f.select(); })()`);
      if (text) await send("Input.insertText", { text });
      else await page.key("Backspace");
    },
    async key(key) {
      const code = { Enter: 13, Tab: 9, Backspace: 8 }[key];
      for (const type of ["rawKeyDown", "keyUp"]) await send("Input.dispatchKeyEvent", { type, key, code: key, windowsVirtualKeyCode: code });
    },
    async admin() {
      await run(`void (location.hash = "#verwaltung")`);
      await until(`page.places && page.boxes`, "the lists");
    },
    stations: () => run(`Object.fromEntries(Object.keys(STATIONS).map((s) => [s, way.now.items.filter((i) => i.station === s).map((i) => i.name)]).filter(([, names]) => names.length))`),
    cell: (property, category) => run(`(() => { const c = placeOf(${JSON.stringify({ property, category })}).cloneNode(true); c.querySelectorAll(".plus, .tag").forEach((n) => n.remove()); return c.textContent.trim(); })()`),
    async picture(name, w = width, h = height) {
      await size(w, h);
      await sleep(150);
      await until("!document.getAnimations().some((a) => a instanceof CSSTransition)", "still");
      const wide = await run("document.documentElement.scrollWidth - innerWidth");
      assert(wide <= 0, `${name}: ${wide} px too wide at ${w}`);
      if (pictures) {
        const { data } = await send("Page.captureScreenshot", { format: "png" });
        writeFileSync(join(pictures, `${name}-${w}.png`), Buffer.from(data, "base64"));
      }
      await size(width, height);
    },
    async close() {
      await world.opened();
      const own = new URL(address).origin;
      assert.deepEqual(problems, [], "errors in the page");
      assert.deepEqual(errors, [], "errors in the server");
      assert.deepEqual(asked.filter((url) => !url.startsWith(own) && !/^(blob|data|about):/.test(url)), [], "requests to others");
    },
    async end() {
      const gone = Promise.all([python, edge].map((child) => new Promise((done) => (child.exitCode === null ? child.once("exit", done) : done()))));
      python.stdin.end();
      send("Browser.close");
      await Promise.race([gone, sleep(5000)]);
      edge.kill();
      python.kill();
      await sleep(200);
      rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
    },
  };
  return page;
}

/** What the page shows is what the server counts, cell by cell. */
async function sameNumbers(page) {
  await page.quiet();
  const sums = await page.world.sums();
  const german = (text) => text.replace(".", ",").replace(/\B(?=(\d{3})+,)/g, ".");
  for (const row of sums.properties) for (const [category, amount] of Object.entries(row.amounts))
    assert.equal(await page.cell(row.property, category), german(amount), `${row.property}, ${category}`);
}

/** A document that the page sees in the queue of the reader. */
async function queued(page, name, more = {}) {
  const number = await page.world.store({ name, ...more });
  await page.look();
  return number;
}

async function finish(page, number, sender, result = {}) {
  await page.world.read({ number, sender });
  await page.world.judge({ number, ...result });
}

const HOUSE = "Lindenstraße 12", REPAIR = "Vermietung Instandhaltung";
const scenes = {
  async "one file passes all stations as one sheet and flies to its cell"(page) {
    const { world } = page;
    await world.landlord();
    await page.load();
    const before = await page.cell(HOUSE, REPAIR);
    assert.equal(await page.run(`document.getElementById("way").hidden`), true);
    assert.match(await page.text("#version"), /^Version \d+\.\d+\.\d+$/);
    await page.size(1320, 480);
    assert.equal(await page.run("document.documentElement.scrollHeight > innerHeight"), true);
    for (const end of [0, 9999]) // the page is longer than the window, the version stays in sight
      assert.equal(await page.run(`scrollTo(0, ${end}), document.getElementById("version").getBoundingClientRect().bottom <= innerHeight`), true, `version at ${end}`);
    await page.run("scrollTo(0, 0)");
    await page.size(1320, 1000);
    await world.drop({ name: "rechnung-elektro.pdf" });
    await page.look();
    assert.deepEqual(await page.stations(), { eingang: ["rechnung-elektro.pdf"] });
    await page.run(`void (window.first = document.querySelector(".leaf"))`);
    assert.equal(await page.text("#way h2"), "Ein Beleg ist unterwegs");
    await world.task({ name: "rechnung-elektro.pdf", status: "started" });
    await page.look();
    assert.deepEqual(await page.stations(), { archiv: ["rechnung-elektro.pdf"] });
    await page.picture("1-archiv");
    const number = await queued(page, "rechnung-elektro.pdf");
    assert.deepEqual(await page.stations(), { ki: ["rechnung-elektro.pdf"] });
    await world.reader({ number });
    await page.look();
    assert.equal(await page.text("#doing"), "rechnung-elektro.pdf wird von der KI gelesen.\nAbsender, Betrag, Art");
    await page.picture("2-ki");
    await world.read({ number, sender: "Elektro Beispiel GmbH" });
    await page.look();
    assert.deepEqual(await page.stations(), { pruefung: ["Elektro Beispiel GmbH"] });
    await world.judge({ number });
    await page.look();
    assert.deepEqual(await page.stations(), { fertig: ["Elektro Beispiel GmbH"] });
    assert.equal(await page.run(`document.querySelectorAll(".track .leaf").length === 1 && document.querySelector(".leaf") === first`), true, "another sheet");
    await page.until("flights.length === 1", "flew");
    await sleep(500);
    await page.picture("3-flug");
    await page.until("plus.length === 1", "landed");
    assert.deepEqual(await page.run("plus"), ["+386,75"]);
    await page.picture("4-gelandet");
    assert.notEqual(await page.cell(HOUSE, REPAIR), before);
    await sameNumbers(page);
    assert.equal(await page.text("#ended li"), "Elektro Beispiel GmbH\n386,75 €\nzählt mit bei Lindenstraße 12");
    assert.equal(await page.text("#way h2"), "Alles ist durch");

    await page.reload();
    await page.look();
    await page.quiet();
    assert.deepEqual(await page.run("[flights.length, plus.length]"), [0, 0], "something flew after loading the page again");
    // Somebody renames the property, then even takes the state away: it comes back to "Fertig", but no sum grows.
    await world.rename({ old: HOUSE, new: `"]<b>` });
    await page.look();
    await sameNumbers(page);
    assert.match(await page.text("#ended li"), /zählt mit bei "\]<b>$/);
    await world.read({ number, sender: "Elektro Beispiel GmbH" });
    await page.run("loadNumbers()");
    assert.deepEqual(await page.run("[flights.length, plus.length]"), [0, 0]);
    assert.equal(await page.run(`document.querySelector("#table b")`), null);
  },

  async "a property with a strange name gets its invoice"(page) {
    const { world } = page;
    await world.landlord();
    await world.rename({ old: HOUSE, new: `"]<b>` });
    await page.load();
    const number = await queued(page, "a.pdf");
    await finish(page, number, "Elektro Beispiel GmbH", { place: `"]<b>` });
    await page.look();
    await page.until("plus.length === 1", "landed");
    assert.equal(await page.run("flights.length"), 1);
    await sameNumbers(page);
  },

  async "a property is changed in its place, and everything follows"(page) {
    const { world } = page;
    await world.landlord();
    await page.load();
    const before = await page.cell(HOUSE, REPAIR);
    await page.admin();
    assert.match(await page.text("#places li"), /^Lindenstraße 12\nnoch keine Nummern, \d+ Belege\nBearbeiten$/);
    await page.click("#places button");
    assert.match(await page.text("#places li.open"), /\d+ Belege gehören zu dieser Immobilie\. Sie behalten sie auch unter einem neuen Namen\./);
    await page.type("name", "Haus am Park");
    await page.type("numbers", "DL-000111, ");
    await page.key("Enter");
    await page.type("numbers", "WEG-12");
    await page.key("Tab");
    await page.type("numbers", "KASSE-778"); // nobody has to know about the Enter key
    assert.deepEqual(await page.texts("#places .chips > span"), ["Lindenstraße 12\n×", "DL-000111\n×", "WEG-12\n×"]);
    await page.run(`document.querySelector('[aria-label="WEG-12 entfernen"]').click()`);
    await page.picture("9-bearbeiten");
    await page.picture("9-bearbeiten", 390, 900);
    await page.click("#places .bottom .pri");
    await page.until(`!page.open && $("places").innerText.startsWith("Haus am Park\\nLindenstraße 12, 2 Nummern")`, "saved");
    assert.equal(await page.run(`document.activeElement.getAttribute("aria-label")`), "Bearbeiten: Haus am Park");
    await page.until(`/neu zugeordnet\\. Der Belegleser wird noch angepasst/.test(document.querySelector("[data-job=uebernehmen]").innerText)`, "says it goes on");
    await page.until(`/Gespeichert und übernommen/.test(document.querySelector("[data-job=uebernehmen]").innerText)`, "applied");
    const [house] = (await world.listed()).objekte;
    assert.deepEqual([house.name, house.adressen, house.kennungen, house.archiv], ["Haus am Park", [HOUSE], ["DL-000111", "KASSE-778"], "opt0"]);
    await page.run(`location.hash = ""`);
    await page.until(`!page.refreshing && $("table").innerText.includes("Haus am Park")`, "in the table");
    assert.equal(await page.cell("Haus am Park", REPAIR), before);
    await sameNumbers(page);
  },

  async "mistakes in a form stand below their field"(page) {
    const { world } = page;
    await world.landlord();
    await page.load();
    await page.admin();
    await page.click("#new-place");
    await page.click("#places .bottom .pri");
    await page.until(`document.querySelector("#places .err:not([hidden])")`, "said");
    assert.deepEqual(await page.texts("#places .err:not([hidden])"), ["Bitte einen Namen eingeben."]);
    assert.equal(await page.run("document.activeElement.name"), "name");
    await page.type("name", "Gartenhaus");
    await page.type("numbers", "12");
    await page.click("#places .bottom .pri");
    await page.until(`/mindestens 5 Zeichen/.test($("places").innerText)`, "number too short");
    assert.equal(await page.run("document.activeElement.name"), "numbers");
    await page.picture("10-fehler");
    await page.type("numbers", "");
    await page.click("#places .bottom .pri");
    await page.until(`/Ohne Hausnummer kann es Verwechslungen geben/.test($("places").innerText)`, "asked");
    await page.type("place", "12345 Musterstadt"); // another change asks again
    await page.click("#places .bottom .pri");
    await sleep(300);
    assert.equal((await world.listed()).objekte.length, 4);
    await page.click("#places .bottom .pri");
    await page.until(`!page.open && $("places").innerText.includes("Gartenhaus")`, "saved");
    assert.deepEqual((await world.listed()).objekte[4], { name: "Gartenhaus", adressen: ["Gartenhaus"], ort: "12345 Musterstadt" });
    // Cancel changes nothing. What somebody else has saved meanwhile is not overwritten.
    await page.until(`!page.jobs.current`, "applied");
    await page.click("#places button");
    await page.type("name", "Verworfen");
    await page.press("Abbrechen");
    assert.equal(await page.run(`!page.open && !$("places").innerText.includes("Verworfen")`), true);
    await page.click("#places button");
    await world.rename({ old: HOUSE, new: "Lindenhaus" });
    await page.type("name", "Mein Name");
    await page.click("#places .bottom .pri");
    await page.until(`!page.open && $("places").innerText.startsWith("Lindenhaus")`, "the new one");
    assert.match(await page.text("#note"), /inzwischen woanders geändert/);
    assert.equal((await world.listed()).objekte[0].name, "Lindenhaus");
  },

  async "a deleted property keeps its documents"(page) {
    const { world } = page;
    await world.landlord({ waiting: true });
    await page.load();
    const before = await page.cell(HOUSE, REPAIR);
    await page.admin();
    await page.click("#places button");
    await page.press("Immobilie löschen");
    assert.match(await page.text("#places .sure"), /^Neue Belege werden ihr nicht mehr zugeordnet\. Ihre \d+ Belege behalten sie und zählen weiter\./);
    assert.equal(await page.run("document.activeElement.textContent"), "Doch nicht");
    await page.picture("11-loeschen");
    await page.press("Doch nicht");
    assert.equal(await page.run(`document.querySelector(".sure").hidden`), true);
    assert.equal((await world.listed()).objekte.length, 4);
    await page.press("Immobilie löschen");
    await page.press("Ja, löschen");
    await page.until(`!page.open && !$("places").innerText.includes("${HOUSE}")`, "gone");
    await page.until(`!page.jobs.current && !page.refreshing`, "applied");
    assert.equal(await page.cell(HOUSE, REPAIR), before);
    assert.equal(await page.run(`page.choices.properties.includes("${HOUSE}")`), false, "still offered");
    await page.run(`location.hash = ""`);
    await sameNumbers(page);
  },

  async "an unknown house is offered and created with one click"(page) {
    const { world } = page;
    const letter = (lines) => ["Dachdeckerei Beispiel GmbH, Am Werkhof 3, 54321 Beispielhausen", "Max Mustermann", "Musterweg 1", "12345 Musterstadt",
      "Rechnung 2025-118", ...lines, "Dach ausgebessert 1.000,00 EUR", "19 % MwSt. 190,00 EUR", "Gesamtbetrag 1.190,00 EUR"].join("\n");
    const open = async (name, lines, result = {}) => {
      const number = await world.store({ name, text: letter(lines) });
      await finish(page, number, "Dachdeckerei Beispiel GmbH", { status: "prüfen", place: null, gross: "1190.00",
        reason: "Keine Ihrer vermieteten Immobilien steht im Text. Für welche ist der Beleg?", ...result });
      return number;
    };
    await world.landlord();
    await open("eins.pdf", ["Bauvorhaben: Bergstraße 7, 12345 Musterstadt"]);
    await page.load();
    // Without the own address the own home could be offered.
    assert.match(await page.text("#hit"), /Wo wohnen Sie selbst\?\n+Eigene Adresse eintragen$/);
    assert.equal(await page.run(`$("reason").hidden`), true);
    await page.picture("14-wo-wohnen-sie");
    await page.click("#hit button");
    await page.until(`document.activeElement.name === "own"`, "the form for it");
    assert.equal(await page.run(`$("eigene").getBoundingClientRect().top < innerHeight`), true);
    await page.type("own", "Musterweg 1");
    await page.click("#own .pri");
    await page.until(`page.choices.suggestions.length === 1`, "found");
    assert.match(await page.text("#places li.sug"), /^Bergstraße 7, 12345 Musterstadt\nSteht auf einem Beleg von Dachdeckerei Beispiel GmbH und fehlt in Ihrer Liste\.\nAnlegen\nNicht meine$/);
    await page.picture("15-vorschlag");
    await page.until(`!page.jobs.current`, "applied");

    // The reader does not know these houses either and has taken two of the bills for one at home.
    const home = (house) => ({ category: "Handwerker und Haushalt", reason: `Im Text steht ${house}. Diese Immobilie fehlt in Ihrer Liste.` });
    await open("zwei.pdf", ["Objekt: Bergstr. 7, 12345 Musterstadt"], home("Bergstr. 7"));
    await open("drei.pdf", ["Bauvorhaben: Am Sonnenhang 4", "Zählernummer: 88-1234567"]);
    await open("vier.pdf", ["Baustelle: Talstraße 9, 12345 Musterstadt"], home("Talstraße 9"));
    await page.run(`location.hash = ""; refresh()`);
    await page.until(`page.documents.length === 4 && page.choices.suggestions.length === 3`, "three houses");
    assert.deepEqual((await page.text("#hit")).split(/\n+/), ["Diese Immobilie fehlt noch in Ihrer Liste. Gehört sie Ihnen und ist vermietet?", "Bergstraße 7", "12345 Musterstadt",
      "Im Beleg steht: Bauvorhaben: Bergstraße 7, 12345 Musterstadt", "Steht auf 2 Belegen.", "Als Immobilie anlegen", "Vorher ändern", "Nicht meine"]);
    await page.look();
    await page.picture("16-karte");
    await page.picture("16-karte", 390, 900);
    const counted = await page.run("page.numbers.counted");
    const show = (title) => page.run(`openDocument(page.documents.find((d) => d.title.startsWith("${title}")))`);
    await show("zwei");
    assert.equal(await page.run(`!$("hit").hidden && $("reason").hidden`), true, "the card says it already");
    await page.press("Als Immobilie anlegen");
    await page.until(`/^Bergstraße 7 ist angelegt\\. Ihre Belege werden jetzt zugeordnet\\./.test($("done").innerText)`, "told");
    await page.until(`page.documents.length === 3 && page.numbers.counted === ${counted + 1}`, "the first one counts");
    assert.equal(await page.cell("Bergstraße 7", REPAIR), "1.190,00");
    // The other one is open and shows what is left to do, as nobody has typed anything.
    await page.until(`$("form").property.value === "Bergstraße 7" && $("hit").hidden`, "it has its house");
    assert.match(await page.text("#reason"), /^Im Text steht „Bergstraße 7“, aber die Kategorie gehört nicht zu einer vermieteten Immobilie\.$/);
    assert.deepEqual((await world.listed()).objekte.at(-1), { name: "Bergstraße 7", adressen: ["Bergstraße 7"], ort: "12345 Musterstadt" });

    // Without a post code the form comes first, with the numbers of the document to choose from.
    await page.until(`!page.jobs.current && !page.refreshing`, "applied");
    await show("drei");
    assert.deepEqual((await page.text("#hit")).split(/\n+/), ["Diese Immobilie fehlt noch in Ihrer Liste. Gehört sie Ihnen und ist vermietet?", "Am Sonnenhang 4",
      "Im Beleg steht: Bauvorhaben: Am Sonnenhang 4", "Als Immobilie anlegen", "Vorher ändern", "Nicht meine"]);
    await page.press("Als Immobilie anlegen");
    await page.until(`page.open && document.querySelector(".offer")`, "the form");
    await page.press("+ Zählernummer 88-1234567");
    assert.deepEqual(await page.texts("#places .chips > span"), ["Am Sonnenhang 4\n×", "88-1234567\n×"]);
    assert.equal(await page.run(`document.querySelector(".offer").hidden`), true);
    await page.picture("17-vorher-aendern");
    await page.type("place", "12345 Musterstadt");
    await page.click("#places .bottom .pri");
    await page.until(`document.querySelectorAll("#places .sug").length === 1`, "in the list and no suggestion any more");
    assert.deepEqual((await world.listed()).objekte.at(-1), { name: "Am Sonnenhang 4", adressen: ["Am Sonnenhang 4"], ort: "12345 Musterstadt", kennungen: ["88-1234567"] });
    await page.until(`!page.jobs.current && !page.refreshing && page.documents.length === 2`, "applied");
    await show("zwei");
    await page.run(`$("form").gross.value = "1.200,00"`);
    const all = await page.run("page.numbers.counted");
    await page.run(`[...document.querySelectorAll("#places .sug")].find((li) => li.innerText.startsWith("Talstraße 9")).lastElementChild.click()`);
    await page.until(`!page.choices.suggestions.length`, "refused");
    assert.deepEqual((await world.listed()).nicht_meine, ["Talstraße 9"]);
    await page.until(`page.documents.length === 1 && page.numbers.counted === ${all + 1}`, "a private bill after all, so it counts");
    assert.equal(await page.run(`$("form").gross.value`), "1.200,00", "what somebody types stays");
  },

  async "a newer version is offered, loaded and started with one click"(page) {
    const { world } = page;
    await world.landlord();
    await page.load();
    await page.admin();
    assert.equal(await page.run(`$("programm").hidden && $("newer").hidden`), true, "only a program from a setup file has updates");
    await world.release({ answers: false });
    await page.reload();
    await page.admin();
    await page.until(`/Verbindung zum Internet/.test($("release").innerText)`, "told that the look did not work");
    assert.equal(await page.run(`$("newer").hidden`), true);
    await world.release({ version: "falsch" });
    await page.press("Nach neuer Version suchen");
    await page.until(`/nicht echt oder beschädigt/.test($("release").innerText) && $("newer").hidden`, "a forged one is named as such");
    await world.release();
    await page.press("Nach neuer Version suchen");
    await page.until(`/^Version [\\d.]+\\nDas ist die neueste. Nachgesehen heute um/.test($("release").innerText)`, "nothing new");
    await page.picture("20-neueste");
    await world.release({ version: "9.0.0", genuine: false });
    await page.press("Nach neuer Version suchen");
    await page.until(`!$("newer").hidden`, "offered");
    await page.run(`void (location.hash = "#start")`);
    await page.until(`!$("start").hidden`, "start");
    await page.picture("21-hinweis");
    await page.picture("21-hinweis", 390, 800);
    await page.press("Version 9.0.0 ist da");
    await page.until(`!$("verwaltung").hidden && $("programm").getBoundingClientRect().top < innerHeight`, "in view");
    assert.equal(await page.run(`$("release").querySelector("a").href`), "https://beispiel.test/neu");
    await page.picture("22-neue-version");
    await page.picture("22-neue-version", 390, 800);
    await page.press("Jetzt aktualisieren");
    await page.until(`/^9 von 13 MB geladen/.test(document.querySelector("[data-job=aktualisieren]").innerText)`, "progress");
    assert.equal(await page.run(`$("release").querySelector("button").disabled`), true);
    await page.picture("23-laden");
    await page.until(`/wurde nicht installiert/.test(document.querySelector("[data-job=aktualisieren]").innerText)`, "failed");
    await world.release({ version: "9.0.0" });
    await page.press("Noch einmal");
    await page.until(`/Das Fenster öffnet sich gleich/.test(document.querySelector("[data-job=aktualisieren]").innerText)`, "done");
    await page.picture("24-installiert");
  },
  async "own address and mailbox"(page) {
    const { world } = page;
    await world.landlord();
    await page.load();
    await page.admin();
    assert.equal(await page.text("#own li"), "Wo wohnen Sie selbst?\nNoch nicht eingetragen\nEintragen");
    await page.click("#own button");
    await page.type("own", HOUSE);
    await page.click("#own .pri");
    await page.until(`/steht schon bei einer Immobilie/.test($("own").innerText)`, "refused");
    await page.type("own", "Musterweg 1");
    await page.picture("12-eigene");
    await page.click("#own .pri");
    await page.until(`/^Musterweg 1\\nNicht vermietet/.test($("own").innerText)`, "saved");
    assert.deepEqual((await world.listed()).eigene_adressen, ["Musterweg 1"]);
    await page.until(`page.boxes`, "mailboxes");
    assert.match(await page.text("#boxes li"), /^belege@musterstadt\.example\nGMX/);
    await page.press("Trennen");
    assert.match(await page.text("#boxes .sure"), /^Neue Rechnungen aus belege@musterstadt\.example kommen dann nicht mehr\. Ihre Belege bleiben\./);
    await page.picture("13-trennen");
    await page.press("Doch nicht");
    await page.press("Trennen");
    await page.press("Ja, trennen");
    await page.until(`/Das Postfach ist getrennt/.test($("postfaecher").innerText)`, "gone");
    assert.equal(await page.run(`$("boxes").children.length === 0 && !$("no-boxes").hidden && !$("new-box").hidden`), true);
  },

  async "one that needs a look ends at its row of the list"(page) {
    const { world } = page;
    await page.load();
    assert.equal(await page.text("#headline"), "Hier ist noch kein Beleg");
    const number = await queued(page, "scan-0031.pdf");
    assert.equal(await page.text("#headline"), "Die ersten Belege sind unterwegs");
    await finish(page, number, "Schornsteinfeger Muster", { status: "prüfen", place: null, reason: "Es ist nicht klar, zu welcher Immobilie der Beleg gehört." });
    await page.look();
    await page.until(`flights.length === 1 && document.querySelector("#list li.fresh")`, "at its row");
    assert.equal(await page.text("#headline"), "Ein Beleg braucht einen Blick von Ihnen");
    assert.equal(await page.text("#at-fertig small"), "einer braucht Ihren Blick");
    await page.picture("5-blick");
    // The decision of the person changes the sums at once, nothing flies.
    await page.click("#ended .link");
    await page.run(`(() => { $("form").property.value = ${JSON.stringify(HOUSE)}; $("form").requestSubmit(); })()`);
    await page.until("!page.documents.length", "decided");
    await page.look();
    await sameNumbers(page);
    assert.deepEqual(await page.run("[flights.length, plus.length]"), [1, 0]);
    assert.equal(await page.text("#headline"), "Alles erledigt, ein Beleg zählt für 2025");
  },

  async "each reason has one row, and nothing is called done meanwhile"(page) {
    const { world } = page;
    await world.landlord();
    for (const name of ["a.pdf", "b.pdf", "c.pdf"]) await world.store({ name });
    await world.reader({ paused: 4 });
    await page.load();
    assert.equal((await page.texts("#halted li")).length, 1);
    assert.match(await page.text("#halted li"), /^a\.pdf und 2 weitere warten: Das Sprachmodell antwortet nicht\. Nächster Versuch um \d\d:\d\d Uhr\.\s+Neu starten$/);
    assert.equal(await page.text("#at-ki small"), "3 hängen");
    await world.drop({ name: "alles.zip" });
    await world.task({ name: "kaputt.pdf", status: "failure", folder: false });
    await page.look();
    assert.deepEqual((await page.texts("#halted li b")).sort(), ["a.pdf und 2 weitere", "alles.zip", "kaputt.pdf"]);
    assert.equal(await page.text("#way h2"), "5 Belege kommen nicht weiter");
    await page.picture("6-haengt");
    // What the person closes stays closed in this browser.
    await page.run(`[...document.querySelectorAll("#halted button")].find((b) => b.textContent === "Schließen").click()`);
    assert.equal(await page.text("#way h2"), "4 Belege kommen nicht weiter");
    await page.reload();
    assert.equal((await page.texts("#halted li")).length, 2);
    assert.equal((await page.stations()).archiv, undefined);
    assert.match(await page.text("#headline"), /^\d+ Belege zählen für 2025$/);
    await page.click("#at-ki");
    assert.equal((await page.texts("#about li b")).length, 3);
    assert.match(await page.text("#about"), /Das Sprachmodell auf diesem PC/);
    await page.picture("7-station");
    await page.click("#about .link");
    assert.equal(await page.run(`$("now").hidden`), false);
  },

  async "a file from the browser is the same sheet in the archive"(page) {
    const { world } = page;
    await page.load();
    await page.run(`addFiles([new File(["x"], "a.pdf"), new File(["x"], "b.zip"), new File(["x"], "c.zip"), new File(["x"], "<img src=x>.pdf")])`);
    await page.until(`way.sending.every((f) => f.state === "stuck") && way.now.at.archiv === 2`, "adopted");
    assert.deepEqual(await page.texts("#halted li b"), ["b.zip und ein weiterer"]);
    assert.equal(await page.run(`document.querySelectorAll(".track .leaf").length`), 4);
    await page.click("#halted button");
    assert.equal(await page.run(`$("halted").hidden`), true);
    await page.click("#at-archiv");
    assert.deepEqual((await page.texts("#about li b")).sort(), ["_img src=x_.pdf", "a.pdf"]);
    assert.equal(await page.run(`document.querySelector("img[src=x]")`), null);
    await world.task({ name: "a.pdf", status: "failure", folder: false, duplicate_of: 3 });
    await page.look();
    assert.match(await page.text("#at-fertig"), /1 fertig/);
  },

  async "names of strangers stay text"(page) {
    const number = await page.world.store({ name: "<img src=x onerror=alert(1)>.pdf" });
    await page.world.reader({ number });
    await page.load();
    assert.match(await page.text("#doing"), /^<img src=x onerror=alert\(1\)>\.pdf wird von der KI gelesen/);
    assert.equal(await page.run(`document.querySelector(".way img")`), null);
  },

  async "200 documents stay readable"(page) {
    const { world } = page;
    await world.landlord();
    const first = await world.store({ name: "beleg-1.pdf" });
    for (let n = 2; n <= 200; n++) await world.store({ name: `beleg-${n}.pdf`, task: false });
    await world.reader({ number: first });
    for (let n = 0; n < 9; n++) await world.drop({ name: `foto-${n}.jpg` });
    await page.load();
    assert.equal(await page.text("#way h2"), "209 Belege sind unterwegs");
    assert.equal(await page.text("#at-ki small"), "199 warten");
    assert.deepEqual(await page.texts(".more-of"), ["+3", "+194"]);
    assert.equal(await page.run(`Math.max(...Object.keys(STATIONS).map((s) => [...way.sheets.values()].filter((n) => n.dataset.station === s).length))`), 6);
    await page.picture("8-viele");
    await page.picture("8-viele", 390, 800);
    await page.click("#at-ki");
    assert.match(await page.text("#about"), /und 192 weitere$/);
  },

  async "the same numbers without movement"(page) {
    const { world } = page;
    await world.landlord();
    await page.load();
    const number = await queued(page, "a.pdf");
    await finish(page, number, "Elektro Beispiel GmbH");
    await page.look();
    await page.until("plus.length === 1", "shown");
    assert.equal(await page.run("flights.length"), 0);
    await sameNumbers(page);
    // and with a page that was hidden meanwhile
    await page.motion(false);
    const second = await queued(page, "b.pdf");
    await page.run(`void (Object.defineProperty(document, "hidden", { configurable: true, get: () => window.away }), window.away = true, dispatchEvent(new Event("visibilitychange")))`);
    await finish(page, second, "Elektro Beispiel GmbH");
    await page.run(`void (window.away = false, dispatchEvent(new Event("visibilitychange")))`);
    await page.until(`way.now.at.fertig === 2`, "back");
    await sameNumbers(page);
    // and for another year
    const third = await queued(page, "c.pdf");
    await finish(page, third, "Elektro Beispiel GmbH", { year: 2024 });
    await page.look();
    await sameNumbers(page);
    assert.deepEqual(await page.run("[flights.length, plus.length]"), [0, 1]);
    assert.match(await page.text("#ended li"), /Steuerjahr 2024$/);
  },

  async "twenty at once, and a table outside the window"(page) {
    const { world } = page;
    await page.load();
    const numbers = [];
    for (let n = 0; n < 20; n++) numbers.push(await world.store({ name: `${n}.pdf` }));
    await page.look();
    for (const number of numbers) await finish(page, number, "Elektro Beispiel GmbH", { gross: "10.01" });
    await page.look();
    await page.until("plus.length === 1", "landed");
    assert.deepEqual(await page.run("[flights.length, plus[0]]"), [5, "+200,20"]);
    await sameNumbers(page);
    await page.size(1320, 430);
    const number = await queued(page, "x.pdf");
    await finish(page, number, "Elektro Beispiel GmbH");
    await page.look();
    await page.until("plus.length === 2", "shown");
    assert.equal(await page.run("flights.length"), 5);
    await sameNumbers(page);
  },

  async "a click on Excel writes the overview and opens it"(page) {
    const { world } = page;
    await world.landlord();
    await page.load();
    await page.click("#excel");
    await page.until(`document.querySelector("#excel small").textContent === "wird geschrieben"`);
    await page.until(`!page.excel`, "written");
    for (let n = 0; n < 50 && !(await world.opened()).length; n++) await sleep(50);
    assert.deepEqual(await world.opened(), ["Steuer-2025.xlsx"]);
    await page.until(`/\\d\\d:\\d\\d$/.test($("excel").innerText)`, "the time of the file"); // the page asks for it after the task
    // While another task runs it comes afterwards. A year without documents says so.
    await page.run(`localStorage.setItem("jahr", 2024)`);
    const number = await queued(page, "a.pdf");
    await finish(page, number, "Elektro Beispiel GmbH", { year: 2024 });
    await page.look();
    await page.until("page.numbers.year === 2024", "the other year");
    await page.run(`startJob("sichern")`);
    await page.click("#excel");
    await page.until(`document.querySelector("#excel small").textContent === "kommt gleich"`);
    assert.match(await page.text("#done"), /Die Excel-Übersicht für 2024 kommt, sobald die Sicherung fertig ist\./);
    await page.until(`!page.excel && /noch keinen geprüften Beleg/.test($("done").innerText)`, "said why"); // the stand-in writes only 2025
  },

  async "without the archive the files in the folder are still shown"(page) {
    const { world } = page;
    await world.landlord();
    await page.load();
    await world.drop({ name: "a.pdf" });
    await world.down();
    await page.look();
    assert.equal(await page.text("#headline"), "Das Archiv antwortet nicht");
    assert.match(await page.text("#halted li"), /^a\.pdf: Das Archiv antwortet nicht\./);
    await world.down({ off: false });
    await page.look();
    await page.until(`!$("table").hidden && !$("drop").hidden`, "back");
    assert.equal(await page.text("#doing"), "Neue Belege sind da und werden gleich übernommen.");
    await world.drop({ name: "b.pdf", minutes: 3 });
    await page.look();
    assert.equal(await page.text("#doing"), "b.pdf liegt noch im Eingang, das Archiv holt sie in höchstens fünf Minuten.");
  },
};

async function play([name, scene]) {
  const start = Date.now();
  const page = await open({ calm: name === "the same numbers without movement" });
  try {
    await scene(page);
    await page.close();
    console.log(`ok      ${name} (${((Date.now() - start) / 1000).toFixed(1)} s)`);
    return 0;
  } catch (error) {
    console.log(`FAILED  ${name}\n        ${error.stack}`);
    return 1;
  } finally {
    await page.end();
  }
}

const queue = Object.entries(scenes).filter(([name]) => name.includes(only));
assert(queue.length, "no such scene");
const next = async () => { let failed = 0; while (queue.length) failed += await play(queue.shift()); return failed; };
const failed = (await Promise.all(Array.from({ length: AT_ONCE }, next))).reduce((a, b) => a + b);
process.exit(failed ? 1 : 0);
