#!/usr/bin/env node
// Post-composites the real stage recording into the Swarmbar showcase assets.
//
//   node demo/director.mjs record                     # stage.mkv + timeline.json in /tmp/swarmbar-capture
//   node demo/render_showcase.mjs                     # assets/swarmbar-showcase.mp4 + assets/swarmbar-hero.gif
//   node demo/render_showcase.mjs --only mp4|gif
//   node demo/render_showcase.mjs --frames 0,8,15.5 --out /tmp/frames   # single composited frames
//
// demo/showcase.html adds only camera, cursor, keycaps, captions, end card and
// the loop crossfade; every UI pixel is a recorded frame of the real Quickshell
// overlays and Waybar.
//
// Needs: ffmpeg, a Chromium-family browser, and playwright-core resolvable from here
// (npm i -D playwright-core, or PLAYWRIGHT_CORE=/path/to/node_modules/playwright-core).
// Browser: CHROME_PATH, else /home/opt/thorium-browser/thorium, else chromium.
import { createRequire } from "node:module";
import { spawn, spawnSync } from "node:child_process";
import { readFileSync, existsSync, mkdirSync, rmSync, statSync, writeFileSync, copyFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "..");
const assets = join(root, "assets");
const require = createRequire(import.meta.url);

const args = process.argv.slice(2);
const arg = (k, d) => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : d; };
const only = arg("--only", "all");
const CAP = resolve(arg("--capture", "/tmp/swarmbar-capture"));
const WORK = resolve(arg("--work", "/tmp/swarmbar-post"));
const FPS = 60;
const DURATION = 38.0;

function loadPlaywright() {
  for (const t of [process.env.PLAYWRIGHT_CORE, "playwright-core", "playwright"].filter(Boolean)) {
    try { return require(t); } catch {}
  }
  console.error("playwright-core not found. npm i -D playwright-core, or set PLAYWRIGHT_CORE=/path/to/playwright-core");
  process.exit(1);
}
const findBrowser = () => [process.env.CHROME_PATH, "/home/opt/thorium-browser/thorium", "/usr/bin/chromium", "/usr/bin/google-chrome"].find(p => p && existsSync(p));

const timeline = JSON.parse(readFileSync(join(CAP, "timeline.json"), "utf8"));
const mkv = join(CAP, "stage.mkv");
const frameIndex = t => timeline.t0Frame + Math.round(t * FPS);

// Decode recorded frames [start, start+count) to high quality 4:4:4 JPEGs
function extract(start, count, dir) {
  rmSync(dir, { recursive: true, force: true });
  mkdirSync(dir, { recursive: true });
  const r = spawnSync("ffmpeg", ["-v", "error", "-ss", (start / FPS).toFixed(4), "-i", mkv, "-frames:v", String(count),
    "-pix_fmt", "yuvj444p", "-q:v", "2", "-start_number", String(start), join(dir, "f%06d.jpg")]);
  if (r.status !== 0) throw new Error("frame extract failed: " + r.stderr);
}

function ffmpeg(argv) {
  const p = spawn("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", ...argv], { stdio: ["pipe", "inherit", "inherit"] });
  const done = new Promise((res, rej) => p.on("close", c => (c === 0 ? res() : rej(new Error("ffmpeg exit " + c)))));
  return { stdin: p.stdin, done };
}

