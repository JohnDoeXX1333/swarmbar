#!/usr/bin/env node
// Swarmbar showcase director.
//
// Runs the REAL Swarmbar Quickshell overlays and the REAL Waybar module inside a
// private headless sway session and drives them with wtype keystrokes, sway
// virtual pointer clicks and stage IPC, over background plates captured from real
// Hyprland workspaces (demo/plates, see demo/plates/scenes).
//
//   node demo/director.mjs record [--out DIR]   # 38 s storyboard -> DIR/stage.mkv + DIR/timeline.json
//   node demo/director.mjs stills               # README stills -> assets/*.png (scale 2)
//   node demo/director.mjs up                   # start the stage and wait (debugging), Ctrl+C stops it
//
// Isolation: own XDG_RUNTIME_DIR, WAYLAND_DISPLAY, D-Bus session and HOME
// ($STAGE/home, with ../quickshell/*.qml symlinked into ~/.config/quickshell), no
// HYPRLAND_INSTANCE_SIGNATURE, and a stub bin/ first on PATH so hyprctl, xdg-open
// and pkill never reach the host session. Only the PIDs started here are killed.
import { spawn, spawnSync } from "node:child_process";
import { mkdirSync, writeFileSync, readFileSync, renameSync, rmSync, symlinkSync, existsSync, chmodSync, statSync, copyFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "..");
const args = process.argv.slice(2);
const mode = args[0] || "record";
const arg = (k, d) => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : d; };

const ST = resolve(arg("--stage", "/tmp/swarmbar-stage"));
const OUT = resolve(arg("--out", "/tmp/swarmbar-capture"));
const PLATES = join(here, "plates");
const HOME = join(ST, "home");
const RUN = join(ST, "run");
const BIN = join(ST, "bin");
const QSDIR = join(HOME, ".config/quickshell");
const STATE = join(ST, "state.json");
const STUBLOG = join(ST, "stub.log");
const SIGRTMIN = 34;

const plate = n => (n === "wallpaper" ? join(PLATES, "wallpaper.jpg") : join(PLATES, `${n}.png`));
const fixtureFor = i => (i === 0 ? join(here, "fixture.json") : join(here, "states", `${String(i).padStart(2, "0")}.json`));

// ── Stage environment ─────────────────────────────────────────────────────
const baseEnv = {
  PATH: `${BIN}:/usr/local/bin:/usr/bin:/usr/sbin:/bin`,
  HOME,
  XDG_RUNTIME_DIR: RUN,
  XDG_CONFIG_HOME: join(HOME, ".config"),
  XDG_CACHE_HOME: join(ST, "cache"),
  XDG_STATE_HOME: join(HOME, ".local/state"),
  // Real data dir so user fonts resolve exactly like on the host
  XDG_DATA_HOME: join(process.env.HOME || "/root", ".local/share"),
  XCURSOR_PATH: join(HOME, ".icons"),
  XCURSOR_THEME: "swarmbar-blank",
  LANG: "en_US.UTF-8",
  DBUS_SESSION_BUS_ADDRESS: `unix:path=${join(RUN, "stage-bus")}`,
  SWARMBAR_FIXTURE: STATE,
  LIBGL_ALWAYS_SOFTWARE: "1",
};
const clientEnv = () => ({ ...baseEnv, WAYLAND_DISPLAY: "wayland-1", SWAYSOCK: swaySock(), QT_QPA_PLATFORM: "wayland" });
function swaySock() {
  const r = spawnSync("sh", ["-c", `ls ${RUN}/sway-ipc.*.sock 2>/dev/null | head -1`], { encoding: "utf8" });
  return r.stdout.trim();
}

