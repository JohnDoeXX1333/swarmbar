#!/usr/bin/env node
// Renders the Swarmbar showcase assets from demo/showcase.html + demo/fixture.json.
// Every frame is synthetic (fixture data, dev@box, ~/code/...). Nothing is captured
// from a real desktop.
//
//   node demo/render_showcase.mjs                 # mp4 + gif + stills
//   node demo/render_showcase.mjs --only stills   # mp4 | gif | stills
//   node demo/render_showcase.mjs --frames 3.5,9,13.6 --out /tmp/frames
//
// Needs: ffmpeg, a Chromium-family browser, and playwright-core resolvable from here
// (npm i -D playwright-core, or PLAYWRIGHT_CORE=/path/to/node_modules/playwright-core).
// Browser: CHROME_PATH, else /home/opt/thorium-browser/thorium, else chromium.
import { createRequire } from "node:module";
import { spawn } from "node:child_process";
import { readFileSync, existsSync, mkdirSync, statSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "..");
const assets = join(root, "assets");
const require = createRequire(import.meta.url);

function loadPlaywright() {
  const tries = [process.env.PLAYWRIGHT_CORE, "playwright-core", "playwright"].filter(Boolean);
  for (const t of tries) {
    try { return require(t); } catch {}
  }
  console.error("playwright-core not found. npm i -D playwright-core, or set PLAYWRIGHT_CORE=/path/to/playwright-core");
  process.exit(1);
}

function findBrowser() {
  const c = [process.env.CHROME_PATH, "/home/opt/thorium-browser/thorium", "/usr/bin/chromium", "/usr/bin/google-chrome"];
  return c.find(p => p && existsSync(p));
}

const args = process.argv.slice(2);
const arg = (k, d) => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : d; };
const only = arg("--only", "all");
const FPS = Number(arg("--fps", 60));
const DURATION = 24;

const fixture = JSON.parse(readFileSync(join(here, "fixture.json"), "utf8"));
const { chromium } = loadPlaywright();

async function openPage(browser, dpr = 1, initOpts = {}) {
  const ctx = await browser.newContext({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: dpr });
  const page = await ctx.newPage();
  await page.goto(pathToFileURL(join(here, "showcase.html")).href);
  await page.evaluate(() => document.fonts.ready);
  const fonts = await page.evaluate(() => ({
    mono: document.fonts.check('14px "BlexMono Nerd Font"'),
    sans: document.fonts.check('14px "Adwaita Sans"'),
  }));
  if (!fonts.mono || !fonts.sans) console.warn("warning: font missing", fonts);
  await page.evaluate(([f, o]) => window.__init(f, o), [fixture, initOpts]);
  await page.evaluate(() => document.fonts.ready);
  return { ctx, page };
}

async function frameAt(page, t, opts) {
  await page.evaluate(([tt, o]) => window.__setTime(tt, o || {}), [t, opts || null]);
  return page.screenshot({ type: "png", animations: "disabled", caret: "hide" });
}

function ffmpeg(argv) {
  const p = spawn("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", ...argv], { stdio: ["pipe", "inherit", "inherit"] });
  const done = new Promise((res, rej) => p.on("close", c => (c === 0 ? res() : rej(new Error("ffmpeg exit " + c)))));
  return { stdin: p.stdin, done };
}

async function pipeFrames(page, times, stdin) {
  let i = 0;
  for (const t of times) {
    const buf = await frameAt(page, t);
    if (!stdin.write(buf)) await new Promise(r => stdin.once("drain", r));
    if (++i % 120 === 0) process.stdout.write(`  ${i}/${times.length}\n`);
  }
  stdin.end();
}

async function renderMp4(browser) {
  const { ctx, page } = await openPage(browser, 1);
  const n = Math.round(DURATION * FPS);
  const times = Array.from({ length: n }, (_, i) => i / FPS);
  const out = join(assets, "swarmbar-showcase.mp4");
  console.log(`mp4: ${n} frames @ ${FPS}fps -> ${out}`);
  const ff = ffmpeg([
    "-f", "image2pipe", "-framerate", String(FPS), "-c:v", "png", "-i", "-",
    "-vf", "scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p",
    "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-tune", "animation",
    "-profile:v", "high", "-level", "4.2", "-g", String(FPS * 2),
    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
    // PNG input carries an sRGB transfer tag; force BT.709 VUI so players don't gamma-shift.
    "-bsf:v", "h264_metadata=transfer_characteristics=1:colour_primaries=1:matrix_coefficients=1",
    "-movflags", "+faststart", "-an", out,
  ]);
  await pipeFrames(page, times, ff.stdin);
  await ff.done;
  await ctx.close();
}

