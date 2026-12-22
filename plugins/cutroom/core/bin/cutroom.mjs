#!/usr/bin/env node
/*
 * cutroom: move files between this machine and Cutroom (R2 + Convex), and post work for review.
 * Runs the same on a Mac (the desktop app, or Claude Code in a terminal) and in the cloud sandbox.
 * Paths are Cutroom paths ("projects/<project>/videos/<name>", "account") or folders on disk.
 * A project can live in any folder: `cutroom link <project>` run in it writes .cutroom/project.json
 * there, so the folder keeps its link when it moves or is cloned (see folders.mjs).
 * No dependencies: Node 18+ only.
 *
 *   cutroom push "projects/shorts/videos/2026-10-11-gemini-argon" [--only edit/] [--include-media]
 *   cutroom pull "projects/shorts/videos/2026-10-11-gemini-argon"     (or any folder: "projects/shorts", "account")
 *   cutroom publish live "<video folder>" <slug> [--wait]   # an HTML edit for review, no render
 *   cutroom publish storyboard "<video folder>" edit/base_v1.mp4
 *   cutroom publish render "<video folder>" edit/gemini_argon_reel_v2.mp4 [--wait]
 *   cutroom publish render "<video folder>" edit/trials_v1.mp4 edit/buy_now_v1.mp4   # variations of one video
 *   cutroom final "<video folder>" [edit/trials_v3.mp4 …]   # default: every approved cut
 *   cutroom wait "<video folder>" [--kind render|storyboard]
 *   cutroom watch ["<video folder>"]      # one JSON line per review event, for Monitor
 *   cutroom script edit/hook.script.md [--project shorts] [--title "Code isn't the moat"]   # to the phone
 *   cutroom script-feedback [--project shorts] [--title "Idea"]
 *   cutroom scripts [--project shorts]   # what's on the phone's Scripts tab
 *   cutroom link <project> [<folder>] [--videos "short form"]   # this folder (default: here) is the project
 *   cutroom link                          # show where each project lives
 *   cutroom unlink <project>              # forget this Mac's folder for the project
 *   cutroom render "<video folder>" -- python3 edit/render_v2.py   # runs inside the video folder; in the cloud when the account turns it on
 *   cutroom compose init "<video folder>" <slug> [--size 1080x1920]   # start an HTML edit in edit/<slug>/
 *   cutroom compose check "<video folder>" <slug>
 *   cutroom compose frames "<video folder>" <slug> --at 1,8.5,20 [--against edit/old_v3.mp4]   # stills in edit/<slug>/frames
 *   cutroom compose preview "<video folder>" <slug> [--port 3002]   # live preview with a timeline; --stop ends it
 *   cutroom compose render "<video folder>" <slug> [--version 3] [--start 12 --end 18]   # writes edit/<slug>_vN.mp4
 *   cutroom compose hyperframes "<video folder>" <slug> -- catalog --query "glitch" --json   # any other Hyperframes command, pinned
 *   cutroom live "<video folder>" <slug>   # sync edit/<slug>/ so it plays live on cutroom.so and other devices
 *
 * (Run it as `node "$CUTROOM_CORE/bin/cutroom.mjs" …` when `cutroom` isn't on PATH.)
 *
 * --wait / wait: blocks until the user presses Send to Claude or Approve on that video in
 * Cutroom, prints what to do next (plus a JSON line) and exits. In Claude Code, run it in the
 * background: the exit wakes the session with the notes.
 *
 * Auth: CUTROOM_KEY (set for chats in the app), else the device key the desktop app saved in
 * $CUTROOM_HOME/.cutroom/credentials.json. CONVEX_URL comes from the same places. A chat also
 * sets CUTROOM_CHAT_ID, so published reviews route the user's notes back to that chat.
 * Text files are stored inline in Convex; everything else goes to R2 once per content hash,
 * so pushing again only uploads what changed. push never uploads audio, video or anything over
 * 25 MB unless --include-media is passed, so raw footage stays on this machine. publish uploads
 * only the file being reviewed, so it plays in the web app as well as the desktop app.
 * Each reel's post caption and script come from <slug>.caption.md and <slug>.script.md beside
 * the render (edit/hook_a.caption.md for edit/hook_a_v1.mp4), when they exist.
 * final copies each finished cut to final/<slug>.mp4 with its caption and script, replacing the
 * cut's previous final, so final/ always holds exactly what's done.
 * render runs a command on this Mac, or, when the account has Render in the cloud on, copies the
 * video folder, the project, the account and the core to a cloud sandbox at the same paths, runs
 * it there and brings back every file it wrote in the video folder. --local always runs it here,
 * --include adds another file or folder the command reads.
 * compose runs an HTML edit (a Hyperframes project in edit/<slug>/: index.html, compositions/,
 * assets/) through a pinned Hyperframes; it needs Node 22+. A full compose render runs in the cloud
 * when the account has Render in the cloud on (--local keeps it here). publish render reads the
 * same folder for the timeline lanes shown in review.
 * live syncs an HTML edit for the live preview on other devices: its text files, its assets, and
 * a small preview encode of each video it plays (in .live/ beside the video). It sends nothing
 * from outside edit/; when anything is left out, Cutroom plays the MP4.
 * publish live posts the next version of edit/<slug>/ for review with no MP4: Cutroom plays the
 * edit itself, and the Render button (or compose render, then publish render) adds the MP4 to that
 * same version. compose render numbers its output after that version. publish render and
 * publish live run live, and the desktop app runs it when the edit changes.
 */
import { spawnSync } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import {
  copyFileSync,
  createReadStream,
  createWriteStream,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync
} from "node:fs";
import { open, rename } from "node:fs/promises";
import { homedir, tmpdir } from "node:os";
import { basename, dirname, extname, join, relative, resolve } from "node:path";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { fileURLToPath } from "node:url";

import { cutroomFolders, workspaceOf } from "./folders.mjs";
import { readReviews, snapshot, summary } from "./script-reviews.mjs";

const ROOT = process.env.CUTROOM_HOME ?? join(homedir(), "Cutroom");
const CREDENTIALS = readCredentials(join(ROOT, ".cutroom/credentials.json"));
const CONVEX_URL = process.env.CONVEX_URL ?? CREDENTIALS.convexUrl;
const KEY = process.env.CUTROOM_KEY ?? CREDENTIALS.key;
const WORKSPACE =
  process.env.CUTROOM_WORKSPACE ??
  (CREDENTIALS.key
    ? (CREDENTIALS.workspace ?? (await workspaceOf({ convexUrl: CONVEX_URL, key: KEY })))
    : null);
const F = cutroomFolders({ root: ROOT, workspace: WORKSPACE });
F.toCutroom(process.cwd());
const SYNC_VERSION = "1.46.0";
const POLL_MIN = 3000;
const POLL_MAX = 30000;

const TEXT_EXT = new Set([
  ".md",
  ".json",
  ".txt",
  ".srt",
  ".vtt",
  ".py",
  ".csv",
  ".yaml",
  ".yml",
  ".html",
  ".css",
  ".js"
]);
const HYPERFRAMES = "hyperframes@0.10.29";
const HYPERFRAMES_BLOCKED = [
  "events",
  "usage",
  "feedback",
  "share",
  "publish",
  "cloud",
  "lambda",
  "cloudrun",
  "skills",
  "upgrade",
  "open",
  "catch-up",
  "auth",
  "auto",
  "media-use",
  "reverse",
  "templates",
  "billing",
  "update",
  "memory",
  "figma",
  "present",
  "telemetry"
];
const COMPOSE = ["init", "check", "frames", "preview", "render", "hyperframes"];
const LANES = ["Footage", "Graphics", "Overlays", "Captions", "Sound"];
const SNAPSHOT_BATCH = 20;
const SNAPSHOT_BYTES = 2_000_000;
const PEAK_RATE = 4000;
const PEAKS_PER_SECOND = 25;
const PEAKS_MAX = 1500;
const INLINE_MAX = 512 * 1024;
const RENDER_ENV = [
  "CUTROOM_HOME",
  "CUTROOM_CORE",
  "CUTROOM_ENGINE",
  "CUTROOM_ASSETS",
  "CUTROOM_ACCOUNT",
  "CUTROOM_WORKSPACE",
  "CUTROOM_PROJECT",
  "CUTROOM_BRAND_KIT"
];
const RENDER_DONE = new Set(["done", "failed", "canceled"]);
const SKIP =
  /(^|\/)(\.DS_Store|\.git|\.cutroom|\.hyperframes|\.thumbnails|\.transcode-cache|\.waveform-cache|__pycache__|node_modules|\.review|\.live|(?:sullyedit|cutroom)_chunks[^/]*)(\/|$)|\.(tmp|log)$/;