function prepareStage() {
  rmSync(ST, { recursive: true, force: true });
  for (const d of [QSDIR, RUN, BIN, join(ST, "cache"), join(HOME, ".local/state")]) mkdirSync(d, { recursive: true });
  chmodSync(RUN, 0o700);
  for (const f of ["AgentsOverlay.qml", "NotificationsOverlay.qml", "Swarm.qml", "SwarmGlyph.qml", "Theme.qml", "agent-radar.py"]) {
    symlinkSync(join(root, "quickshell", f), join(QSDIR, f));
  }
  copyFileSync(join(root, "quickshell/qmldir.example"), join(QSDIR, "qmldir"));
  copyFileSync(join(here, "stage/shell.qml"), join(QSDIR, "shell.qml"));
  // matugen output for the wallpaper plate (demo/plates/scenes/matugen.toml)
  copyFileSync(join(PLATES, "theme.json"), join(QSDIR, "theme.json"));
  const fc = join(process.env.HOME || "", ".config/fontconfig");
  if (existsSync(fc)) symlinkSync(fc, join(HOME, ".config/fontconfig"));
  // Stubs: log and do nothing. A Jump in the stage can never move the host.
  for (const s of ["hyprctl", "xdg-open", "pkill", "paplay", "notify-send"]) {
    writeFileSync(join(BIN, s), `#!/bin/sh\necho "${s} $*" >> "${STUBLOG}"\nexit 0\n`);
    chmodSync(join(BIN, s), 0o755);
  }
  writeFileSync(STUBLOG, "");
  copyFileSync(fixtureFor(0), STATE);
  // Waybar: real module.jsonc wrapped into a full object, real style.css appended
  const mod = readFileSync(join(root, "waybar/module.jsonc"), "utf8").replace(/^\s*\/\/.*$/gm, "");
  writeFileSync(join(ST, "agents-module.json"), `{\n${mod}\n}\n`);
  writeFileSync(join(ST, "waybar.jsonc"), readFileSync(join(here, "stage/waybar-config.jsonc"), "utf8").replaceAll("__STAGE__", ST));
  writeFileSync(join(ST, "waybar.css"),
    readFileSync(join(here, "stage/waybar-style.css"), "utf8") + "\n" + readFileSync(join(root, "waybar/style.css"), "utf8"));
  writeWs(3);
  buildVpointer();
  writeBlankCursorTheme();
  // Sync marker plate for frame-accurate alignment of the recording
  spawnSync("ffmpeg", ["-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0xff00ff:s=64x36", "-frames:v", "1", join(ST, "sync.png")]);
}

// sway has no pointer device in headless mode; this helper adds a persistent
// virtual pointer (zwlr_virtual_pointer_v1) so clicks reach the toasts.
function buildVpointer() {
  const xml = join(here, "stage/protocols/wlr-virtual-pointer-unstable-v1.xml");
  const hdr = join(ST, "wlr-virtual-pointer-unstable-v1-client-protocol.h");
  const code = join(ST, "wlr-virtual-pointer-protocol.c");
  for (const [k, o] of [["client-header", hdr], ["private-code", code]]) {
    const r = spawnSync("wayland-scanner", [k, xml, o]);
    if (r.status !== 0) throw new Error("wayland-scanner failed");
  }
  const r = spawnSync("gcc", ["-O2", "-I", ST, "-o", join(ST, "vpointer"), join(here, "stage/vpointer.c"), code, "-lwayland-client"], { encoding: "utf8" });
  if (r.status !== 0) throw new Error("vpointer build failed: " + r.stderr);
}

