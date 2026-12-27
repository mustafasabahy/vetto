// The moving parts of the page. Nothing that is typed here leaves it.
"use strict";
const $ = (s) => document.querySelector(s), all = (s) => [...document.querySelectorAll(s)];
const BRAND = "#2a4be0", INK = "#111a3a", ORANGE = "#ffa66b", BROWN = "#3d1500";
const still = matchMedia("(prefers-reduced-motion: reduce)").matches;

// The card: three tiles, one explanation at a time.
const bugs = [
  { ask: "Can it handle 0 nights?", now: "0 nights now gets a clear error", gain: "The server stays up for everyone." },
  { ask: "What if the currency is missing?", now: "A missing currency now gets a clear error", gain: "The AI can read it and ask again." },
  { ask: "Is the price really a number?", now: "Room prices now come back as numbers", gain: "They match what the server promised.", sign: "120", label: "a number" }
];
all("[data-bug]").forEach((tile, i) => {
  const [sign, label] = tile.querySelectorAll("span"), [title, why, fix] = $(`[data-panel="${i}"]`).children;
  Object.assign(bugs[i], { tile, signOf: sign, labelOf: label, mark: tile.querySelector("svg"), panel: title.parentNode, titleOf: title, whyOf: why, fixOf: fix,
    sign: [sign.textContent, bugs[i].sign || sign.textContent], label: [label.textContent, bugs[i].label || label.textContent], title: title.textContent, why: why.textContent });
  tile.onclick = () => { stop(); show({ phase: fixed() ? "good" : "bad", shown: 3, sel: i }); };
});
let card = { phase: "bad", shown: 3, sel: 0 }, timers = [];
const fixed = () => card.phase === "good" || card.phase === "retest";
const stop = () => { timers.forEach(clearTimeout); timers = []; };
const later = (ms, next) => timers.push(setTimeout(show, ms, next));
const say = (el, text) => { if (el.textContent !== text) el.textContent = text; };

function show(next) {
  Object.assign(card, next);
  const good = card.phase === "good", testing = card.phase === "testing" || card.phase === "retest", ok = fixed();
  say($("#status"), { testing: "vetto is trying it now", retest: "Testing again after the fixes", good: "Tested again: nothing broke", bad: "3 problems found in about 15 seconds" }[card.phase]);
  say($("#badge"), testing ? "Testing…" : good ? "Ready" : "Not ready");
  $("#badge").style.background = testing ? "rgba(255, 255, 255, 0.16)" : good ? "#ffffff" : ORANGE;
  $("#badge").style.color = testing ? "#ffffff" : good ? BRAND : BROWN;
  $("#next").textContent = good ? "Play it again" : "What if we fix all three?";
  $("#arrow").style.left = `calc(${["16.2%", "50%", "83.8%"][card.sel]} - 8px)`;
  bugs.forEach((b, i) => {
    const on = card.sel === i, done = card.shown > i, [disc, sign] = b.mark.children;
    b.tile.setAttribute("aria-pressed", on);
    b.tile.classList.toggle("scan", on && !done);
    b.tile.style.background = on ? "#ffffff" : "rgba(255, 255, 255, 0.13)";
    b.tile.style.color = on ? INK : "#ffffff";
    say(b.signOf, b.sign[+ok]); say(b.labelOf, b.label[+ok]);
    b.mark.style.display = done ? "" : "none";
    b.mark.classList.add("pop");
    disc.setAttribute("fill", ok ? (on ? BRAND : "#ffffff") : ORANGE);
    sign.setAttribute("stroke", ok ? (on ? "#ffffff" : BRAND) : BROWN);
    sign.setAttribute("d", ok ? "M8 13.4l3.6 3.5L18.2 9.6" : "M13 7v7M13 18.6v.1");
    b.panel.style.visibility = on ? "visible" : "hidden";
    b.panel.style.opacity = on ? 1 : 0;
    say(b.titleOf, !done ? b.ask : ok ? b.now : b.title);
    say(b.whyOf, !done ? "vetto asks the server and checks the answer." : ok ? b.gain : b.why);
    b.fixOf.style.visibility = done ? "inherit" : "hidden";
    say(b.fixOf.firstElementChild, ok ? "Fixed" : "Fix");
  });
}
function play() {
  stop();
  if (still) return show({ phase: "bad", shown: 3, sel: 0 });
  show({ phase: "testing", shown: 0, sel: 0 });
  later(1100, { shown: 1 }); later(2500, { sel: 1 });
  later(3400, { shown: 2 }); later(4800, { sel: 2 });
  later(5700, { shown: 3, phase: "bad" }); later(7400, { sel: 0 });
}
function again() {
  stop();
  if (still) return show({ phase: "good", shown: 3, sel: 0 });
  show({ phase: "retest", shown: 0, sel: 0 });
  later(700, { shown: 1 }); later(800, { sel: 1 }); later(1500, { shown: 2 }); later(1600, { sel: 2 });
  later(2300, { shown: 3, phase: "good" }); later(3600, { sel: 0 });
}
$("#next").onclick = () => (card.phase === "good" ? play() : again());
play();