const LARGE_BYTES = 25 * 1024 * 1024;
const LIVE_PREVIEWED = /\.(mp4|mov|m4v)$/i;
const LIVE_LEFT_OUT = /^(frames|renders)\//;
const LIVE_REF = /\b(?:src|href)=["']([^"'#?]+)/g;
const AV = /\.(mp4|mov|m4v|mkv|webm|m4a|mp3|wav|aac|aiff?)$/i;
const TYPES = {
  ".mp4": "video/mp4",
  ".mov": "video/quicktime",
  ".m4a": "audio/mp4",
  ".mp3": "audio/mpeg",
  ".wav": "audio/wav",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".png": "image/png",
  ".webp": "image/webp",
  ".gif": "image/gif",
  ".svg": "image/svg+xml",
  ".json": "application/json",
  ".md": "text/markdown; charset=utf-8",
  ".txt": "text/plain; charset=utf-8"
};

const argv = process.argv.slice(2);
const dashes = argv.indexOf("--");
const [cmd, ...args] = dashes < 0 ? argv : argv.slice(0, dashes);
const tail = dashes < 0 ? [] : argv.slice(dashes + 1);
const LOCAL_ONLY = new Set(["link", "unlink", "compose"]);
const BOOL_FLAGS = new Set([
  "no-video",
  "include-media",
  "text-only",
  "local",
  "upload",
  "wait",
  "stop"
]);
const takesValue = (a) => a?.startsWith("--") && !BOOL_FLAGS.has(a.slice(2));
const flags = Object.fromEntries(
  args.flatMap((a, i) =>
    a.startsWith("--") ? [[a.slice(2), BOOL_FLAGS.has(a.slice(2)) || args[i + 1]]] : []
  )
);
const positional = args.filter((a, i) => !a.startsWith("--") && !takesValue(args[i - 1]));

try {
  if (cmd && cmd !== "help" && !LOCAL_ONLY.has(cmd) && (!CONVEX_URL || !KEY)) {
    throw new Error(
      "not signed in: open the Cutroom app and sign in (or set CUTROOM_KEY and CONVEX_URL)"
    );
  }
  if (cmd === "push")
    await push(folder(positional[0]), flags.only, {
      includeMedia: !!flags["include-media"],
      textOnly: !!flags["text-only"]
    });
  else if (cmd === "pull") await pull(folder(positional[0]));
  else if (cmd === "publish")
    await publish(positional[0], videoDir(positional[1]), positional.slice(2), flags);
  else if (cmd === "live") await pushLive({ dir: videoDir(positional[0]), slug: positional[1] });
  else if (cmd === "final") await promoteFinal(videoDir(positional[0]), positional.slice(1));
  else if (cmd === "wait") await waitFor(videoDir(positional[0]), flags.kind);
  else if (cmd === "watch") await watch(positional[0] && videoDir(positional[0]));
  else if (cmd === "script") await sendScript(positional[0], flags);
  else if (cmd === "script-feedback") await scriptFeedback(flags);
  else if (cmd === "scripts") await listScripts(flags.project);
  else if (cmd === "link") link(positional[0], positional[1], flags.videos);
  else if (cmd === "unlink") unlink(positional[0]);
  else if (cmd === "compose")
    await compose({
      action: positional[0],
      dir: videoDir(positional[1]),
      slug: positional[2],
      flags,
      tail
    });
  else if (cmd === "render")
    await render({
      dir: videoDir(positional[0]),
      words: tail,
      local: !!flags.local,
      include: args.flatMap((a, i) => (args[i - 1] === "--include" ? [a] : []))
    });
  else {
    console.log(readFileSync(fileURLToPath(import.meta.url), "utf8").split("*/")[0]);
    process.exit(cmd && cmd !== "help" ? 1 : 0);
  }
} catch (error) {
  console.error(`cutroom: ${error.message}`);
  process.exit(1);
}

/* ---------- commands ---------- */

async function push(dir, only, { includeMedia = false, textOnly = false, extra = [], paths } = {}) {
  const skipped = [];
  const keep = (p) => {
    if (textOnly) return TEXT_EXT.has(extname(p).toLowerCase());
    if (includeMedia) return true;
    if (AV.test(p) || statSync(F.toLocal(p)).size > LARGE_BYTES) {
      skipped.push(p);
      return false;
    }
    return true;
  };
  const local = paths ?? [
    ...new Set([
      ...listFiles(F.toLocal(dir))
        .map((abs) => F.toCutroom(abs))
        .filter((p) => !only || p.startsWith(`${dir}/${only}`))
        .filter(keep),
      ...extra
    ])
  ];
  if (skipped.length)
    console.log(
      `${dir}: left ${skipped.length} media/large files on this machine (--include-media to send them)`
    );
  const remote = new Map(
    (await convex("query", "files:manifest", { prefix: dir })).map((f) => [f.path, f])
  );

  const changed = [];
  const hashes = [];
  for (const path of local) {
    const abs = F.toLocal(path);
    const { size, sha256 } = await settledHash(abs);
    hashes.push(`${path}:${sha256}`);
    if (remote.get(path)?.sha256 === sha256) continue;
    const contentType = TYPES[extname(path).toLowerCase()] ?? "application/octet-stream";
    const inline = TEXT_EXT.has(extname(path).toLowerCase()) && size <= INLINE_MAX;
    changed.push({ path, abs, size, sha256, contentType, inline });
  }
  if (!changed.length) {
    console.log(`${dir}: up to date (${local.length} files)`);
    return hashes;
  }

  const media = changed.filter((f) => !f.inline);
  const known = new Set(
    media.length
      ? await convex("query", "files:knownHashes", { sha256s: media.map((f) => f.sha256) })
      : []
  );
  // One call signs every media file; the key comes back even for bytes R2 already has.
  const links = media.length
    ? await convex("action", "media:uploadUrls", {
        items: media.map(({ sha256, contentType }) => ({ sha256, contentType }))
      })
    : [];
  const linkBySha = new Map(links.map((l) => [l.sha256, l]));

  let uploaded = 0;
  for (const f of media.filter((f) => !known.has(f.sha256))) {
    process.stdout.write(`  ↑ ${f.path} (${mb(f.size)})\n`);
    const res = await fetch(linkBySha.get(f.sha256).url, {
      method: "PUT",
      headers: { "content-type": f.contentType, "content-length": String(f.size) },
      body: Readable.toWeb(createReadStream(f.abs)),
      duplex: "half"
    }).catch((error) => {
      if (statSync(f.abs).size !== f.size) {
        throw new Error(
          `${f.path} changed while uploading (still being written?). Push again once it's done.`
        );
      }
      throw error;
    });
    if (!res.ok) throw new Error(`upload failed for ${f.path}: ${res.status} ${await res.text()}`);
    uploaded += f.size;
  }

  // Commit in batches to stay well under Convex's per-mutation limits.
  const rows = changed.map((f) => ({
    path: f.path,
    sha256: f.sha256,
    size: f.size,
    contentType: f.contentType,
    ...(f.inline ? { text: readFileSync(f.abs, "utf8") } : { r2Key: linkBySha.get(f.sha256).key })
  }));
  for (let i = 0; i < rows.length; i += 40) {
    await convex("mutation", "files:commit", { files: rows.slice(i, i + 40) });
  }
  console.log(`${dir}: pushed ${changed.length} changed files, uploaded ${mb(uploaded)}`);
  return hashes;
}

async function fetchTexts(files) {
  const texts = new Map();
  let batch = [];
  let bytes = 0;
  const flush = async () => {
    if (!batch.length) return;
    for (const f of await convex("query", "files:texts", { paths: batch }))
      texts.set(f.path, f.text);
    batch = [];
    bytes = 0;
  };
  for (const f of files) {
    if (batch.length >= 50 || (batch.length && bytes + f.size > 4 * 1024 * 1024)) await flush();
    batch.push(f.path);
    bytes += f.size;
  }
  await flush();
  return texts;
}

async function pull(dir, { only } = {}) {
  const remote = (await convex("query", "files:manifest", { prefix: dir })).filter((f) =>
    only ? f.path === only : !SKIP.test(f.path)
  );
  const stale = [];
  for (const f of remote) {
    const abs = F.toLocal(f.path);
    if (existsSync(abs) && statSync(abs).size === f.size && (await hashFile(abs)) === f.sha256)
      continue;
    stale.push(f);
  }
  if (!stale.length) return console.log(`${dir}: up to date (${remote.length} files)`);

  const media = stale.filter((f) => f.r2Key);
  const links = media.length
    ? await convex("action", "media:downloadUrls", {
        keys: [...new Set(media.map((f) => f.r2Key))]
      })
    : [];
  const urlByKey = new Map(links.map((l) => [l.key, l.url]));
  const texts = await fetchTexts(stale.filter((f) => f.hasText && f.text === undefined));

  let downloaded = 0;
  for (const f of stale) {
    const abs = F.toLocal(f.path);
    mkdirSync(dirname(abs), { recursive: true });
    const text = f.text ?? texts.get(f.path);
    if (text !== undefined) {
      writeFileSync(abs, text);
      continue;
    }
    if (f.hasText) continue;
    process.stdout.write(`  ↓ ${f.path} (${mb(f.size)})\n`);
    const res = await fetch(urlByKey.get(f.r2Key));
    if (!res.ok) throw new Error(`download failed for ${f.path}: ${res.status}`);
    const tmp = `${abs}.tmp`;
    const fh = await open(tmp, "w");
    await pipeline(Readable.fromWeb(res.body), fh.createWriteStream());
    await rename(tmp, abs);
    downloaded += f.size;
  }
  console.log(`${dir}: pulled ${stale.length} files, downloaded ${mb(downloaded)}`);
}

async function pushLive({ dir, slug }) {
  if (!slug) throw new Error('which edit? e.g. cutroom live "<video folder>" my_reel');
  const comp = `${dir}/edit/${slug}`;
  if (!F.exists(`${comp}/index.html`)) throw new Error(`${comp}/index.html not found`);
  const files = listFiles(F.toLocal(comp))
    .map((abs) => F.toCutroom(abs))
    .filter((path) => !LIVE_LEFT_OUT.test(path.slice(comp.length + 1)));
  const missing = [];
  const refs = liveRefs({ dir, comp, files, missing });
  const paths = [];
  for (const path of new Set([...files, ...refs])) {
    const source = LIVE_PREVIEWED.test(path) ? livePreview(path) : path;
    if (source) paths.push(source);
    else missing.push(path);
  }
  const hashes = await push(dir, null, { paths });
  const stamp = createHash("sha256")
    .update([...hashes.sort(), ...missing.sort()].join("\n"))
    .digest("hex")
    .slice(0, 16);
  await convex("mutation", "lives:set", { path: comp, stamp, complete: !missing.length });
  if (missing.length)
    console.log(`${comp}: plays as the MP4 elsewhere; left out ${missing.join(", ")}`);
  else console.log(`${comp}: plays live on cutroom.so`);
  return { complete: !missing.length, paths, stamp };
}

async function keepVersion({ reviewId, version, paths, stamp }) {
  const batches = [[]];
  let bytes = 0;
  for (const path of paths) {
    const size = TEXT_EXT.has(extname(path).toLowerCase())
      ? Math.min(statSync(F.toLocal(path)).size, INLINE_MAX)
      : 0;
    if (batches.at(-1).length >= SNAPSHOT_BATCH || bytes + size > SNAPSHOT_BYTES) {
      batches.push([]);
      bytes = 0;
    }
    batches.at(-1).push(path);
    bytes += size;
  }
  for (const [i, batch] of batches.entries())
    await convex("mutation", "lives:snapshot", {
      reviewId,
      version,
      paths: batch,
      ...(i === batches.length - 1 ? { stamp } : {})
    });
}

async function liveVersionOf({ dir, slug }) {
  const review = (await convex("query", "reviews:list", {})).find(
    (r) => r.dir === dir && r.kind === "render" && r.stem === slug
  );
  return { latest: review?.latest ?? 0, live: !!review?.live && !review.file };
}

async function publishLive({ dir, slug, opts }) {
  if (!slug) throw new Error('which edit? e.g. cutroom publish live "<video folder>" my_reel');
  const comp = `${dir}/edit/${slug}`;
  if (!F.exists(`${comp}/index.html`)) throw new Error(`${comp}/index.html not found`);
  const { complete, paths, stamp } = await pushLive({ dir, slug });
  if (!complete)
    throw new Error(
      `${comp} can't play live (see above): move those files into edit/${slug}/assets/ or render it`
    );
  const version = Number(opts.version ?? (await liveVersionOf({ dir, slug })).latest + 1);
  const { beats, words } = await timelineOf({ dir, slug });
  const copy = Object.fromEntries(
    ["caption", "script"]
      .map((field) => [field, `${dir}/edit/${slug}.${field}.md`])
      .filter(([, path]) => F.exists(path))
      .map(([field, path]) => [field, readFileSync(F.toLocal(path), "utf8").trim()])
  );
  await push(dir, "edit/", { textOnly: true });
  const id = await convex("mutation", "reviews:publish", {
    videoPath: dir,
    kind: "render",
    stem: slug,
    version,
    video: "",
    live: comp,
    beats,
    words,
    ...copy,
    ...(opts.title ? { title: opts.title } : {}),
    ...(process.env.CUTROOM_CHAT_ID ? { chatId: process.env.CUTROOM_CHAT_ID } : {})
  });
  await keepVersion({ reviewId: id, version, paths, stamp }).catch((error) =>
    console.log(`  v${version} won't replay after the next version: ${error.message}`)
  );
  console.log(`published live ${slug} v${version} → review ${id} (no render)`);
}

function liveRefs({ dir, comp, files, missing }) {
  const edit = `${dir}/edit/`;
  const decode = (ref) => {
    try {
      return decodeURIComponent(ref);
    } catch {
      return ref;
    }
  };
  const refs = files
    .filter((path) => extname(path) === ".html")
    .flatMap((page) =>
      [...readFileSync(F.toLocal(page), "utf8").matchAll(LIVE_REF)]
        .map(([, ref]) => ref.trim())
        .filter((ref) => ref && !/^([a-z][\w+.-]*:|\/)/i.test(ref))
        .map((ref) => {
          const candidates = [join(comp, decode(ref)), join(dirname(page), decode(ref))];
          return (
            candidates.find((path) => path.startsWith(edit) && F.exists(path)) ?? candidates[0]
          );
        })
    );
  return [...new Set(refs)].filter((path) => {
    if (path.startsWith(edit) && F.exists(path)) return true;
    missing.push(path);
    return false;
  });
}

function livePreview(path) {
  const source = F.toLocal(path);
  const target = join(dirname(source), ".live", basename(path));
  if (existsSync(target) && statSync(target).mtimeMs >= statSync(source).mtimeMs)
    return F.toCutroom(target);
  mkdirSync(dirname(target), { recursive: true });
  const partial = `${target}.part.mp4`;
  process.stdout.write(`  making the live preview of ${basename(path)}\n`);
  const run = spawnSync(
    process.env.CUTROOM_FFMPEG ?? "ffmpeg",
    [
      ["-y", "-v", "error", "-i", source],
      ["-vf", "scale='if(gt(iw,ih),-2,min(720,iw))':'if(gt(iw,ih),min(720,ih),-2)'"],
      ["-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-g", "30"],
      ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", partial]
    ].flat(),
    { stdio: ["ignore", "ignore", "pipe"] }
  );
  if (run.error || run.status !== 0 || !statSync(partial, { throwIfNoEntry: false })?.size) {
    rmSync(partial, { force: true });
    return null;
  }
  renameSync(partial, target);
  return F.toCutroom(target);
}

/**
 * Pushes the video's edit files, then posts a storyboard or render version to the review queue.
 * Storyboards read beats + transcript from edit/storyboard.json.
 */
async function publish(kind, dir, files, opts) {
  if (kind === "live") {
    const publishedAt = Date.now();
    await publishLive({ dir, slug: files[0], opts });
    if (opts.wait) await waitFor(dir, "render", publishedAt);
    return;
  }
  if (kind !== "render" && kind !== "storyboard")
    throw new Error("publish live|render|storyboard <video dir> <file>…");
  if (!files.length) throw new Error("which file? e.g. edit/my_video_v2.mp4");
  if (files.length > 1 && kind === "storyboard")
    throw new Error("a video has one storyboard: publish one file");
  if (files.length > 1 && (opts.title || opts.version))
    throw new Error("--title and --version apply to one file at a time");
  const publishedAt = Date.now();
  for (const file of files) await publishOne(kind, dir, file, opts);
  if (kind === "render") await printVariations(dir);
  if (opts.wait) await waitFor(dir, kind, publishedAt);
}

async function printVariations(dir) {
  const renders = (await convex("query", "reviews:list", {})).filter(
    (r) => r.dir === dir && r.kind === "render"
  );
  if (renders.length < 2) return;
  console.log(
    `${dir} has ${renders.length} variations: ${renders.map((r) => `${r.stem} v${r.latest}`).join(", ")}`
  );
}

async function publishOne(kind, dir, fileArg, opts) {
  const videoRel = fileArg.startsWith(`${dir}/`) ? fileArg.slice(dir.length + 1) : fileArg;
  const video = `${dir}/${videoRel}`;
  if (!F.exists(video)) throw new Error(`${video} not found`);
  const editDir = dirname(video);

  const file = videoRel.split("/").pop();
  let stem, version;
  if (kind === "storyboard") {
    // Older videos published their storyboard as "sully_storyboard"; keep that series going.
    stem = F.exists(`${editDir}/storyboard.json`) ? "storyboard" : "sully_storyboard";
    version = Number(file.match(/^base(?:_v(\d+))?\.mp4$/)?.[1] ?? 1);
  } else {
    ({ stem, version } = renderName(file));
  }
  if (opts.version) version = Number(opts.version);

  const { beats, words } =
    kind === "render" && editDir === `${dir}/edit`
      ? await timelineOf({ dir, slug: stem })
      : storyboardOf(F.toLocal(editDir));
  const images = [
    [["storyboard_board.jpg", "sully_storyboard_board.jpg"], "Storyboard board"],
    ...(kind === "render" ? [[["cue_check.jpg", "sully_cue_check.jpg"], "Cue check"]] : [])
  ]
    .map(([names, label]) => [names.find((n) => F.exists(`${editDir}/${n}`)), label])
    .filter(([name]) => name)
    .map(([name, label]) => ({ label, path: `${editDir}/${name}` }));

  const preview = reviewCopy(video);

  await push(dir, relative(dir, editDir) + "/", {
    textOnly: true,
    extra: [video, ...(preview ? [preview] : []), ...images.map((i) => i.path)]
  });

  const copy = Object.fromEntries(
    ["caption", "script"]
      .map((field) => [field, `${editDir}/${stem}.${field}.md`])
      .filter(([, path]) => F.exists(path))
      .map(([field, path]) => [field, readFileSync(F.toLocal(path), "utf8").trim()])
  );

  const id = await convex("mutation", "reviews:publish", {
    videoPath: dir,
    kind,
    stem,
    version,
    video,
    ...(preview ? { preview } : {}),
    images,
    beats,
    words,
    ...copy,
    ...(opts.title ? { title: opts.title } : {}),
    // From a Cutroom chat this ties the review to it, so the user's notes wake it up.
    ...(process.env.CUTROOM_CHAT_ID ? { chatId: process.env.CUTROOM_CHAT_ID } : {})
  });
  console.log(`published ${kind} ${stem} v${version} → review ${id}`);
  if (kind === "render" && F.exists(`${editDir}/${stem}/index.html`))
    await pushLive({ dir, slug: stem }).catch((error) =>
      console.log(`  live preview not synced: ${error.message}`)
    );
}

function reviewCopy(video) {
  const source = F.toLocal(video);
  const path = `${dirname(video)}/.review/${basename(video)}`;
  const target = F.toLocal(path);
  if (existsSync(target) && statSync(target).mtimeMs >= statSync(source).mtimeMs) return path;
  mkdirSync(dirname(target), { recursive: true });
  const partial = `${target}.part.mp4`;
  process.stdout.write(`  making the review copy of ${basename(video)}\n`);
  const run = spawnSync(
    process.env.CUTROOM_FFMPEG ?? "ffmpeg",
    [
      "-y",
      "-v",
      "error",
      "-i",
      source,
      "-vf",
      "scale='if(gt(iw,ih),-2,min(720,iw))':'if(gt(iw,ih),min(720,ih),-2)'",
      "-c:v",
      "libx264",
      "-preset",
      "veryfast",
      "-crf",
      "26",
      "-maxrate",
      "2500k",
      "-bufsize",
      "5000k",
      "-pix_fmt",
      "yuv420p",
      "-c:a",
      "aac",
      "-b:a",
      "128k",
      "-movflags",
      "+faststart",
      partial
    ],
    { stdio: ["ignore", "ignore", "pipe"] }
  );
  if (run.error || run.status !== 0 || statSync(partial, { throwIfNoEntry: false })?.size === 0) {
    rmSync(partial, { force: true });
    console.log(
      `  no review copy (${run.error?.code ?? run.stderr?.toString().trim().split("\n").pop()}); the app plays the full file`
    );
    return undefined;
  }
  if (statSync(partial).size >= statSync(source).size) {
    rmSync(partial, { force: true });
    return undefined;
  }
  renameSync(partial, target);
  return path;
}

/** Copies finished cuts to final/<slug>.mp4 with their caption and script. No files: every approved cut. */
async function sendScript(fileArg, { project, title: titleFlag }) {
  if (!fileArg) throw new Error("which file? e.g. cutroom script edit/hook.script.md");
  const abs = resolve(fileArg);
  if (!existsSync(abs)) throw new Error(`${fileArg} not found`);
  const raw = readFileSync(abs, "utf8").trim();
  const heading = raw.match(/^#\s+(.+)\n+/);
  const title =
    (typeof titleFlag === "string" && titleFlag) ||
    heading?.[1].trim() ||
    basename(abs)
      .replace(/(\.script)?\.(md|txt)$/i, "")
      .replace(/[-_]+/g, " ");
  const text = heading && typeof titleFlag !== "string" ? raw.slice(heading[0].length) : raw;
  const slug = typeof project === "string" ? project : undefined;
  const existing = (await convex("query", "scripts:list", { project: slug })).find(
    (s) => s.title === title
  );
  if (existing) {
    if (existing.text !== text)
      await convex("mutation", "files:commit", { files: [await snapshot(existing)] });
    await convex("mutation", "scripts:update", { id: existing.id, text });
    return console.log(`updated script "${title}" on the phone (${existing.id})`);
  }
  const id = await convex("mutation", "scripts:create", { title, text, project: slug });
  console.log(`added script "${title}" to the phone (${id})`);
}

async function scriptFeedback({ project, title }) {
  const scripts = await convex("query", "scripts:list", {
    project: typeof project === "string" ? project : undefined
  });
  const index = await convex("query", "files:textIndex", { prefix: "script-reviews" });
  const reviewed = new Set(
    index.filter((f) => /\/(vote|note)-/.test(f.path)).map((f) => f.path.split("/")[1])
  );
  const results = [];
  for (const s of scripts.filter((s) => reviewed.has(s.id) && (!title || s.title === title))) {
    const review = await readReviews(convex, s.id);
    const text = await summary(s, review);
    if (text) results.push({ text, at: Math.max(...review.feedback.map((f) => f.at)) });
  }
  console.log(
    results
      .sort((a, b) => b.at - a.at)
      .slice(0, 10)
      .map((r) => r.text)
      .join("\n\n") || "No script feedback yet."
  );
}

async function listScripts(project) {
  const scripts = await convex("query", "scripts:list", {
    project: typeof project === "string" ? project : undefined
  });
  if (!scripts.length) return console.log("no scripts");
  for (const s of scripts)
    console.log(
      `${s.id}  ${s.title}${s.project ? `  [${s.project}]` : ""}  (${s.text.length} chars)`
    );
}

async function promoteFinal(dir, files) {
  const renders = (await convex("query", "reviews:list", {})).filter(
    (r) => r.dir === dir && r.kind === "render"
  );
  const videos = files.length
    ? files.map((f) => (f.startsWith(`${dir}/`) ? f : `${dir}/${f}`))
    : renders.filter((r) => r.status === "approved").map((r) => r.file);
  if (!videos.length)
    throw new Error(`no approved cut in ${dir}: name the file, e.g. edit/my_video_v2.mp4`);

  mkdirSync(F.toLocal(`${dir}/final`), { recursive: true });
  const finals = [];
  for (const video of videos) {
    const { stem } = renderName(basename(video));
    if (!F.exists(video)) await pull(dirname(video), { only: video });
    if (!F.exists(video)) throw new Error(`${video} not found`);
    const target = `${dir}/final/${stem}.mp4`;
    copyFileSync(F.toLocal(video), F.toLocal(target));
    finals.push(target);

    const review = renders.find((r) => r.stem === stem);
    const detail = review && (await convex("query", "reviews:get", { id: review.id }));
    const published = detail?.versions.find((v) => v.file === video);
    for (const field of ["caption", "script"]) {
      const source = `${dirname(video)}/${stem}.${field}.md`;
      const text =
        published?.[field] || (F.exists(source) ? readFileSync(F.toLocal(source), "utf8") : "");
      if (text) writeFileSync(F.toLocal(`${dir}/final/${stem}.${field}.md`), `${text.trim()}\n`);
    }
    console.log(`final: ${basename(video)} → ${F.toLocal(target)}`);
  }
  await push(dir, "final/", { textOnly: true, extra: finals });
}

function printEvent(e) {
  console.log(
    JSON.stringify({
      action: e.action,
      kind: e.kind,
      reel: e.videoPath,
      version: e.version,
      notes: e.notes
    })
  );
}

/**
 * Blocks until the next Send to Claude / Approve on this video (optionally one kind), then
 * prints the next step and exits. Only events after `since` count, so old notes don't fire.
 */
async function waitFor(dir, kind, since = Date.now()) {
  console.log(`waiting for notes in Cutroom on ${dir}${kind ? ` (${kind})` : ""}…`);
  const e = await new Promise((resolve, reject) => {
    const stop = followReviewEvents({
      after: since,
      onEvents: (events) => {
        const match = events.find((e) => e.videoPath === dir && (!kind || e.kind === kind));
        if (!match) return;
        stop();
        resolve(match);
      },
      onError: (error) => {
        stop();
        reject(error);
      }
    });
  });
  const what = e.kind === "storyboard" ? "storyboard" : `render v${e.version}`;
  if (e.action === "approved") {
    console.log(`\nApproved: the ${what}.`);
    console.log(
      e.kind === "storyboard"
        ? "Next: start building the edit."
        : `Next: it's done. Run: cutroom final "${dir}"`
    );
  } else {
    console.log(`\nNotes on the ${what}:`);
    for (const n of e.notes) console.log(`- ${n}`);
    console.log("Next: make the changes, publish the next version with --wait again.");
  }
  printEvent(e);
}

/** One JSON line per review event, optionally only for one video folder. Feed it to Monitor. */
async function watch(dir) {
  console.log(`watching for review events${dir ? ` on ${dir}` : ""} (ctrl-c to stop)`);
  await new Promise((_, reject) => {
    followReviewEvents({
      after: Date.now(),
      onEvents: (events) => {
        for (const e of events) if (!dir || e.videoPath === dir) printEvent(e);
      },
      onError: reject
    });
  });
}

/**
 * Calls onEvents with each batch of review events newer than `after`. Subscribes over Convex's
 * sync socket, so the query only runs again when an event is added; Node without WebSocket
 * (before 22) polls instead, slowing to once every 30s while nothing happens.
 */
function followReviewEvents({ after: since, onEvents, onError }) {
  let after = since;
  let stopped = false;
  let socket;
  let timer;
  const take = (events) => {
    after = Math.max(after, ...events.map((e) => e.createdAt));
    onEvents(events);
  };
  const poll = async (delay) => {
    try {
      const events = await convex("query", "reviews:events", { after });
      if (stopped) return;
      const next = events.length ? POLL_MIN : delay;
      if (events.length) take(events);
      if (!stopped) timer = setTimeout(() => poll(Math.min(next * 1.5, POLL_MAX)), next);
    } catch (error) {
      onError(error);
    }
  };
  const connect = () => {
    if (typeof WebSocket === "undefined") return void poll(POLL_MIN);
    const ws = (socket = new WebSocket(
      `${CONVEX_URL.replace(/^http/, "ws")}/api/${SYNC_VERSION}/sync`
    ));
    let opened = false;
    let version = 0;
    let queryId = 0;
    const send = (message) => ws.send(JSON.stringify(message));
    const subscribe = () => {
      const modifications = queryId ? [{ type: "Remove", queryId }] : [];
      queryId += 1;
      modifications.push({
        type: "Add",
        queryId,
        udfPath: "reviews:events",
        args: [{ key: KEY, after }]
      });
      send({ type: "ModifyQuerySet", baseVersion: version, newVersion: ++version, modifications });
    };
    ws.onopen = () => {
      opened = true;
      send({
        type: "Connect",
        sessionId: randomUUID(),
        connectionCount: 0,
        lastCloseReason: "InitialConnect",
        clientTs: Date.now()
      });
      subscribe();
    };
    ws.onmessage = ({ data }) => {
      const message = JSON.parse(data);
      if (message.type === "FatalError") return ws.close();
      if (message.type !== "Transition") return;
      for (const m of message.modifications) {
        if (m.queryId !== queryId) continue;
        if (m.type === "QueryFailed") {
          stopped = true;
          ws.close();
          return onError(new Error(`reviews:events: ${m.errorMessage}`));
        }
        if (m.type === "QueryUpdated" && m.value?.length) {
          take(m.value);
          if (!stopped) subscribe();
        }
      }
    };
    ws.onclose = () => {
      if (stopped) return;
      if (!opened) return void poll(POLL_MIN);
      timer = setTimeout(connect, 5000);
    };
  };
  connect();
  return () => {
    stopped = true;
    clearTimeout(timer);
    socket?.close();
  };
}

async function render({ dir, words, local, include, inputs }) {
  if (!words.length) throw new Error('what to run? cutroom render "<video folder>" -- python3 …');
  const command =
    words.length === 1 ? words[0] : words.map((w) => `'${w.replace(/'/g, `'\\''`)}'`).join(" ");
  const video = F.toLocal(dir);
  const cloud = !local && (await convex("query", "workspaces:cloudRender", {}));
  if (!cloud) {
    const done = spawnSync("bash", ["-c", command], { stdio: "inherit", cwd: video });
    process.exit(done.status ?? 1);
  }
  const core = process.env.CUTROOM_CORE ?? dirname(dirname(fileURLToPath(import.meta.url)));
  const paths = inputs ?? renderInputs({ dir, core, include });

  const cache = hashCache();
  const files = [];
  for (const abs of paths) files.push({ path: abs, ...(await cache.hash(abs)) });
  cache.save();
  const total = files.reduce((n, f) => n + f.size, 0);
  console.log(`cloud render: ${files.length} files, ${mb(total)}`);

  const missing = await convex("action", "renders:prepare", {
    sha256s: files.map((f) => f.sha256)
  });
  const bySha = new Map(files.map((f) => [f.sha256, f]));
  let sent = 0;
  const queue = [...missing];
  const upload = async () => {
    for (let next = queue.shift(); next; next = queue.shift()) {
      const f = bySha.get(next.sha256);
      if (f.size > LARGE_BYTES)
        process.stdout.write(`  ↑ ${relative(process.cwd(), f.path)} (${mb(f.size)})\n`);
      const res = await retrying(() =>
        fetch(next.url, {
          method: "PUT",
          headers: { "content-type": "application/octet-stream", "content-length": String(f.size) },
          body: Readable.toWeb(createReadStream(f.path)),
          duplex: "half"
        })
      );
      if (!res.ok)
        throw new Error(`upload failed for ${f.path}: ${res.status} ${await res.text()}`);
      sent += f.size;
    }
  };
  await Promise.all(Array.from({ length: 8 }, upload));
  if (sent) console.log(`uploaded ${mb(sent)}`);

  const env = Object.fromEntries(
    (inputs ? [] : RENDER_ENV).flatMap((name) =>
      process.env[name] ? [[name, process.env[name]]] : []
    )
  );
  if (!inputs) {
    env.CUTROOM_CORE = core;
    env.PYTHONPATH = join(core, "engine");
  }
  const renderId = await convex("mutation", "renders:start", {
    command,
    cwd: video,
    collect: video,
    env,
    files
  });
  const stop = () => {
    convex("mutation", "renders:cancel", { renderId })
      .catch(() => {})
      .finally(() => process.exit(130));
  };
  process.once("SIGINT", stop);
  process.once("SIGTERM", stop);

  let shown = "";
  let status = "";
  for (;;) {
    const job = await convex("query", "renders:get", { renderId });
    if (job.status !== status && !RENDER_DONE.has(job.status)) {
      status = job.status;
      console.log(`cloud render: ${status}`);
    }
    if (job.log && job.log !== shown) {
      const anchor = shown.slice(-300);
      const at = anchor ? job.log.lastIndexOf(anchor) : -1;
      process.stdout.write(at >= 0 ? job.log.slice(at + anchor.length) : job.log);
      shown = job.log;
    }
    if (RENDER_DONE.has(job.status)) {
      await bringBack(video, job.outputs, cache);
      cache.save();
      if (job.status === "done") return console.log("cloud render: done");
      throw new Error(
        job.status === "canceled"
          ? "cloud render canceled"
          : (job.error ?? `the command exited with ${job.exitCode}`)
      );
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
}

function renderInputs({ dir, core, include }) {
  const slug = dir.split("/")[1];
  const videos = F.toLocal(`projects/${slug}/videos`);
  const inside = (abs, root) => abs === root || abs.startsWith(`${root}/`);
  const projectRoot = F.toLocal(`projects/${slug}`);
  const project = existsSync(projectRoot)
    ? listFiles(projectRoot).filter((abs) => !inside(abs, videos))
    : [];
  const account = existsSync(F.toLocal("account")) ? listFiles(F.toLocal("account")) : [];
  const extra = include.flatMap((p) => {
    const abs = resolve(process.cwd(), p);
    if (!existsSync(abs)) throw new Error(`--include ${p}: not found`);
    return statSync(abs).isDirectory() ? listFiles(abs) : [abs];
  });
  return [
    ...new Set([...listFiles(F.toLocal(dir)), ...project, ...account, ...listFiles(core), ...extra])
  ];
}

async function retrying(send, tries = 5) {
  for (let attempt = 1; ; attempt++) {
    try {
      const res = await send();
      if ((res.status < 500 && res.status !== 429) || attempt === tries) return res;
      await res.body?.cancel();
    } catch (error) {
      if (attempt === tries) throw error;
    }
    await new Promise((r) => setTimeout(r, 1000 * 2 ** attempt));
  }
}

async function bringBack(video, outputs, cache) {
  const wanted = [];
  for (const o of outputs) {
    if (!o.path.startsWith(`${video}/`) || o.path.split("/").includes("..")) continue;
    if (SKIP.test(o.path.slice(video.length + 1))) continue;
    if (existsSync(o.path) && (await cache.hash(o.path)).sha256 === o.sha256) continue;
    wanted.push(o);
  }
  if (!wanted.length) return;
  const links = new Map(
    (
      await convex("action", "media:downloadUrls", { keys: [...new Set(wanted.map((o) => o.key))] })
    ).map((l) => [l.key, l.url])
  );
  for (const o of wanted) {
    process.stdout.write(`  ↓ ${relative(process.cwd(), o.path)} (${mb(o.size)})\n`);
    const res = await retrying(() => fetch(links.get(o.key)));
    if (!res.ok || !res.body) throw new Error(`download failed for ${o.path}: ${res.status}`);
    mkdirSync(dirname(o.path), { recursive: true });
    const part = `${o.path}.part`;
    await pipeline(Readable.fromWeb(res.body), createWriteStream(part));
    renameSync(part, o.path);
  }
}

function hashCache() {
  const file = join(ROOT, ".cutroom/hashes.json");
  let saved = {};
  try {
    saved = JSON.parse(readFileSync(file, "utf8"));
  } catch {}
  const fresh = {};
  return {
    async hash(abs) {
      const st = statSync(abs);
      const stamp = `${st.size}:${st.mtimeMs}`;
      const hit = saved[abs];
      if (hit?.stamp === stamp) {
        fresh[abs] = hit;
        return { size: st.size, sha256: hit.sha256 };
      }
      const { size, sha256 } = await settledHash(abs);
      fresh[abs] = saved[abs] = { stamp: `${size}:${statSync(abs).mtimeMs}`, sha256 };
      return { size, sha256 };
    },
    save() {
      mkdirSync(dirname(file), { recursive: true });
      writeFileSync(file, JSON.stringify({ ...saved, ...fresh }));
    }
  };
}

/* ---------- helpers ---------- */

async function compose({ action, dir, slug, flags, tail }) {
  if (!COMPOSE.includes(action) || !slug)
    throw new Error(`compose ${COMPOSE.join("|")} "<video folder>" <slug>`);
  if (!/^[a-z0-9][a-z0-9_]*$/.test(slug))
    throw new Error(`the slug names the cut, in lowercase with underscores (got ${slug})`);
  const edit = F.toLocal(`${dir}/edit`);
  const home = join(edit, slug);
  const run = (args) => {
    const done = spawnSync("npx", ["--yes", HYPERFRAMES, ...args], {
      cwd: home,
      stdio: "inherit",
      env: {
        ...process.env,
        HYPERFRAMES_NO_TELEMETRY: "1",
        DO_NOT_TRACK: "1",
        NPM_CONFIG_UPDATE_NOTIFIER: "false"
      }
    });
    if (done.error)
      throw new Error(`could not run npx (Node 22+ is needed): ${done.error.message}`);
    if (done.status) process.exit(done.status);
  };

  if (action === "init") {
    if (existsSync(join(home, "index.html"))) throw new Error(`${home} already has an edit`);
    const [width, height] = (flags.size ?? "1080x1920").split("x").map(Number);
    if (!width || !height) throw new Error("--size is WIDTHxHEIGHT, e.g. 1080x1920");
    const template = join(dirname(dirname(fileURLToPath(import.meta.url))), "templates/compose");
    for (const abs of listFiles(template)) {
      const target = join(home, relative(template, abs));
      mkdirSync(dirname(target), { recursive: true });
      writeFileSync(
        target,
        readFileSync(abs, "utf8").replaceAll("__WIDTH__", width).replaceAll("__HEIGHT__", height)
      );
    }
    mkdirSync(join(home, "assets"), { recursive: true });
    return console.log(`started ${home}`);
  }

  if (!existsSync(join(home, "index.html")))
    throw new Error(`${home}/index.html not found: run compose init first`);
  if (action === "check") return run(["check"]);
  if (action === "hyperframes") {
    if (!tail.length) throw new Error(`compose hyperframes "<video folder>" <slug> -- <command>`);
    if (tail[0] === "render")
      throw new Error(
        `render with compose render "${dir}" ${slug}: it names the file for the version and runs in the cloud when Render in the cloud is on`
      );
    if (HYPERFRAMES_BLOCKED.includes(tail[0]))
      throw new Error(
        `hyperframes ${tail[0]} is off in Cutroom: it reports back, sends media to HeyGen, publishes or updates outside the pin`
      );
    if (tail[0] === "transcribe" && tail.some((arg) => /heygen|^--speakers/.test(arg)))
      throw new Error(
        "hyperframes transcribe runs on this machine only in Cutroom: use parakeet or whisper"
      );
    return run(tail);
  }
  if (action === "frames") {
    if (!flags.at) throw new Error("--at takes the seconds to capture, e.g. --at 1,8.5,20");
    const against = flags.against && resolve(F.toLocal(dir), flags.against);
    run([
      "snapshot",
      "--at",
      flags.at,
      "--no-end",
      "-o",
      join(home, "frames"),
      ...(against ? ["--against", against] : [])
    ]);
    return console.log(`frames in ${join(home, "frames")}`);
  }
  if (action === "preview") {
    if (flags.stop) return run(["preview", "--stop"]);
    return run(["preview", "--background", "--no-open", "--port", String(flags.port ?? 3002)]);
  }

  const partial = flags.start != null || flags.end != null;
  const versions = readdirSync(edit).flatMap((name) => {
    const m = name.match(/^(.+)_v(\d+)\.mp4$/);
    return m && m[1] === slug ? [Number(m[2])] : [];
  });
  const live = CONVEX_URL && KEY ? await liveVersionOf({ dir, slug }).catch(() => null) : null;
  const version = Number(
    flags.version ?? (live?.live ? live.latest : Math.max(0, ...versions, live?.latest ?? 0) + 1)
  );
  const out = partial
    ? join(home, "renders", `part_${flags.start ?? 0}_${flags.end ?? "end"}.mp4`)
    : join(edit, `${slug}_v${version}.mp4`);
  if (!partial && !flags.local && CONVEX_URL && KEY) {
    const cloud = await convex("query", "workspaces:cloudRender", {});
    if (cloud)
      return render({
        dir,
        words: [
          `cd edit/${slug} && HYPERFRAMES_NO_TELEMETRY=1 DO_NOT_TRACK=1 NPM_CONFIG_UPDATE_NOTIFIER=false npx --yes ${HYPERFRAMES} render -o ../${slug}_v${version}.mp4 --quiet`
        ],
        local: false,
        include: [],
        inputs: composeInputs({ video: F.toLocal(dir), home })
      });
  }
  mkdirSync(dirname(out), { recursive: true });
  const started = Date.now();
  run([
    "render",
    "-o",
    out,
    "--quiet",
    ...(flags.start != null ? ["--start", String(flags.start)] : []),
    ...(flags.end != null ? ["--end", String(flags.end)] : [])
  ]);
  console.log(`rendered ${out} in ${Math.round((Date.now() - started) / 1000)}s`);
}

function composeInputs({ video, home }) {
  const own = listFiles(home).filter((abs) => !/^(frames|renders)\//.test(relative(home, abs)));
  const linked = own
    .filter((abs) => /\.html?$/.test(abs))
    .flatMap((page) =>
      [...readFileSync(page, "utf8").matchAll(/\b(?:src|href)="([^"#?:]+)"/g)].map(([, ref]) =>
        resolve(dirname(page), ref)
      )
    )
    .filter((abs) => abs.startsWith(`${video}/`) && !abs.startsWith(`${home}/`) && existsSync(abs))
    .flatMap((abs) => (statSync(abs).isDirectory() ? [] : [abs]));
  return [...new Set([...own, ...linked])];
}

function compositionOf(home) {
  const file = join(home, "index.html");
  if (!existsSync(file)) return null;
  const html = readFileSync(file, "utf8");
  const round = (seconds) => Math.round(seconds * 1000) / 1000;
  const attr = (tag, name) => tag.match(new RegExp(`\\s${name}="([^"]*)"`))?.[1];
  const timed = [...html.matchAll(/<([a-z]+)\b[^>]*\sdata-start="[^"]*"[^>]*>/g)].map(
    ([tag, element]) => ({
      element,
      id: attr(tag, "id") ?? element,
      t0: Number(attr(tag, "data-start")),
      t1: round(Number(attr(tag, "data-start")) + Number(attr(tag, "data-duration") ?? 0)),
      src: attr(tag, "data-composition-src"),
      media: attr(tag, "src"),
      mediaStart: Number(attr(tag, "data-media-start") ?? 0),
      kind: attr(tag, "data-track-kind"),
      layout: attr(tag, "data-layout"),
      root: !!attr(tag, "data-composition-id") && !attr(tag, "data-composition-src")
    })
  );
  const duration = timed.find((c) => c.root)?.t1 ?? Math.max(0, ...timed.map((c) => c.t1));
  const clips = timed.filter((c) => !c.root && c.t1 > c.t0).sort((a, b) => a.t0 - b.t0);
  const lane = (c) =>
    c.element === "audio"
      ? "Sound"
      : c.element === "video"
        ? "Footage"
        : c.kind === "captions"
          ? "Captions"
          : c.src || c.kind === "graphics"
            ? "Graphics"
            : "Overlays";
  const soundOf = (c) =>
    c.element === "audio" && c.media && existsSync(join(home, c.media))
      ? { file: join(home, c.media), t0: c.t0, t1: c.t1, mediaStart: c.mediaStart }
      : null;
  const sounds = clips.flatMap((c) => soundOf(c) ?? []);
  const layers = clips
    .map((c) => {
      const sound = soundOf(c);
      const peaks = sound ? peaksOf(sound) : null;
      return {
        lane: lane(c),
        label: c.id.replace(/[-_]+/g, " "),
        t0: c.t0,
        t1: c.t1,
        ...(peaks ? { peaks } : {})
      };
    })
    .sort((a, b) => LANES.indexOf(a.lane) - LANES.indexOf(b.lane) || a.t0 - b.t0);
  const voice = sounds.reduce(
    (longest, s) => (!longest || s.t1 - s.t0 > longest.t1 - longest.t0 ? s : longest),
    null
  );
  const scenes = clips.filter((c) => lane(c) === "Graphics");
  const beats = [];
  let at = 0;
  let faces = 0;
  const face = (t0, t1) =>
    t1 - t0 > 0.05 &&
    beats.push({ id: `face_${++faces}`, t0, t1, layout: "face", visual: "", asset: "", cues: [] });
  for (const scene of scenes) {
    face(at, scene.t0);
    beats.push({
      id: scene.id,
      t0: scene.t0,
      t1: scene.t1,
      layout: scene.layout ?? "inset",
      visual: "",
      asset: scene.src ?? "",
      cues: []
    });
    at = Math.max(at, scene.t1);
  }
  face(at, duration);
  const captions = clips.find((c) => c.kind === "captions" && c.src);
  const captionFile = captions && join(home, captions.src);
  const words =
    captionFile && existsSync(captionFile)
      ? captionWords({ html: readFileSync(captionFile, "utf8"), offset: captions.t0 })
      : [];
  return { beats, layers, words, voice };
}

function peaksOf({ file, t0, t1, mediaStart }) {
  const seconds = t1 - t0;
  const run = spawnSync(
    process.env.CUTROOM_FFMPEG ?? "ffmpeg",
    [
      ["-v", "error", "-ss", String(mediaStart), "-t", String(seconds), "-i", file],
      ["-vn", "-ac", "1", "-ar", String(PEAK_RATE), "-f", "u8", "-"]
    ].flat(),
    { stdio: ["ignore", "pipe", "ignore"], maxBuffer: 256 * 1024 * 1024 }
  );
  if (run.error || run.status !== 0 || !run.stdout?.length) return null;
  const samples = run.stdout;
  const count = Math.max(4, Math.min(PEAKS_MAX, Math.round(seconds * PEAKS_PER_SECOND)));
  const each = (seconds * PEAK_RATE) / count;
  const peaks = Array.from({ length: count }, (_, i) => {
    let peak = 0;
    const end = Math.min(samples.length, Math.ceil((i + 1) * each));
    for (let at = Math.floor(i * each); at < end; at++)
      peak = Math.max(peak, Math.abs(samples[at] - 128));
    return peak;
  });
  const loudest = Math.max(...peaks);
  return loudest ? peaks.map((peak) => Math.round((peak / loudest) * 100)) : null;
}

async function timelineOf({ dir, slug }) {
  const composition = compositionOf(F.toLocal(`${dir}/edit/${slug}`));
  const timeline = withLayers({ ...storyboardOf(F.toLocal(`${dir}/edit`)), composition });
  if (timeline.words.length || !composition?.voice) return timeline;
  const words = await spokenWords({
    voice: composition.voice,
    cache: F.toLocal(`${dir}/edit/${slug}.transcript.json`)
  }).catch((error) => {
    console.log(`  no transcript: ${error.message}`);
    return [];
  });
  return { ...timeline, words };
}

async function spokenWords({ voice, cache }) {
  const { file, t0, t1, mediaStart } = voice;
  const source = [await hashFile(file), t0, t1, mediaStart].join(":");
  if (existsSync(cache)) {
    const saved = JSON.parse(readFileSync(cache, "utf8"));
    if (saved.source === source) return saved.words;
  }
  const scratch = mkdtempSync(join(tmpdir(), "cutroom-transcript-"));
  try {
    const mp3 = join(scratch, "voice.mp3");
    const made = spawnSync(
      process.env.CUTROOM_FFMPEG ?? "ffmpeg",
      [
        ["-y", "-v", "error", "-ss", String(mediaStart), "-t", String(t1 - t0), "-i", file],
        ["-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k", mp3]
      ].flat(),
      { stdio: ["ignore", "ignore", "pipe"] }
    );
    if (made.error || made.status !== 0) throw new Error("ffmpeg could not read the voice track");
    process.stdout.write(`  transcribing ${basename(file)}\n`);
    const res = await fetch(`${CONVEX_URL.replace(".convex.cloud", ".convex.site")}/transcribe`, {
      method: "POST",
      headers: { authorization: `Bearer ${KEY}`, "content-type": "audio/mpeg" },
      body: readFileSync(mp3)
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok || !body.words)
      throw new Error(body.error ?? `transcription failed (${res.status})`);
    const round = (seconds) => Math.round(seconds * 1000) / 1000;
    const words = body.words.map((w) => ({
      w: w.word,
      s: round(t0 + w.start),
      e: round(t0 + w.end)
    }));
    writeFileSync(cache, `${JSON.stringify({ source, words })}\n`);
    return words;
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

function captionWords({ html, offset }) {
  const round = (seconds) => Math.round(seconds * 1000) / 1000;
  const plain = (text) =>
    text
      .replace(/<[^>]+>/g, " ")
      .replace(/&#x([0-9a-f]+);/gi, (_, hex) => String.fromCodePoint(parseInt(hex, 16)))
      .replace(/&#(\d+);/g, (_, code) => String.fromCodePoint(Number(code)))
      .replace(/&amp;/g, "&")
      .replace(/&apos;/g, "'")
      .replace(/&quot;/g, '"')
      .replace(/&nbsp;/g, " ")
      .trim();
  return [...html.matchAll(/<(\w+)\b([^>]*\sdata-s="[^"]*"[^>]*)>([\s\S]*?)<\/\1>/g)].flatMap(
    ([, , attrs, inner]) => {
      const s = Number(attrs.match(/\sdata-s="([^"]*)"/)?.[1]);
      const e = Number(attrs.match(/\sdata-e="([^"]*)"/)?.[1]);
      const spoken = plain(inner).split(/\s+/).filter(Boolean);
      if (!spoken.length || !(e > s)) return [];
      const each = (e - s) / spoken.length;
      return spoken.map((w, i) => ({
        w,
        s: round(offset + s + each * i),
        e: round(offset + s + each * (i + 1))
      }));
    }
  );
}

function withLayers({ beats, words, composition }) {
  if (!composition) return { beats, words };
  const spoken = words.length ? words : composition.words;
  const [first, ...rest] = beats.length ? beats : composition.beats;
  if (!first) return { beats, words: spoken };
  return { beats: [{ ...first, layers: composition.layers }, ...rest], words: spoken };
}

function renderName(file) {
  const m = file.match(/^(.+?)(?:_v(\d+))?\.mp4$/);
  if (!m || /^base(_v\d+)?\.mp4$/.test(file))
    throw new Error(`render files are named <slug>_vN.mp4 (got ${file})`);
  return { stem: m[1], version: Number(m[2] ?? 1) };
}

function storyboardOf(editAbs) {
  const sbPath = ["storyboard.json", "sully_storyboard.json"]
    .map((n) => join(editAbs, n))
    .find(existsSync);
  if (!sbPath) return { beats: [], words: [] };
  const sb = JSON.parse(readFileSync(sbPath, "utf8"));
  const beats = (sb.beats ?? [])
    .filter((b) => b.t0 != null)
    .map((b) => ({
      id: b.id,
      t0: b.t0,
      t1: b.t1,
      layout: b.layout,
      visual: b.visual ?? "",
      asset: b.asset ?? "",
      cues: (b.cues ?? []).map((c) =>
        [c.event, c.sfx && `sfx ${c.sfx}`].filter(Boolean).join(" · ")
      )
    }));
  let words = [];
  if (sb.transcript && existsSync(join(editAbs, sb.transcript))) {
    words = (JSON.parse(readFileSync(join(editAbs, sb.transcript), "utf8")).words ?? []).map(
      (w) => ({
        w: w.word,
        s: w.start,
        e: w.end
      })
    );
  }
  return { beats, words };
}

async function convex(kind, path, args) {
  const res = await fetch(`${CONVEX_URL}/api/${kind}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ path, args: { key: KEY, ...args }, format: "json" })
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok || body.status === "error") {
    if (typeof body.errorData === "string") throw new Error(body.errorData);
    throw new Error(`${path}: ${body.errorMessage ?? res.status}`);
  }
  return body.value;
}

function listFiles(dir) {
  if (!existsSync(dir)) throw new Error(`${dir} does not exist here`);
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const abs = join(dir, entry.name);
    if (SKIP.test(F.toCutroom(abs) ?? abs)) continue;
    if (entry.isDirectory()) out.push(...listFiles(abs));
    else if (entry.isFile()) out.push(abs);
  }
  return out;
}

/** Hashes a file once it has stopped changing, so a file that's still being written isn't pushed half done. */
async function settledHash(abs) {
  for (let tries = 0; ; tries++) {
    const before = statSync(abs);
    const sha256 = await hashFile(abs);
    const after = statSync(abs);
    if (before.size === after.size && before.mtimeMs === after.mtimeMs)
      return { size: after.size, sha256 };
    if (tries === 5)
      throw new Error(`${F.toCutroom(abs) ?? abs} keeps changing. Push again once it's written.`);
    await new Promise((r) => setTimeout(r, 2000));
  }
}

function hashFile(abs) {
  return new Promise((ok, fail) => {
    const h = createHash("sha256");
    createReadStream(abs)
      .on("data", (d) => h.update(d))
      .on("end", () => ok(h.digest("hex")))
      .on("error", fail);
  });
}

/** A Cutroom folder, given as a Cutroom path or as a folder on disk (relative to the current directory). */
function folder(arg) {
  if (!arg) throw new Error('which folder? e.g. "projects/shorts/videos/2026-10-11-gemini-argon"');
  const onDisk = resolve(process.cwd(), arg);
  const isCutroomPath =
    /^(account|projects)(\/|$)/.test(arg) && (F.exists(arg) || !existsSync(onDisk));
  const rel = (isCutroomPath ? arg : F.toCutroom(onDisk))?.replace(/\/$/, "");
  if (!rel || !/^(account|projects\/[^/]+)(\/|$)/.test(rel))
    throw new Error(`not in a Cutroom project: ${arg} (run cutroom link <project> in its folder)`);
  return rel;
}

/** A video folder: projects/<project>/videos/<name>. */
function videoDir(arg) {
  const rel = folder(arg);
  if (!/^projects\/[^/]+\/videos\/[^/]+$/.test(rel))
    throw new Error(`not a video folder: ${rel} (expected projects/<project>/videos/<name>)`);
  return rel;
}

function link(slug, dir, videos) {
  if (!slug) {
    const linked = Object.entries(F.linked());
    if (!linked.length) return console.log("no project has a folder on this Mac yet");
    for (const [slug, f] of linked) console.log(`${slug}: ${f.path} (videos: ${f.videos})`);
    return;
  }
  if (!/^[a-z0-9][a-z0-9-]*$/.test(slug)) throw new Error(`not a project slug: ${slug}`);
  const folder = dir ?? process.cwd();
  if (!existsSync(resolve(folder))) throw new Error(`${folder} does not exist`);
  F.link(slug, folder, videos);
  console.log(`${slug} lives in ${F.projectRoot(slug)}, videos in ${F.videosRoot(slug)}`);
}

function unlink(slug) {
  if (!slug) throw new Error("which project? cutroom unlink <project>");
  const was = F.unlink(slug);
  console.log(
    was ? `${slug} is no longer linked to ${was.path}` : `${slug} has no folder on this Mac`
  );
}

function readCredentials(file) {
  try {
    return JSON.parse(readFileSync(file, "utf8"));
  } catch {
    return {};
  }
}

function mb(bytes) {
  return `${(bytes / 1e6).toFixed(1)} MB`;
}