// The cursor and click ripple are drawn in post, so the stage cursor is a
// fully transparent 16x16 Xcursor theme (1x1 trips a wlroots assertion at scale 2) (sway.conf: seat * xcursor_theme swarmbar-blank).
function writeBlankCursorTheme() {
  const dir = join(HOME, ".icons/swarmbar-blank/cursors");
  mkdirSync(dir, { recursive: true });
  const u32 = a => Buffer.from(new Uint32Array(a).buffer);
  const cur = Buffer.concat([
    Buffer.from("Xcur"), u32([16, 0x10000, 1]),       // file header, one toc entry
    u32([0xfffd0002, 24, 28]),                         // toc: image chunk, nominal size 24, at byte 28
    u32([36, 0xfffd0002, 24, 1, 16, 16, 0, 0, 0]),     // image header 16x16, hotspot 0,0
    Buffer.alloc(16 * 16 * 4),                         // ARGB pixels, all transparent
  ]);
  const names = ["default", "left_ptr", "pointer", "hand1", "hand2", "text", "xterm", "grab", "grabbing", "move", "not-allowed", "wait", "progress", "crosshair"];
  for (const n of names) writeFileSync(join(dir, n), cur);
  writeFileSync(join(HOME, ".icons/swarmbar-blank/index.theme"), "[Icon Theme]\nName=swarmbar-blank\n");
}

// ── Process bookkeeping: only kill what we started ─────────────────────────
const procs = [];
function start(name, cmd, argv, env, stdin = "ignore") {
  const log = join(ST, `${name}.log`);
  const p = spawn(cmd, argv, { env, stdio: [stdin, "pipe", "pipe"], detached: true });
  const chunks = [];
  p.stdout.on("data", d => chunks.push(d));
  p.stderr.on("data", d => chunks.push(d));
  p.on("exit", () => { try { writeFileSync(log, Buffer.concat(chunks)); } catch {} });
  procs.push({ name, p });
  return p;
}
let dbusPid = 0;
let tornDown = false;
function teardown() {
  if (tornDown) return;
  tornDown = true;
  for (const { p } of procs.slice().reverse()) {
    if (p.exitCode === null) { try { process.kill(p.pid, "SIGTERM"); } catch {} }
  }
  spawnSync("sleep", ["0.6"]);
  for (const { p } of procs) {
    if (p.exitCode === null) { try { process.kill(p.pid, "SIGKILL"); } catch {} }
  }
  if (dbusPid) { try { process.kill(dbusPid, "SIGTERM"); } catch {} }
}
process.on("exit", teardown);
for (const s of ["SIGINT", "SIGTERM"]) process.on(s, () => { teardown(); process.exit(130); });

const sleep = ms => new Promise(r => setTimeout(r, ms));
async function waitFor(fn, ms, what) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) { if (fn()) return; await sleep(50); }
  throw new Error(`timeout waiting for ${what}`);
}

let qs, waybar, kb, vp;
async function bringUp() {
  // Toast timestamps read the wall clock (see demoTz); start early in a minute so
  // the whole take stays inside 14:07.
  while (new Date().getSeconds() > 12) await sleep(250);
  prepareStage();
  const d = spawnSync("dbus-daemon", ["--session", `--address=${baseEnv.DBUS_SESSION_BUS_ADDRESS}`, "--fork", "--print-pid"], { env: baseEnv, encoding: "utf8" });
  dbusPid = parseInt(d.stdout.trim(), 10) || 0;
  start("sway", "sway", ["-c", join(here, "stage/sway.conf")], {
    ...baseEnv, WLR_BACKENDS: "headless", WLR_LIBINPUT_NO_DEVICES: "1", WLR_RENDERER: "pixman",
  });
  await waitFor(() => existsSync(join(RUN, "wayland-1")) && swaySock(), 8000, "sway");
  // 4K at scale 2: logical 1920x1080, every pixel rendered twice as dense
  sh("swaymsg", ["output", "HEADLESS-1", "mode", "3840x2160@60Hz", "scale", "2"]);
  vp = start("vpointer", join(ST, "vpointer"), [], clientEnv(), "pipe");
  await sleep(300);
  pointer(1919, 1079);
  // Persistent virtual keyboard: keeps the seat keyboard capability alive between
  // short-lived wtype calls, otherwise Qt drops focus whenever one exits.
  kb = start("kbhold", "wtype", ["-s", "36000000", "-k", "Shift_L"], clientEnv());
  qs = start("quickshell", "quickshell", ["-p", join(QSDIR, "shell.qml")], { ...clientEnv(), TZ: demoTz(), SWARMBAR_STAGE_PLATE: join(PLATES, "ws3.png") });
  await waitFor(() => ipc("agents", "refresh").status === 0, 15000, "quickshell ipc");
  waybar = start("waybar", "waybar", ["-c", join(ST, "waybar.jsonc"), "-s", join(ST, "waybar.css")], clientEnv());
  await sleep(2500);
  writeFileSync(join(ST, "pids.json"), JSON.stringify(procs.map(({ name, p }) => ({ name, pid: p.pid })).concat([{ name: "dbus", pid: dbusPid }])));
}

