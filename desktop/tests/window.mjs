// Steers the real window through every screen: node desktop/tests/window.mjs PROGRAM [FOLDER FOR PICTURES]
// PROGRAM is a debug build, because only that one accepts the stand-in for the assistant.
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync, existsSync, mkdirSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import assert from "node:assert/strict";

const [program, pictures] = process.argv.slice(2), here = import.meta.dirname, sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const temp = mkdtempSync(join(tmpdir(), "fenster-"));
if (pictures) mkdirSync(pictures, { recursive: true });

// Stands for the start page: keeps its key, links to the chat, and tries to reach the program.
const server = createServer((request, response) => response.setHeader("content-type", "text/html; charset=utf-8").end(
  `<!doctype html><title>Startseite</title><a id="chat" target="_blank" href="http://localhost:1/">Chat</a><script>localStorage.setItem("k", location.hash)</script>`));
await new Promise((ready) => server.listen(0, "127.0.0.1", ready));
const address = `http://127.0.0.1:${server.address().port}/#schluessel=beispiel`;

let running = null; // one at a time, because a second window hands over to the first
let port = 9400 + Math.floor(Math.random() * 400);
async function open(scene, more = {}) {
  const calls = join(temp, `${scene}-${++port}.jsonl`);
  const child = spawn(resolve(program), [], { env: { ...process.env, SCENE: scene, CALLS: calls, ADDRESS: address, ...more,
    STEUER_STAND_IN: join(here, "stand_in.mjs"), WEBVIEW2_USER_DATA_FOLDER: join(temp, String(port)), WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-port=${port}` } });
  running = child;
  let target;
  for (let n = 0; n < 80 && !target; n++) {
    await sleep(150);
    target = await fetch(`http://127.0.0.1:${port}/json`).then((r) => r.json()).then((all) => all.find((t) => t.type === "page" && t.url.startsWith("http")), () => null);
  }
  assert(target, "the window did not open");
  const socket = new WebSocket(target.webSocketDebuggerUrl), waiting = new Map(), problems = [];
  await new Promise((ready) => (socket.onopen = ready));
  let last = 0;
  const send = (method, params = {}) => new Promise((done) => { waiting.set(++last, done); socket.send(JSON.stringify({ id: last, method, params })); });
  socket.onmessage = ({ data }) => {
    const message = JSON.parse(data);
    if (message.id) waiting.get(message.id)(message.result || message);
    if (message.method === "Runtime.exceptionThrown") problems.push(message.params.exceptionDetails.exception?.description || message.params.exceptionDetails.text);
    if (message.method === "Log.entryAdded" && message.params.entry.level === "error") problems.push(message.params.entry.text);
  };
  await send("Runtime.enable"); await send("Log.enable"); await send("Page.enable");
  const run = async (code) => {
    const { result, exceptionDetails } = await send("Runtime.evaluate", { expression: code, awaitPromise: true, returnByValue: true });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  };
  const until = async (code, what = code) => { for (let n = 0; n < 100; n++) { if (await run(code).catch(() => false)) return; await sleep(80); } throw new Error(`${scene}: never ${what}, shows: ${await run("document.body.innerText").catch(String)}`); };
  const page = {
    run, until, problems,
    screen: (id) => until(`document.getElementById("${id}") && !document.getElementById("${id}").hidden`, id),
    text: (selector) => run(`document.querySelector(${JSON.stringify(selector)}).innerText`),
    click: (selector) => run(`(() => { const b = document.querySelector(${JSON.stringify(selector)}); if (b.disabled || !b.offsetParent) throw new Error("not clickable"); b.click(); })()`),
    calls: () => readFileSync(calls, "utf8").trim().split("\n").map((line) => JSON.parse(line)),
    async picture(name) {
      for (const [scheme, width, height, scale] of [["light", 1320, 840, 1], ["dark", 1320, 840, 1], ["light", 1280, 640, 1], ["light", 590, 560, 2]]) {
        await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: scheme }] });
        await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: scale, mobile: false });
        await sleep(120);
        assert.equal(await run("getComputedStyle(document.body).backgroundColor"), "rgb(244, 245, 247)", `${name}: not the light look with Windows in ${scheme}`);
        const wide = await run("document.documentElement.scrollWidth - innerWidth");
        assert(wide <= 0, `${name}: ${wide} px too wide at ${width}`);
        const bottom = await run(`Math.max(0, ...[...document.querySelectorAll("main:not([hidden]) .foot button")].map((b) => b.getBoundingClientRect().bottom))`);
        assert(width < 700 || bottom <= height, `${name}: the button is below the window at ${height} px`);
        const { data } = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: width < 1000 });
        if (pictures) writeFileSync(join(pictures, `${name}-${scheme}-${width}.png`), Buffer.from(data, "base64"));
      }
      await send("Emulation.clearDeviceMetricsOverride");
    },
    async close() { socket.close(); assert.deepEqual(problems, [], `${scene}: errors in the page`); },
  };
  return page;
}