async function renderGif(browser) {
  // Signature loop: Super+B -> drawer -> press 1 -> prompt, then the nudge toast -> Jump.
  const { ctx, page } = await openPage(browser, 1);
  // Grain dithers the MP4 gradients but bloats GIF LZW; palette dithering covers it here.
  await page.evaluate(() => { document.getElementById("grain").style.display = "none"; });
  const gfps = 15;
  const spans = [[5.0, 14.2], [19.4, 21.6]];
  const times = spans.flatMap(([a, b]) => Array.from({ length: Math.round((b - a) * gfps) }, (_, i) => a + i / gfps));
  const out = join(assets, "swarmbar-hero.gif");
  console.log(`gif: ${times.length} frames @ ${gfps}fps -> ${out}`);
  const ff = ffmpeg([
    "-f", "image2pipe", "-framerate", String(gfps), "-c:v", "png", "-i", "-",
    "-filter_complex",
    "scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle",
    "-loop", "0", out,
  ]);
  await pipeFrames(page, times, ff.stdin);
  await ff.done;
  await ctx.close();
}

async function renderStills(browser) {
  // 2x device pixels. Clips are in CSS px (world coordinates, identity camera).
  const { ctx, page } = await openPage(browser, 2);
  const id = { fx: 960, fy: 540, sx: 960, sy: 540, k: 1 };
  const A = await page.evaluate(() => {
    const r = s => { const b = document.querySelector(s).getBoundingClientRect(); return { x: b.left, y: b.top, w: b.width, h: b.height }; };
    return { drawer: r("#drawer"), waybar: r("#waybar"), center: r("#waybar .center"), toast: r("#toast") };
  });
  const shots = [
    { name: "drawer.png", opts: { camera: id, ws: 1, drawer: true, still: true },
      clip: { x: 280, y: 0, width: 1360, height: Math.ceil(A.drawer.y + A.drawer.h + 150) } },
    { name: "waybar-pill.png", opts: { camera: id, ws: 1, drawer: false, still: true },
      clip: { x: Math.floor(A.center.x - 120), y: 0, width: Math.ceil(A.center.w + 240), height: 46 } },
    { name: "toast.png", opts: { camera: id, ws: 1, drawer: false, still: true, toast: "hover", cursor: true },
      clip: { x: Math.floor(A.toast.x - 24), y: Math.floor(A.toast.y - 24), width: Math.ceil(A.toast.w + 24 + 12), height: Math.ceil(A.toast.h + 24 + 12) } },
  ];
  for (const s of shots) {
    await page.evaluate(o => window.__setTime(10, o), s.opts);
    const out = join(assets, s.name);
    await page.screenshot({ path: out, clip: s.clip, type: "png" });
    console.log(`still: ${out}`);
  }
  await ctx.close();
}

async function renderFrames(browser, list, dir) {
  mkdirSync(dir, { recursive: true });
  const { ctx, page } = await openPage(browser, 1);
  for (const t of list) {
    const buf = await frameAt(page, t);
    const p = join(dir, `t${t.toFixed(2).padStart(5, "0")}.png`);
    (await import("node:fs")).writeFileSync(p, buf);
    console.log(p);
  }
  await ctx.close();
}

const exe = findBrowser();
const browser = await chromium.launch({ executablePath: exe, headless: true, chromiumSandbox: true, args: ["--force-color-profile=srgb", "--font-render-hinting=none", "--hide-scrollbars"] });
try {
  mkdirSync(assets, { recursive: true });
  const frames = arg("--frames");
  if (frames) {
    await renderFrames(browser, frames.split(",").map(Number), arg("--out", join(here, "frames")));
  } else {
    if (only === "all" || only === "stills") await renderStills(browser);
    if (only === "all" || only === "mp4") await renderMp4(browser);
    if (only === "all" || only === "gif") await renderGif(browser);
    for (const f of ["swarmbar-showcase.mp4", "swarmbar-hero.gif", "drawer.png", "waybar-pill.png", "toast.png"]) {
      const p = join(assets, f);
      if (existsSync(p)) console.log(`${f}  ${(statSync(p).size / 1024).toFixed(0)} KB`);
    }
  }
} finally {
  await browser.close();
}