// Toast timestamps use the wall clock; shift the stage shell's timezone so they
// read 14:07 like the pinned Waybar clock.
function demoTz() {
  const d = new Date();
  const utcMin = d.getUTCHours() * 60 + d.getUTCMinutes() + d.getUTCSeconds() / 60;
  let off = 14 * 60 + 7 - Math.floor(utcMin);
  while (off > 12 * 60) off -= 24 * 60;
  while (off < -12 * 60) off += 24 * 60;
  const a = Math.abs(off);
  // POSIX TZ: the sign is inverted (DEMO-3 means UTC+3)
  return `DEMO${off >= 0 ? "-" : "+"}${Math.floor(a / 60)}:${String(a % 60).padStart(2, "0")}`;
}

function sh(cmd, argv) {
  const r = spawnSync(cmd, argv, { env: clientEnv(), encoding: "utf8" });
  if (r.status !== 0) console.warn(`[stage] ${cmd} ${argv.join(" ")} -> ${r.status} ${r.stderr}`);
  return r;
}
const ipc = (target, fn, ...a) => spawnSync("qs", ["ipc", "--pid", String(qs.pid), "call", target, fn, ...a.map(String)], { env: clientEnv(), encoding: "utf8" });
const key = (...a) => sh("wtype", a);
const superB = () => key("-M", "logo", "b", "-m", "logo");
function setState(i) {
  writeFileSync(STATE + ".tmp", readFileSync(fixtureFor(i)));
  renameSync(STATE + ".tmp", STATE);
  ipc("agents", "refresh");
  try { process.kill(waybar.pid, SIGRTMIN + 12); } catch {}
}
function writeWs(active) {
  const busy = new Set([2, 3, 4, 5, 7, 9]);
  const parts = [1, 2, 3, 4, 5, 7, 9].map(n => n === active
    ? `<span background="#3b3833" foreground="#f4f1ea" weight="bold">  ${n}  </span>`
    : `<span foreground="${busy.has(n) ? "#c2bcb0" : "#6f6a61"}">  ${n}  </span>`);
  writeFileSync(join(ST, "ws.json.tmp"), JSON.stringify({ text: parts.join(""), tooltip: "", class: "ws" }));
  renameSync(join(ST, "ws.json.tmp"), join(ST, "ws.json"));
}
function setWs(n) {
  writeWs(n);
  try { process.kill(waybar.pid, SIGRTMIN + 13); } catch {}
}
const setPlate = n => ipc("demo", "plate", plate(n));
const stubCount = () => readFileSync(STUBLOG, "utf8").split("\n").filter(l => l.startsWith("hyprctl dispatch")).length;
async function waitJump(prev, ms = 900) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) { if (stubCount() > prev) return true; await sleep(15); }
  console.warn("[stage] no hyprctl dispatch seen");
  return false;
}
const pointer = (x, y) => vp.stdin.write(`m ${Math.round(x)} ${Math.round(y)}\n`);
async function click(x, y) {
  pointer(x, y);
  await sleep(40);
  vp.stdin.write("c\n");
}

