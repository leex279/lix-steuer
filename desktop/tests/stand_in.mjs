// Plays `steuer programm` for tests of the window. SCENE says what kind of PC it is. Everything here is made up.
import { appendFileSync, readFileSync } from "node:fs";

const what = process.argv[2], scene = process.env.SCENE, choices = JSON.parse(readFileSync(0, "utf8"));
const say = (values) => process.stdout.write(JSON.stringify(values) + "\n");
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
appendFileSync(process.env.CALLS, JSON.stringify({ what, choices }) + "\n");

const base = choices.base || "C:\\Users\\Beispiel\\Documents\\Steuer-Assistent", memory = choices.memory ?? 16;
const there = { new: ["WSL", "Ollama"], reboot: [] }[scene]; // without a list everything is there
const steps = ["Programme", "Einstellungen und Ordner", "Sprachmodelle", "Archiv", "Belegleser und Chat", "Prüfung"];
const state = {
  name: "Beispiel-Assistent", state: { started: "started", update: "outdated", daily: "ready" }[scene] || "new", steps, base,
  backup: choices.backup || "E:\\Steuer-Assistent-Sicherung", memory, model: memory < 14 ? "qwen3.5:4b" : "qwen3.5:9b",
  folders: [["Archiv", "Archiv"], ["Eingang", "Eingang"], ["Ordner für die Excel-Übersichten", "Excel-Übersichten"]].map(([label, name]) => ({ label, path: `${base}\\${name}` })),
  steuerllm: memory >= 14, licensed: Boolean(choices.steuerllm) && memory >= 14,
  notice: memory < 14 ? "SteuerLLM ist für diese Grafikkarte zu groß. Steuerfragen beantwortet das kleinere Modell Qwen." : "",
  programs: [["WSL", "https://learn.microsoft.com/windows/wsl"], ["Docker Desktop", "https://www.docker.com/products/docker-desktop"], ["Ollama", "https://ollama.com/download"]]
    .map(([name, web]) => ({ name, web, there: !there || there.includes(name) })).concat({ name: "VM-Plattform", windows: true, there: scene !== "reboot" }),
  problems: scene === "full" ? ["Eingang: Der Ordner enthält schon Dateien. Aus dem Eingang werden Dateien nach dem Archivieren entfernt. Bitte einen neuen oder leeren Ordner nehmen."] : [],
  hints: scene === "full" ? ["Sicherung und Archiv liegen auf demselben Laufwerk. Geht es kaputt, ist beides weg. Besser ist eine andere oder externe Festplatte."] : [],
};

if (scene === "offline") {
  process.stderr.write("error: Failed to fetch: `https://pypi.org/simple/httpx/`\n");
  process.exit(2);
}
if (what === "zustand") say(scene === "daily" ? { name: state.name, state: "ready", steps } : state); // short, as `_show` does it
if (what === "einrichten") {
  say({ step: steps[0], note: there ? "Windows fragt gleich, ob Änderungen erlaubt sind. Bitte mit „Ja“ bestätigen. Sehen Sie keine Frage, blinkt unten in der Taskleiste ein Symbol. Docker Desktop zeigt beim ersten Öffnen seine Nutzungsbedingungen. Bitte dort einmal zustimmen." : "" });
  await sleep(scene === "reboot" ? Number(process.env.PAUSE || 300) : 300);
  if (scene === "reboot") { say({ end: "reboot" }); process.exit(); }
  say({ step: steps[1] });
  say({ step: steps[2] });
  for (let n = 0; n <= 42; n += 14) { say({ model: state.model, done: n * 66e6, total: 6.6e9 }); await sleep(60); }
  await sleep(Number(process.env.PAUSE || 0));
  if (scene === "broken") { say({ end: "failed", text: "qwen3.5:9b konnte nicht geladen werden. Ollama meldet: Verbindung beendet. Bitte Internet und freien Speicherplatz prüfen und noch einmal starten." }); process.exit(1); }
  for (const step of steps.slice(3)) { say({ step }); await sleep(60); }
  say({ end: "done", open: scene === "open" ? ["Die letzte Sicherung ist vom 1. Dezember. Bitte die Festplatte anschließen."] : [] });
}
if (what === "oeffnen") say({ address: process.env.ADDRESS });