const tests = {
  async "a new PC: look, change, set up, done"() {
    const page = await open("new", { PAUSE: "1500" });
    await page.screen("overview");
    assert.match(await page.text("#programs"), /^Docker Desktop wird installiert\. WSL und Ollama sind schon da\.$/);
    assert.match(await page.text("#terms"), /Bedingungen der Hersteller zu: Docker Desktop$/);
    assert.equal(await page.run(`document.getElementById("steuerllm").checked`), false);
    await page.picture("1-overview");
    await page.click("#pick-memory");
    await page.run(`(() => { const s = document.querySelector("#memory select"); s.value = "8"; s.dispatchEvent(new Event("change")); })()`);
    await page.until(`document.getElementById("licence").hidden`);
    assert.match(await page.text("#model"), /Qwen 3\.5 \(4b\), passend zu Ihrer Grafikkarte mit 8 GB/);
    await page.run(`(() => { const s = document.querySelector("#memory select"); s.value = "24"; s.dispatchEvent(new Event("change")); })()`);
    await page.until(`!document.getElementById("licence").hidden && !document.getElementById("go").disabled`);
    await page.click("#steuerllm");
    await page.until(`!document.getElementById("go").disabled`);
    await page.click("[data-show=change]");
    await page.screen("change");
    await page.picture("2-change");
    await page.click("#change [data-show=overview]");
    await page.click("#go");
    await page.screen("run");
    await page.until(`!document.getElementById("run-note").hidden`);
    await page.until(`document.getElementById("percent").textContent === "42 %"`);
    assert.match(await page.text("#amount"), /^2,8 von 6,6 GB/);
    assert.equal(await page.run(`document.querySelector("[aria-current=step]").innerText`), "Sprachmodelle");
    await page.picture("3-run");
    await page.screen("done");
    await page.picture("6-done");
    const setup = page.calls().find((call) => call.what === "einrichten").choices;
    assert.deepEqual([setup.memory, setup.steuerllm, setup.backup], [24, true, "E:\\Steuer-Assistent-Sicherung"]);
    await page.click("#passwords");
    await page.until("true");
    await page.close();
  },
  async "a folder with files cannot be used"() {
    const page = await open("full");
    await page.screen("overview");
    assert.equal(await page.run(`document.getElementById("go").disabled`), true);
    assert(await page.run(`document.getElementById("problems").getBoundingClientRect().bottom < 400`), "the reason is not in sight");
    await page.picture("1b-problem");
    await page.close();
  },
  async "a restart is needed"() {
    const page = await open("reboot", { PAUSE: "2500" });
    await page.screen("overview");
    assert.match(await page.text("#programs"), /^In Windows wird zuerst die „VM-Plattform“ eingeschaltet, danach ist ein Neustart nötig\. WSL, Docker Desktop und Ollama werden installiert\.$/);
    assert.match(await page.text("#terms"), /Bedingungen der Hersteller zu: WSL, Docker Desktop, Ollama$/);
    await page.picture("1c-new-windows");
    await page.click("#go");
    await page.screen("run");
    await page.until(`!document.getElementById("run-note").hidden`);
    await page.picture("3b-permission");
    await page.screen("reboot");
    await page.picture("4-reboot");
    await page.close();
  },
  async "a failure can be repeated"() {
    const page = await open("broken");
    await page.screen("overview");
    await page.click("#go");
    await page.screen("failed");
    assert.match(await page.text("#reason"), /Bitte Internet und freien Speicherplatz prüfen/);
    await page.picture("5-failed");
    await page.click("#again");
    await page.screen("run");
    await page.screen("failed");
    await page.click("#back");
    await page.screen("overview");
    assert.equal(page.calls().filter((call) => call.what === "einrichten").length, 2);
    await page.close();
  },
  async "no internet on the first day"() {
    const page = await open("offline");
    await page.screen("failed");
    assert.match(await page.text("#reason"), /Internetverbindung.*Failed to fetch/);
    assert.equal(await page.run(`document.getElementById("back").hidden`), true);
    await page.close();
  },
  async "after a restart it goes on by itself"() {
    const page = await open("started");
    await page.screen("done");
    assert.deepEqual(page.calls().map((call) => [call.what, Object.keys(call.choices).length]), [["zustand", 0], ["einrichten", 0]]);
    await page.close();
  },
  async "open points are shown at the end"() {
    const page = await open("open");
    await page.screen("overview");
    await page.click("#go");
    await page.screen("done");
    assert.match(await page.text("#open"), /Die letzte Sicherung/);
    await page.close();
  },
  async "an update ends on the start page"() {
    const page = await open("update");
    await page.until(`location.hostname === "127.0.0.1"`);
    assert.deepEqual(page.calls().map((call) => call.what), ["zustand", "einrichten", "oeffnen"]);
    await page.close();
  },
  async "every day: the start page, which cannot reach the program but can ask for another setup"() {
    const page = await open("daily");
    await page.until(`location.hostname === "127.0.0.1" && localStorage.getItem("k") === "#schluessel=beispiel"`);
    for (const command of ["assistant_run", "choose_folder", "plugin:dialog|open", "plugin:window|close"]) {
      const answer = await page.run(`window.__TAURI_INTERNALS__.invoke(${JSON.stringify(command)}, { what: "datei", choices: {}, title: "", options: {} }).then(() => "allowed", String)`);
      assert.match(answer, /not allowed/, command);
    }
    spawn(resolve(program), ["--neu"], { env: { ...process.env, WEBVIEW2_USER_DATA_FOLDER: join(temp, "second") } }); // what the button "Neu starten" does
    await page.until(`location.hostname === "tauri.localhost"`);
    await page.until(`location.hostname === "127.0.0.1"`);
    assert.deepEqual(page.calls().map((call) => call.what), ["zustand", "oeffnen", "zustand", "einrichten", "oeffnen"]);
    await page.run(`location.href = "http://example.com/"`);
    await sleep(500);
    assert.equal(await page.run("location.hostname"), "127.0.0.1");
    await page.close();
  },
};

let failed = 0;
assert(existsSync(program), `${program} is missing: cargo build`);
for (const [name, test] of Object.entries(tests)) {
  try { await test(); console.log(`ok      ${name}`); } catch (error) { failed++; console.log(`FAILED  ${name}\n        ${error.message}`); }
  if (running.exitCode === null && running.kill()) await new Promise((gone) => running.once("exit", gone));
}
server.close();
process.exit(failed ? 1 : 0);