// ── Record: the 38 s storyboard in one continuous take ─────────────────────
// Toast "Jump" button of the top card, logical px (measured with `stills --probe`).
const JUMP = { x: 1862, y: 114 };

async function record() {
  mkdirSync(OUT, { recursive: true });
  await bringUp();
  ipc("agents", "setTheme", "warm");
  // Warm the image cache so plate cuts land on the next frame
  for (const n of ["ws2a", "ws2b", "ws4a", "ws4b", "ws4c", "ws5", "ws7", "wallpaper", "ws3"]) { setPlate(n); await sleep(150); }
  ipc("demo", "plate", join(ST, "sync.png"));
  setWs(3);
  await sleep(600);

  const mkv = join(OUT, "stage.mkv");
  rmSync(mkv, { force: true });
  const rec = start("wf-recorder", "wf-recorder", ["-y", "-D", "-r", "60", "-c", "libx264rgb", "-p", "crf=0", "-p", "preset=ultrafast", "--no-dmabuf", "-f", mkv], clientEnv());
  await sleep(1800);

  const events = [];
  const T0 = performance.now();
  const now = () => (performance.now() - T0) / 1000;
  const at = async t => { const w = T0 + t * 1000 - performance.now(); if (w > 0) await sleep(w); };
  const mark = name => { events.push({ name, t: +now().toFixed(3) }); };

  // 0.0 to 3.2: workspace flips 3, 4, 5, 7, 3
  setPlate("ws3"); mark("ws3");
  const flips = [[0.5, "ws4a", 4], [1.0, "ws5", 5], [1.5, "ws7", 7], [2.0, "ws3", 3]];
  for (const [t, p, n] of flips) { await at(t); setPlate(p); setWs(n); mark(p); }

  // 5.6: Super+B, drawer drops in
  await at(5.6); mark("key:super+b"); superB();

  // 9.8: press 1, jump to WS 2
  await at(9.8); mark("key:1");
  let c = stubCount(); key("1");
  await waitJump(c); setPlate("ws2a"); setWs(2); mark("jump:ws2");
  // 11.2: y answers the prompt
  await at(11.2); mark("key:y"); setPlate("ws2b"); setState(1);

  // 13.0: Super+B, / , invoice
  await at(13.0); mark("key:super+b"); superB();
  await at(13.7); mark("key:/"); key("/");
  await at(14.1); mark("type:invoice"); key("-d", "90", "invoice");
  await at(17.2); mark("key:enter");
  c = stubCount(); key("-k", "Return");
  await waitJump(c); setPlate("ws5"); setWs(5); mark("jump:ws5");

  // 18.6: ready toast, then a sticky recall toast
  await at(18.6); setState(2); mark("toast:agy");
  ipc("demo", "toast", "Agy · Done", "Bump 47 deps, keep CI green", "Click to jump · WS 4", "ai", 3500, "demo:agy-deps");
  await at(19.3); setState(3); mark("toast:omp");
  ipc("demo", "toast", "OMP · 5m", "Migrate Tailwind 3 to 4", "Waiting for your reply · WS 4", "recall", 8500, "demo:omp-tailwind");
  // 23.0: click Jump on the amber card (cursor glide is drawn in post)
  await at(23.05); mark("click:jump");
  c = stubCount(); await click(JUMP.x, JUMP.y);
  await waitJump(c); setPlate("ws4b"); setWs(4); mark("jump:ws4");
  pointer(1919, 1079);
  await at(23.9); mark("key:y"); setPlate("ws4c"); setState(4);

  // 24.6: bare wallpaper on WS 1, parked failed toast, theme picker
  await at(24.6); setPlate("wallpaper"); setWs(1); setState(5); mark("toast:codex");
  ipc("demo", "toast", "Codex", "Add orders.currency migration", "Migration 0042 failed · WS 7", "critical", 9500, "demo:codex-migrate");
  await at(25.5); mark("key:super+b"); superB();
  await at(26.2); mark("key:t"); key("t");
  await at(27.0); mark("key:2"); key("2");
  await at(28.3); mark("key:3"); key("3");
  await at(29.6); mark("key:1"); key("1");

  // 32.0: Esc closes picker and drawer, plate dims
  await at(32.0); mark("key:esc"); key("-k", "Escape");
  await sleep(120); key("-k", "Escape");
  await at(32.3); ipc("demo", "dim", 0.7); ipc("demo", "dismissAll"); mark("dim");
  await at(38.6);
  process.kill(rec.pid, "SIGINT");
  await new Promise(r => rec.on("exit", r));

  const t0Frame = findSyncFrame(mkv);
  const tl = { fps: 60, t0Frame, events, width: 3840, height: 2160 };
  writeFileSync(join(OUT, "timeline.json"), JSON.stringify(tl, null, 2));
  console.log(`recorded ${mkv}, t0 frame ${t0Frame}`);
  for (const e of events) console.log(`  ${e.t.toFixed(3).padStart(7)}  ${e.name}`);
}