async function openPage(browser, opts) {
  const ctx = await browser.newContext({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  await page.goto(pathToFileURL(join(here, "showcase.html")).href);
  await page.evaluate(() => document.fonts.ready);
  const fonts = await page.evaluate(() => ({ mono: document.fonts.check('14px "BlexMono Nerd Font"'), sans: document.fonts.check('14px "Adwaita Sans"') }));
  if (!fonts.mono || !fonts.sans) console.warn("warning: font missing", fonts);
  await page.evaluate(([tl, o]) => window.__setup(tl, o), [timeline, opts]);
  return { ctx, page };
}

// Render composited frames for a sorted list of times, extracting source frames in chunks
async function renderTimes(page, times, onFrame) {
  const CHUNK = 240;
  let i = 0;
  while (i < times.length) {
    const first = frameIndex(times[i]);
    let j = i;
    while (j < times.length && frameIndex(times[j]) < first + CHUNK) j++;
    const last = frameIndex(times[j - 1]);
    const dir = join(WORK, "chunk");
    extract(first, last - first + 1, dir);
    for (let n = i; n < j; n++) {
      const src = pathToFileURL(join(dir, `f${String(frameIndex(times[n])).padStart(6, "0")}.jpg`)).href;
      await page.evaluate(([t, s]) => window.__frame(t, s), [times[n], src]);
      await onFrame(await page.screenshot({ type: "png" }), times[n]);
    }
    process.stdout.write(`  ${j}/${times.length}\n`);
    i = j;
  }
}

async function loopFrame(browser, captions) {
  const { ctx, page } = await openPage(browser, { captions });
  const out = join(WORK, `loop-${captions ? "cap" : "nocap"}.png`);
  await renderTimes(page, [0], buf => writeFileSync(out, buf));
  await ctx.close();
  return pathToFileURL(out).href;
}

async function renderMp4(browser) {
  const loopSrc = await loopFrame(browser, true);
  const { ctx, page } = await openPage(browser, { captions: true, loopSrc });
  const n = Math.round(DURATION * FPS);
  const times = Array.from({ length: n }, (_, i) => i / FPS);
  const out = join(assets, "swarmbar-showcase.mp4");
  console.log(`mp4: ${n} frames @ ${FPS}fps -> ${out}`);
  const ff = ffmpeg([
    "-f", "image2pipe", "-framerate", String(FPS), "-c:v", "png", "-i", "-",
    "-vf", "scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p",
    "-c:v", "libx264", "-preset", "slow", "-crf", "16", "-tune", "animation",
    "-profile:v", "high", "-level", "4.2", "-g", String(FPS * 2),
    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
    "-bsf:v", "h264_metadata=transfer_characteristics=1:colour_primaries=1:matrix_coefficients=1",
    "-movflags", "+faststart", "-an", out,
  ]);
  await renderTimes(page, times, async buf => { if (!ff.stdin.write(buf)) await new Promise(r => ff.stdin.once("drain", r)); });
  ff.stdin.end();
  await ff.done;
  await ctx.close();
  // The PNG input carries an sRGB transfer tag that survives the encode; remux so
  // the container and the stream both say BT.709 and players don't gamma-shift.
  const tagged = join(WORK, "tagged.mp4");
  const r = spawnSync("ffmpeg", ["-v", "error", "-y", "-i", out, "-c", "copy",
    "-bsf:v", "h264_metadata=transfer_characteristics=1:colour_primaries=1:matrix_coefficients=1",
    "-color_trc", "bt709", "-color_primaries", "bt709", "-colorspace", "bt709", "-movflags", "+faststart", tagged]);
  if (r.status !== 0) throw new Error("remux failed: " + r.stderr);
  copyFileSync(tagged, out);
  rmSync(tagged);
}

// Highlight reel: drawer + jump, toast Jump, theme flips. Captions off, 960 px, 15 fps, < 5 MB.
async function renderGif(browser) {
  const tries = [
    { fps: 15, colors: 96, width: 960, spans: [[5.6, 12.4], [20.4, 23.6], [26.4, 30.6]] },
    { fps: 12, colors: 96, width: 960, spans: [[5.6, 12.4], [20.4, 23.6], [26.4, 30.6]] },
    { fps: 12, colors: 80, width: 960, spans: [[5.6, 12.4], [20.4, 23.6], [26.4, 30.6]] },
    { fps: 12, colors: 80, width: 880, spans: [[5.6, 12.4], [20.4, 23.6], [26.4, 30.6]] },
    { fps: 12, colors: 80, width: 880, spans: [[5.6, 12.4], [20.4, 23.6], [26.4, 29.4]] },
  ];
  const { ctx, page } = await openPage(browser, { captions: false });
  const dir = join(WORK, "gif");
  rmSync(dir, { recursive: true, force: true });
  mkdirSync(dir, { recursive: true });
  // Render the 15 fps frames once; lower rates reuse a subset
  const base = tries[0];
  const times = base.spans.flatMap(([a, b]) => Array.from({ length: Math.round((b - a) * base.fps) }, (_, i) => +(a + i / base.fps).toFixed(4)));
  const files = new Map();
  let k = 0;
  await renderTimes(page, times, async (buf, t) => {
    const f = join(dir, `g${String(k++).padStart(4, "0")}.png`);
    writeFileSync(f, buf);
    files.set(t, f);
  });
  await ctx.close();
  const out = join(assets, "swarmbar-hero.gif");
  for (const tr of tries) {
    const ts = tr.spans.flatMap(([a, b]) => Array.from({ length: Math.round((b - a) * tr.fps) }, (_, i) => a + i / tr.fps));
    const list = ts.map(t => {
      let best = null, bd = 1e9;
      for (const [tt, f] of files) { const d = Math.abs(tt - t); if (d < bd) { bd = d; best = f; } }
      return best;
    });
    const listFile = join(dir, "list.txt");
    writeFileSync(listFile, list.map(f => `file '${f}'\nduration ${(1 / tr.fps).toFixed(5)}`).join("\n") + `\nfile '${list[list.length - 1]}'\n`);
    const r = spawnSync("ffmpeg", ["-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", listFile, "-filter_complex",
      `fps=${tr.fps},scale=${tr.width}:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=${tr.colors}:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle`,
      "-loop", "0", out]);
    if (r.status !== 0) throw new Error("gif encode failed: " + r.stderr);
    const mb = statSync(out).size / 1048576;
    console.log(`gif: ${tr.fps}fps ${tr.colors} colors ${tr.width}px -> ${mb.toFixed(2)} MB`);
    if (mb < 5) return;
  }
  throw new Error("gif stays above 5 MB at every step");
}

async function renderFrames(browser, list, dir) {
  mkdirSync(dir, { recursive: true });
  const loopSrc = await loopFrame(browser, true);
  const { ctx, page } = await openPage(browser, { captions: !args.includes("--no-captions"), loopSrc });
  await renderTimes(page, list.slice().sort((a, b) => a - b), async (buf, t) => {
    const p = join(dir, `t${t.toFixed(2).padStart(5, "0")}.png`);
    writeFileSync(p, buf);
    console.log(p);
  });
  await ctx.close();
}

const { chromium } = loadPlaywright();
const browser = await chromium.launch({ executablePath: findBrowser(), headless: true, args: ["--force-color-profile=srgb", "--font-render-hinting=none", "--hide-scrollbars"] });
try {
  mkdirSync(assets, { recursive: true });
  mkdirSync(WORK, { recursive: true });
  const frames = arg("--frames");
  if (frames) {
    await renderFrames(browser, frames.split(",").map(Number), arg("--out", join(WORK, "frames")));
  } else {
    if (only === "all" || only === "mp4") await renderMp4(browser);
    if (only === "all" || only === "gif") await renderGif(browser);
    for (const f of ["swarmbar-showcase.mp4", "swarmbar-hero.gif"]) {
      const p = join(assets, f);
      if (existsSync(p)) console.log(`${f}  ${(statSync(p).size / 1024).toFixed(0)} KB`);
    }
  }
} finally {
  await browser.close();
  rmSync(join(WORK, "chunk"), { recursive: true, force: true });
}
