const $ = (id) => document.getElementById(id);
document.documentElement.classList.add("js");
const calm = matchMedia("(prefers-reduced-motion: reduce)");

// The film: the cut-open house is the cover. A click opens the player in full width.
{
  const video = $("video"), cover = $("play"), bar = $("chapters"), hero = document.querySelector(".hero"), END = 382.4;
  const list = [[0, "Was ist LIX?"], [34.2, "Das Haus"], [90.8, "Einrichten"], [122.9, "Vier Wege hinein"], [151.8, "Eine Rechnung"], [213.2, "Im Zweifel: prüfen"], [250.5, "Excel"], [273.1, "Chat"], [314.6, "Sicherung"], [331.8, "Test und Grenzen"], [360.2, "Das ganze Haus"]];
  const until = (i) => list[i + 1]?.[0] ?? END;
  const name = document.createElement("p");
  const start = (at) => {
    const open = () => { cover.hidden = true; hero.classList.add("playing"); };
    if (!cover.hidden) document.startViewTransition && !calm.matches ? document.startViewTransition(open) : open();
    if (at !== undefined) {
      const jump = () => { video.currentTime = at; };
      video.readyState ? jump() : video.addEventListener("loadedmetadata", jump, { once: true });
    }
    video.play().catch(() => {});
    video.focus({ preventScroll: true });
  };
  const say = (i) => { name.textContent = `${i + 1}. ${list[i][1]}`; };
  const current = () => list.findLastIndex(([at]) => video.currentTime >= at - .05);
  const rest = () => { cover.hidden ? say(current()) : name.textContent = "11 Kapitel zum Anklicken"; };
  const buttons = list.map(([at, title], i) => {
    const b = document.createElement("button");
    b.type = "button";
    b.setAttribute("aria-label", `Kapitel ${i + 1}: ${title}`);
    b.style.setProperty("--len", Math.round(until(i) - at));
    b.append(document.createElement("i"));
    b.onclick = () => start(at + .05);
    b.onmouseenter = b.onfocus = () => say(i);
    b.onmouseleave = b.onblur = rest;
    return b;
  });
  bar.append(...buttons, name);
  cover.hidden = bar.hidden = false;
  rest();
  cover.onclick = () => start();
  video.addEventListener("timeupdate", () => {
    buttons.forEach((b, i) => b.style.setProperty("--done", `${Math.max(0, Math.min(1, (video.currentTime - list[i][0]) / (until(i) - list[i][0]))) * 100}%`));
    if (!bar.matches(":hover")) rest();
  });
}

// The invoice shows what the step next to it is talking about.
{
  const marks = [...document.querySelectorAll(".m")];
  const seen = new IntersectionObserver((all) => {
    for (const e of all) if (e.isIntersecting) marks.forEach((m) => m.classList.toggle("on", m.dataset.on.split(" ").includes(e.target.dataset.step)));
  }, { rootMargin: "-45% 0px -50% 0px" });
  document.querySelectorAll("[data-step]").forEach((s) => seen.observe(s));
}

// The house: pick a room in the picture or in the list. Numbers are percent of the picture: left, top, width, height.
{
  const doors = { archiv: [27.29, 39.28, 20.41, 19.52], umwandler: [47.96, 39.28, 12.24, 19.52], daten: [60.56, 39.28, 15.01, 19.52], leser: [27.17, 16.16, 13.44, 19.73], pruefer: [41.11, 16.16, 14.49, 19.73], chat: [56.13, 16.16, 10.97, 19.73], sicherung: [67.56, 16.16, 8.01, 19.73], keller: [27.54, 61.92, 47.62, 18.13] };
  const view = $("view"), rooms = [...$("rooms").children], pictures = {};
  const back = document.createElement("button");
  const show = () => {
    const open = rooms.find((r) => r.open)?.dataset.room;
    view.classList.toggle("open", !!open);
    if (open && !pictures[open]) {
      const i = pictures[open] = new Image(1440, 810);
      i.alt = ""; i.className = "room"; i.src = `assets/zimmer-${open}.webp`;
      view.insertBefore(i, back);
      i.decode().catch(() => {}).then(() => requestAnimationFrame(show));
    } else for (const [k, i] of Object.entries(pictures)) i.classList.toggle("on", k === open);
  };
  back.type = "button"; back.className = "back"; back.textContent = "Ganzes Haus";
  back.onclick = () => rooms.forEach((r) => { r.open = false; });
  for (const r of rooms) {
    const b = document.createElement("button"), [left, top, width, height] = doors[r.dataset.room].map((v) => `${v}%`);
    b.type = "button"; b.className = "door"; b.tabIndex = -1; b.setAttribute("aria-hidden", "true");
    b.title = r.querySelector("summary").firstChild.textContent.trim();
    Object.assign(b.style, { left, top, width, height });
    b.onclick = () => { r.open = true; };
    view.append(b);
    r.addEventListener("toggle", show);
  }
  view.append(back);
}

if (navigator.clipboard) {
  const copy = $("copy");
  copy.hidden = false;
  copy.onclick = async () => {
    await navigator.clipboard.writeText($("prompt").textContent);
    copy.textContent = "Kopiert";
    setTimeout(() => { copy.textContent = "Text kopieren"; }, 2000);
  };
}