// First frame after the magenta sync plate
function findSyncFrame(mkv) {
  const r = spawnSync("ffmpeg", ["-v", "error", "-i", mkv, "-t", "6", "-vf", "scale=16:9:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], { maxBuffer: 1 << 26 });
  const fr = 16 * 9 * 3;
  const buf = r.stdout;
  let seenSync = false;
  for (let i = 0; i * fr < buf.length; i++) {
    const o = i * fr + (4 * 16 + 8) * 3; // a pixel in the middle
    const magenta = buf[o] > 200 && buf[o + 1] < 60 && buf[o + 2] > 200;
    if (magenta) seenSync = true;
    else if (seenSync) return i;
  }
  throw new Error("sync marker not found in recording");
}

// ── Stills (scale 2) ──────────────────────────────────────────────────────
function grabRaw(geom) {
  const png = join(ST, "probe.png");
  sh("grim", geom ? ["-g", geom, png] : [png]);
  const r = spawnSync("ffmpeg", ["-v", "error", "-i", png, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], { maxBuffer: 1 << 28 });
  return r.stdout; // 3840x2160 physical
}
// Last physical row (scanning down column x) that belongs to a neutral card over the green key plate
function cardBottom(buf, xLogical, yFromLogical) {
  const W = 3840, x = xLogical * 2;
  let last = -1;
  for (let y = yFromLogical * 2; y < 2160; y++) {
    const o = (y * W + x) * 3;
    const r = buf[o], g = buf[o + 1];
    if (g - r < 24) last = y;
  }
  return Math.ceil((last + 1) / 2); // logical
}
function grimTo(file, x, y, w, h) {
  sh("grim", ["-g", `${x},${y} ${w}x${h}`, file]);
  console.log(`still: ${file}  (${w}x${h} logical, ${w * 2}x${h * 2} px)`);
}

async function stills() {
  const assets = join(root, "assets");
  const probe = args.includes("--probe");
  await bringUp();
  ipc("agents", "setTheme", "warm");
  const key_ = join(ST, "key.png");
  spawnSync("ffmpeg", ["-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x00c800:s=64x36", "-frames:v", "1", key_]);
  await sleep(500);

  // drawer.png: state 00, Warm, drawer open over WS 3
  ipc("demo", "plate", key_); superB(); await sleep(900);
  const drawerBottom = cardBottom(grabRaw(), 960, 50);
  const dRect = [440, 0, 1040, drawerBottom + 70];
  setPlate("ws3"); await sleep(400);
  grimTo(join(assets, "drawer.png"), ...dRect);

  // search.png: live query, same crop
  key("/"); await sleep(250); key("-d", "60", "invoice"); await sleep(700);
  grimTo(join(assets, "search.png"), ...dRect);
  key("-k", "Escape"); await sleep(200); key("-k", "Escape"); await sleep(500);

  // waybar-pill.png: drawer closed, center module + 120 px each side (over the
  // wallpaper so the 4 px under the bar carry no window borders)
  setPlate("wallpaper"); await sleep(300);
  const bar = grabRaw("0,0 1920x40");
  let minX = 1e9, maxX = -1;
  for (let x = 1200; x < 2640; x++) {
    for (let y = 8; y < 72; y++) {
      const o = (y * 3840 + x) * 3;
      if (Math.abs(bar[o] - 0x16) + Math.abs(bar[o + 1] - 0x15) + Math.abs(bar[o + 2] - 0x13) > 60) { minX = Math.min(minX, x); maxX = Math.max(maxX, x); }
    }
  }
  const pl = Math.floor(minX / 2) - 9, pr = Math.ceil(maxX / 2) + 9;
  grimTo(join(assets, "waybar-pill.png"), pl - 120, 0, pr - pl + 240, 44);

  // toast.png: state 03, sticky amber card + green ready card mid countdown
  setState(2); await sleep(300);
  const pushToasts = () => {
    ipc("demo", "toast", "Agy · Done", "Bump 47 deps, keep CI green", "Click to jump · WS 4", "ai", 6000, "demo:agy-deps");
    ipc("demo", "toast", "OMP · 5m", "Migrate Tailwind 3 to 4", "Waiting for your reply · WS 4", "recall", 8500, "demo:omp-tailwind");
  };
  ipc("demo", "plate", key_); setState(3); pushToasts(); await sleep(2200);
  const tb = grabRaw();
  const stackBottom = Math.max(cardBottom(tb, 1724, 48), cardBottom(tb, 1600, 48));
  if (probe) { sh("grim", [join(ST, "toast-probe.png")]); console.log("probe saved", join(ST, "toast-probe.png")); }
  ipc("demo", "dismissAll"); await sleep(900);
  setPlate("ws5"); await sleep(300); pushToasts(); await sleep(2200);
  grimTo(join(assets, "toast.png"), 1920 - 440, 40, 440, stackBottom - 40 + 40);
  ipc("demo", "dismissAll"); await sleep(900);

  // themes.png: Warm, Classic, Wallpaper drawers over the wallpaper plate
  setState(5); setPlate("wallpaper"); superB(); await sleep(900);
  ipc("demo", "plate", key_); await sleep(300);
  const tBottom = cardBottom(grabRaw(), 960, 50);
  setPlate("wallpaper"); await sleep(300);
  const parts = [];
  for (const th of ["warm", "classic", "wallpaper"]) {
    ipc("agents", "setTheme", th); await sleep(700);
    const f = join(ST, `theme-${th}.png`);
    grimTo(f, 696, 40, 528, tBottom + 36 - 40);
    parts.push(f);
  }
  ipc("agents", "setTheme", "warm");
  const gap = 24 * 2;
  spawnSync("ffmpeg", ["-v", "error", "-y", ...parts.flatMap(p => ["-i", p]), "-filter_complex",
    `[0]pad=iw+${gap}:ih:0:0:color=0x161513[a];[1]pad=iw+${gap}:ih:0:0:color=0x161513[b];[a][b][2]hstack=inputs=3`,
    join(assets, "themes.png")]);
  console.log(`still: ${join(assets, "themes.png")}`);
}

try {
  if (mode === "record") await record();
  else if (mode === "stills") await stills();
  else if (mode === "up") {
    await bringUp();
    writeFileSync(join(ST, "env.sh"), Object.entries(clientEnv()).map(([k, v]) => `export ${k}='${v}'`).join("\n") + `\nexport QS_PID=${qs.pid}\n`);
    console.log(`stage up. source ${join(ST, "env.sh")}; Ctrl+C to stop`);
    await new Promise(() => {});
  } else {
    console.error("usage: director.mjs record|stills|up");
    process.exitCode = 2;
  }
} finally {
  teardown();
}
