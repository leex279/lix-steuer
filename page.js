const $ = (id) => document.getElementById(id);
const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;

// The recording plays only while it is in sight. Whoever wants no movement sees its picture. A click opens the film in its place.
{
  const loop = $("loop"), film = $("film"), halt = $("halt"), play = $("play");
  if (matchMedia("(max-width: 44rem)").matches) {
    Object.assign(loop, { width: 1080, height: 1086, poster: "assets/weg-schmal.webp" });
    loop.querySelector("source").src = "assets/weg-schmal.mp4";
    loop.load();
  }
  let stopped = calm;
  const say = () => { halt.textContent = stopped ? "Abspielen" : "Anhalten"; };
  const go = (seen) => { !seen || stopped || loop.hidden ? loop.pause() : loop.play().catch(() => { stopped = true; say(); }); };
  halt.hidden = play.hidden = false;
  say();
  halt.onclick = () => { stopped = !stopped; say(); go(true); };
  new IntersectionObserver(([e]) => go(e.isIntersecting), { threshold: .15 }).observe(loop);
  play.onclick = () => {
    loop.hidden = true;
    film.hidden = false;
    go(false);
    $("note").textContent = "Stimme und Bilder im Film sind mit KI erzeugt.";
    film.scrollIntoView({ block: "center" });
    film.play().catch(() => {});
    film.focus({ preventScroll: true });
  };
}

// The sheet stands at the station that the reader is looking at.
{
  const stops = [...document.querySelectorAll("a.stop")], scenes = stops.map((s) => document.querySelector(s.hash)), leaf = $("leaf"), rail = $("rail");
  let at = -1;
  const look = () => {
    const edge = rail.offsetHeight + (innerHeight - rail.offsetHeight) * .42;
    const now = Math.max(0, scenes.findLastIndex((s) => s.getBoundingClientRect().top + parseFloat(getComputedStyle(s).paddingTop) < edge));
    if (now === at) return;
    at = now;
    leaf.style.left = `${10 + 20 * at}%`;
    leaf.classList.toggle("good", at === 4);
    stops.forEach((s, i) => { s.classList.toggle("on", i === at); s.classList.toggle("been", i < at); });
  };
  // A second click while the page still glides gets lost in Chrome, so the jump is made here.
  stops.forEach((s, i) => s.addEventListener("click", (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    scrollTo({ top: scrollY });
    history.replaceState(null, "", s.hash);
    scenes[i].tabIndex = -1;
    scenes[i].focus({ preventScroll: true });
    requestAnimationFrame(() => scenes[i].scrollIntoView());
  }));
  addEventListener("scroll", look, { passive: true });
  addEventListener("resize", look);
  look();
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