// Step 2: the line to paste.
// What somebody pastes -> [the line, a note]. Nothing leaves the page.
function answer(text) {
  text = text.replace(/[\s\u0000-\u001f\u007f-\u009f]+/g, ' ').trim();
  const run = 'Copy it for step 3.';
  const word = (w) => /^[\w@%+=:,.\/-]+$/.test(w) ? w : "'" + w.replace(/'/g, "'\"'\"'") + "'";
  const scan = (what) => {
    const plain = /^[\w@%+=:,.\/~-]+$/.test(what);
    const easy = /^[\w@%+=:,.\/~ '()&?#;<>|*{}\[\]\\-]+$/.test(what) && !/\\(\\|$)/.test(what);
    return 'uvx vetto scan ' + (plain ? what : easy ? '"' + what + '"' : word(what));
  };
  if (/^[{"]/.test(text) && text.indexOf(':') > 0) {
    let data;
    try { data = JSON.parse(text[0] === '{' ? text : '{' + text.replace(/,$/, '') + '}'); } catch (e) { return ['', 'This config is not complete. Paste all of it, with every bracket.']; }
    let all = data.mcpServers || data.servers || data;
    if (all.command || all.url) all = { it: all };
    const names = Object.keys(all), one = all[names[0]] || {}, url = one.url || one.serverUrl || one.httpUrl;
    if (one.type === 'sse') return ['', 'This server uses the old SSE transport. vetto cannot test it.'];
    if (typeof (url || one.command) !== 'string') return ['', 'There is no server in this config.'];
    let line = scan(url || [one.command].concat(one.args || []).map(String).map(word).join(' '));
    const keys = Object.keys(one.env || {}), heads = Object.keys(one.headers || {});
    keys.forEach((k) => { line += ' --env ' + word(k); });
    heads.forEach((h) => { line += ' --header ' + word(h + ': YOUR_VALUE'); });
    return [line, (names.length > 1 ? 'This is "' + names[0] + '", 1 of ' + names.length + ' in the config. ' : '') +
      (keys.length ? 'First set ' + keys.join(' and ') + ' in your terminal. ' : '') + (heads.length ? 'Put your own value in place of YOUR_VALUE. ' : '') +
      (keys.length || heads.length ? 'The values stayed on this page.' : run)];
  }
  const repo = text.match(/^(?:https?:\/\/)?(?:www\.)?github\.com\/([\w.-]+)\/([\w.-]+?)(?:\.git)?(?:[\/?#].*)?$/);
  if (repo) return ['git clone https://github.com/' + repo[1] + '/' + repo[2] + ' && uvx vetto scan ./' + repo[2], run];
  if (/^https?:\/\//.test(text) && !/^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])([:\/]|$)/.test(text)) return [scan(text), run + ' Only for a server that is yours, or that you may test.'];
  return [scan(text), run];
}
const kinds = {
  folder: ["Its folder. Leave this empty if you open the Terminal inside it", "./my-server"],
  web: ["Its address", "https://my-company.com/mcp"],
  app: [],
  pack: ["The name of the package", "@my-company/my-server"],
  other: ["Paste it here", "python my_server.py"]
};
let kind = "folder";
function write() {
  let line = "", note = "Fill in the box, and your line appears here.";
  if (kind === "app") { line = "uvx vetto scan --from " + $("#app").value; note = "vetto looks up the servers in that app, and asks before it starts one."; }
  else if ($("#typed").value.trim()) [line, note] = answer($("#typed").value);
  else if (kind === "folder") { line = "uvx vetto scan"; note = "Copy it for step 3, and run it inside your server's folder."; }
  $("#line").textContent = line || "…"; $("#line").dataset.ready = line; $("#note").textContent = note;
}
all("[data-kind]").forEach((b) => { b.onclick = () => {
  kind = b.dataset.kind;
  all("[data-kind]").forEach((x) => { const on = x === b; x.setAttribute("aria-pressed", on);
    x.style.borderColor = on ? BRAND : "#c9d2ee"; x.style.background = on ? BRAND : "#ffffff"; x.style.color = on ? "#ffffff" : INK; });
  $("#app-box").hidden = kind !== "app"; $("#typed-box").hidden = kind === "app";
  $("#typed").value = "";
  if (kind !== "app") { $("#typed-box span").textContent = kinds[kind][0]; $("#typed").placeholder = kinds[kind][1]; }
  write();
}; });
$("#typed").oninput = $("#app").onchange = write;
$("#typed").value = "";
write();

// The demo: one clear button on the picture, and the browser's own controls from then on.
const film = $("video"), start = $("#play");
film.controls = false; start.hidden = false;
film.onplay = () => { start.hidden = true; film.controls = true; };
const watch = () => { film.play().catch(() => { film.controls = true; }); film.focus({ preventScroll: true }); };
start.onclick = $("#watch-link").onclick = watch;

all("[data-copy]").forEach((b) => { b.onclick = () => {
  const from = $("#" + b.dataset.copy), text = from.dataset.ready ?? from.textContent;
  if (!text || !navigator.clipboard) return;
  navigator.clipboard.writeText(text).then(() => { b.textContent = "Copied"; setTimeout(() => { b.textContent = "Copy"; }, 1600); }, () => {});
}; });
