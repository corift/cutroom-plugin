"""Autocut: the whole edit as one small JSON file, so any model (or no model) can drive it.

  python3 -m cutroom.autocut ingest VIDEO_DIR          listen, then prepare
  python3 -m cutroom.autocut listen VIDEO_DIR          clips/ -> edit/source.wav, transcript, sentences, first edit.json (seconds: no picture is decoded)
  python3 -m cutroom.autocut prepare VIDEO_DIR         clips/ -> edit/source.mp4, the picture under that sound (waits if one is already running)
  python3 -m cutroom.autocut show VIDEO_DIR            the sentences with what is kept and cut, and the settings
  python3 -m cutroom.autocut set VIDEO_DIR '{"cut": [3], "keep": [5], "captions": {"style": "pop"}}'
  python3 -m cutroom.autocut render VIDEO_DIR          edit.json -> edit/cut_vN.mp4 (+ cut.script.md, storyboard.json)
  python3 -m cutroom.autocut build VIDEO_DIR           edit.json -> edit/versions/vN, the composition only, staged as a live preview (no mp4)
  python3 -m cutroom.autocut export VIDEO_DIR N        edit/versions/vN -> edit/cut_vN.mp4
  python3 -m cutroom.autocut scene VIDEO_DIR           start edit/scene.html, the HTML drawn around the speaker, from the current creator look
  python3 -m cutroom.autocut frames VIDEO_DIR 1.2,4.5  stills of the edit as it stands -> edit/frames.jpg, no new version
  python3 -m cutroom.autocut check VIDEO_DIR           listen back to the cut: every join, clipped or stray words, what was heard
  python3 -m cutroom.autocut plan VIDEO_DIR            edit.json -> edit/plan_vN.json: the same cut as data, for a device to render
  python3 -m cutroom.autocut status VIDEO_DIR          one JSON line: clips, what is ingested, renders, settings
  python3 -m cutroom.autocut sheet VIDEO_DIR [FILE] [FPS]   a contact sheet of FILE (default: the latest render, else the source) -> edit/sheet_*.jpg
  python3 -m cutroom.autocut action VIDEO_DIR          the whole footage a picture a second with source times -> edit/action_N.jpg, for choosing moments
  python3 -m cutroom.autocut adopt VIDEO_DIR FILE      a video made outside render becomes the next edit/cut_vN.mp4
  python3 -m cutroom.autocut reference VIDEO_DIR NAME  clips/NAME is a video to imitate, not footage: left out of the edit, measured (shots, pace, shape) and laid out as edit/sheet_*.jpg

VIDEO_DIR holds clips/ (the uploads, joined in name order or clips/order.json) and edit/ (everything made here).
edit.json:
  cut        sentence ids left out          auto      ids the retake detector cut (a subset of cut)
  trims      [[s, e]] source seconds removed inside kept sentences (stumbles, restarts)
  nudges     [{"edge": start|end, "at": source seconds, "by": seconds}] one cut edge moved: positive keeps more sound
  moments    [[s, e]] source seconds kept whole for the picture, speech or not: no pause inside is closed up
  drops      [[s, e]] source seconds always left out, even inside a kept sentence or moment
  captions   {"style": plain|kallaway|pop|box|subtitle|rpn|spread|feature|masthead|none, "position": top|middle|bottom|null,
              "size": 0.6 to 1.6 (1 is the look's own), "emphasis": ["key phrase"], "fixes": {"heard": "meant"}}
  format     vertical | source              pace      tight | natural
  zoom       punch | none                   hook      text shown over the first seconds ("" for none)
  effects    [{"effect": title|flash|leak|circle|arrow, "on": "phrase as said", "text": "title words"}] library effects, each landing where its phrase is said
  hook_seconds  how long the hook shows (default 3.2)
  template   a named look from TEMPLATES; setting it replaces captions.style, pace, zoom and format
"""
import contextlib, difflib, fcntl, functools, hashlib, json, os, re, shutil, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageDraw

from . import captions as cap, cutplan as cp, effects as fx, parallel
from .core import FPS, Reader, cover, display, font, mezzanine, probe_duration, probe_size, stamp, text_img, wrap, HELV

VIDEO_EXT = (".mp4", ".mov", ".m4v", ".webm", ".mkv")
EDITORIAL = ("spread", "feature", "masthead")
STYLES = ("plain", "kallaway", "pop", "box", "subtitle", "rpn", "none", *EDITORIAL)
SIZES = (0.6, 1.6)
POSITIONS = {"top": 0.2, "middle": 0.5, "bottom": 0.74}
DEFAULTS = {"template": "clean", "cut": [], "auto": [], "trims": [], "nudges": [], "moments": [], "drops": [], "format": "vertical", "pace": "tight", "zoom": "none", "effects": [], "style": None, "hook": "",
            "captions": {"style": "plain", "position": None, "size": 1, "emphasis": [], "fixes": {}}}
TEMPLATES = {
    "clean": {"captions": "plain", "pace": "tight", "zoom": "none", "format": "vertical", "hook": False},
    "punchy": {"captions": "pop", "pace": "tight", "zoom": "punch", "format": "vertical", "hook": True},
    "bold": {"captions": "kallaway", "pace": "tight", "zoom": "punch", "format": "vertical", "hook": False},
    "calm": {"captions": "subtitle", "pace": "natural", "zoom": "none", "format": "vertical", "hook": False},
    "podcast": {"captions": "box", "pace": "natural", "zoom": "none", "format": "source", "hook": False},
    "raw": {"captions": "none", "pace": "tight", "zoom": "none", "format": "source", "hook": False},
    "spread": {"captions": "spread", "pace": "tight", "zoom": "none", "format": "vertical", "hook": False},
    "feature": {"captions": "feature", "pace": "tight", "zoom": "punch", "format": "vertical", "hook": False},
    "masthead": {"captions": "masthead", "pace": "tight", "zoom": "none", "format": "vertical", "hook": False},
}
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets", "styles.json")) as _f:
    STYLE_GUIDES = json.load(_f)

def style_named(name):
    """The style a user means by a name: its id, or a channel, creator or kind of video it is like."""
    want = re.sub(r"[^a-z0-9 ]", "", str(name or "").lower().replace(" style", "")).strip()
    for sid, g in STYLE_GUIDES.items():
        if want == sid or want in g["like"]: return sid
    phrase = " " + " ".join(re.findall(r"[a-z0-9]+", str(name).lower())) + " "
    for sid, g in STYLE_GUIDES.items():
        if g.get("recipe") and any(f" {k} " in phrase for k in [sid, *g["like"]]): return sid
    for sid, g in STYLE_GUIDES.items():
        if not g.get("recipe") and any(k in want for k in g["like"]): return sid
    return None

PACES = {"tight": dict(max_pause=0.25, handle=0.08), "natural": dict(max_pause=0.6, handle=0.16)}
ENGINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZOOM = 1.14
ZOOM_HOLD = 2.2
HOOK_SECONDS = 3.2
BEATS_A_MINUTE = (12, 15, 20)
QUICK_WORDS = 2.5
LONG_SENTENCE = 8.0
SWING = 1.75
OPENS_BY = 1.5
FOCUS = {"cx": 0.5, "cy": 0.38, "bottom": None}
FACE_SAMPLES = 9
WORDLESS = 2.5
BRIDGE = 0.12
CLOSING = 0.05
ACTION_PAGE = 32
ACTION_PAGES = 4
MOSTLY_TALK = 0.6

# ------------------------------------------------------------------ files
def edit_dir(video): return os.path.join(video, "edit")
def path(video, name): return os.path.join(edit_dir(video), name)

def read(video, name, default=None):
    try:
        with open(path(video, name)) as f: return json.load(f)
    except OSError:
        return default

def write(video, name, value):
    os.makedirs(edit_dir(video), exist_ok=True)
    with open(path(video, name), "w") as f: json.dump(value, f, indent=1)

def load_edit(video):
    saved = read(video, "edit.json", {})
    edit = {**DEFAULTS, **saved}
    edit["captions"] = {**DEFAULTS["captions"], **saved.get("captions", {})}
    return edit

def clips(video):
    folder = os.path.join(video, "clips")
    names = sorted(n for n in os.listdir(folder) if n.lower().endswith(VIDEO_EXT)) if os.path.isdir(folder) else []
    try:
        with open(os.path.join(folder, "order.json")) as f: order = json.load(f)
    except (OSError, ValueError):
        order = []
    held = references(video)
    ranked = [n for n in order if n in names] + [n for n in names if n not in order]
    return [os.path.join(folder, n) for n in ranked if n not in held]

def references(video):
    try:
        with open(os.path.join(video, "clips", "references.json")) as f: return json.load(f)
    except (OSError, ValueError):
        return []

# ------------------------------------------------------------------ ingest
def _has_audio(media):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                                   "-of", "csv=p=0", media]).decode().strip()
    return bool(out)

def _display_size(media):
    w, h = probe_size(media)
    rot = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                   "stream_side_data=rotation", "-of", "csv=p=0", media]).decode().strip().strip(",")
    return (h, w) if rot and abs(int(float(rot.split(",")[0]))) % 180 == 90 else (w, h)

def _original(media):
    probe = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                                "stream=width,height,codec_name,avg_frame_rate:stream_side_data=rotation",
                                                "-of", "json", media]))
    stream = (probe.get("streams") or [{}])[0]
    num, _, den = (stream.get("avg_frame_rate") or "0/1").partition("/")
    fps = round(float(num) / float(den), 2) if den and float(den) else 0
    rotation = next((int(float(d["rotation"])) for d in stream.get("side_data_list", []) if "rotation" in d), 0)
    return {"width": stream.get("width"), "height": stream.get("height"), "rotation": rotation,
            "codec": stream.get("codec_name"), "fps": fps,
            "bytes": os.path.getsize(media)}

def _frame(size):
    w, h = size
    if h > w * 1.2: return 1080, 1920
    if w > h * 1.2: return 1920, 1080
    return 1080, 1080

def _prepared(video, f, frame, seconds):
    w, h = frame
    st = os.stat(f)
    frames = round(seconds * FPS)
    key = hashlib.sha1(f"{os.path.basename(f)}:{st.st_size}:{st.st_mtime_ns}:{w}x{h}:{FPS}:{frames}".encode()).hexdigest()[:16]
    folder = path(video, "prepared")
    out = os.path.join(folder, f"{key}.mp4")
    if os.path.exists(out): return out
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, f"{key}.{os.getpid()}.part.mp4")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", f, "-map", "0:v:0", "-an",
                    "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={FPS},setsar=1,format=yuv420p,"
                           "tpad=stop_mode=clone:stop_duration=2",
                    "-frames:v", str(frames), *mezzanine((w, h)), "-video_track_timescale", str(FPS * 100), tmp], check=True)
    os.replace(tmp, out)
    return out

def sound(video):
    made = path(video, "source.wav")
    return made if os.path.exists(made) else path(video, "source.mp4")

def hear(video):
    """The sound of every clip joined into edit/source.wav, each clip a whole number of frames long so the picture
    prepared later lines up with it. Returns the clip table. No picture is decoded, so this takes seconds."""
    files = clips(video)
    if not files: raise SystemExit("no clips: add video files to clips/ first")
    table, inputs, parts, t = [], [], [], 0.0
    for i, f in enumerate(files):
        frames = max(1, round(probe_duration(f) * FPS))
        d = frames / FPS
        inputs += ["-i", f] if _has_audio(f) else ["-f", "lavfi", "-t", f"{d:.6f}", "-i", "anullsrc=r=48000:cl=stereo"]
        parts.append(f"[{i}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad,"
                     f"atrim=end_sample={frames * 48000 // FPS},asetpts=PTS-STARTPTS[a{i}]")
        table.append({"name": os.path.basename(f), "start": round(t, 3), "duration": round(d, 3), "original": _original(f)})
        t += d
    joined = "".join(f"[a{i}]" for i in range(len(files))) + f"concat=n={len(files)}:v=0:a=1[out]"
    os.makedirs(edit_dir(video), exist_ok=True)
    tmp = path(video, f"source.{os.getpid()}.part.wav")
    subprocess.run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", ";".join([*parts, joined]), "-map", "[out]",
                    "-c:a", "pcm_s16le", tmp], check=True)
    os.replace(tmp, path(video, "source.wav"))
    write(video, "clips.json", table)
    return table

def _joined(table): return [[c["name"], c["duration"]] for c in table]

def pictured(video):
    if not os.path.exists(path(video, "source.mp4")): return False
    if not os.path.exists(path(video, "source.wav")): return True
    return read(video, "joined.json") == _joined(read(video, "clips.json", []))

@contextlib.contextmanager
def _alone(video, job="prepare"):
    os.makedirs(edit_dir(video), exist_ok=True)
    with open(path(video, f".{job}.lock"), "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        yield

def joined_now(video):
    return [c["name"] for c in read(video, "clips.json", [])] == [os.path.basename(f) for f in clips(video)]

def heard(video):
    """The clip table, joining the sound first when the clips changed. Safe to call from two processes at once."""
    with _alone(video, "hear"):
        return read(video, "clips.json", []) if joined_now(video) and os.path.exists(sound(video)) else hear(video)

def prepare(video):
    """Every clip scaled to one frame size and frame rate and joined into edit/source.mp4 under the sound hear() made.
    Clips are prepared one per ffmpeg process, several at once, and kept in edit/prepared so a retry resumes.
    Only one runs per folder: a second call waits for the first and finds the work done."""
    with _alone(video):
        if joined_now(video) and pictured(video): return
        files = clips(video)
        table = heard(video)
        frame = _frame(_display_size(files[0]))
        workers = max(1, min(len(files), (os.cpu_count() or 4) // 2))
        os.makedirs(path(video, "prepared"), exist_ok=True)
        voice = os.path.join(path(video, "prepared"), f"sound.{os.getpid()}.m4a")
        with ThreadPoolExecutor(workers + 1) as pool:
            voiced = pool.submit(subprocess.run, ["ffmpeg", "-y", "-v", "error", "-i", path(video, "source.wav"),
                                                  "-c:a", "aac", "-b:a", "256k", voice], check=True)
            prepared = list(pool.map(lambda pair: _prepared(video, pair[0], frame, pair[1]["duration"]), zip(files, table)))
            voiced.result()
        listing = path(video, "prepared.txt")
        with open(listing, "w") as fh:
            fh.writelines(f"file '{os.path.abspath(p)}'\n" for p in prepared)
        tmp = path(video, f"source.{os.getpid()}.part.mp4")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", listing, "-i", voice,
                        "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-video_track_timescale", str(FPS * 100), tmp], check=True)
        os.replace(tmp, path(video, "source.mp4"))
        shutil.rmtree(path(video, "prepared"), ignore_errors=True)
        os.remove(listing)
        write(video, "joined.json", _joined(table))

def _norm(word): return re.sub(r"[^a-z0-9']", "", word.lower())

def sentences_of(words, table):
    """Words -> sentences: split on end punctuation and on long pauses, never longer than ~30 words."""
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        text = w["word"].strip()
        gap = nxt["start"] - w["end"] if nxt else 9
        ends = text[-1:] in ".?!" or gap > 0.9 or (len(cur) >= 30 and text[-1:] == ",") or len(cur) >= 42
        boundary = nxt and any(w["start"] < c["start"] - 0.1 and nxt["start"] > c["start"] - 0.4 for c in table[1:])
        if ends or boundary or not nxt:
            out.append(cur); cur = []
    sentences = []
    for n, group in enumerate(out, 1):
        s, e = group[0]["start"], group[-1]["end"]
        clip = max((k for k, c in enumerate(table) if c["start"] <= s + 0.2), default=0)
        sentences.append({"id": n, "s": round(s, 3), "e": round(e, 3), "clip": clip,
                          "text": " ".join(w["word"].strip() for w in group)})
    return sentences

def _shared(a, b):
    blocks = difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    return sum(m.size for m in blocks if m.size >= 2), max((m.size for m in blocks), default=0)

RESTART = {"wait", "hold", "sorry", "again", "redo", "restart", "scratch", "cut", "oops", "hang"}
ASIDE = RESTART | {"on", "let", "me", "start", "that", "try", "one", "more", "time", "okay", "ok", "um", "uh", "hmm",
                   "actually", "no", "from", "the", "top", "i", "i'm", "gonna", "going", "to", "do", "it", "just", "a", "sec", "second", "so"}
FILLER_LINES = {"yeah", "well", "right", "alright", "anyway", "like", "because", "then", "also", "basically"}
DANGLING = {"and", "but", "so", "or", "because", "the", "a", "an", "to", "of", "my", "your", "with", "for", "in", "on", "at",
            "is", "was", "that", "if", "when", "like", "then", "i", "we", "you", "it's", "i'm"}

def _whole(text, said):
    return bool(said) and text[-1:] in ".?!" and len(said[0]) >= 4 and said[0] not in ASIDE | DANGLING | FILLER_LINES

def retakes(sentences):
    """Sentence ids that look like an abandoned take of a later sentence: {id: reason}."""
    found = {}
    keyed = [[_norm(w) for w in s["text"].split() if _norm(w)] for s in sentences]
    for i, a in enumerate(keyed):
        if not a: continue
        for j in range(i + 1, min(i + 4, len(keyed))):
            b = keyed[j]
            if len(b) < 3: continue
            total, longest = _shared(a, b)
            same_start = len(a) >= 3 and a[:3] == b[:3]
            said_again = len(a) >= 4 and longest >= 3 and total / len(a) >= 0.6
            said_cleaner = len(b) >= 6 and longest >= 4 and total / len(b) >= 0.7
            if said_again or said_cleaner or (same_start and len(a) <= len(b)):
                found[sentences[i]["id"]] = f"retake of #{sentences[j]['id']}"
                break
    for n, (s, a) in enumerate(zip(sentences, keyed)):
        if s["id"] in found: continue
        text = s["text"].strip().rstrip('"”')
        last = n == len(sentences) - 1
        if a and len(a) <= 7 and all(w in ASIDE for w in a) and any(w in RESTART for w in a): found[s["id"]] = "restart aside"
        elif len(a) <= 1 and len(sentences) > 3 and not _whole(text, a): found[s["id"]] = "fragment"
        elif re.search(r"(\.\.\.|…|--|—|-)[?!.]*$", text): found[s["id"]] = "trails off"
        elif last and len(sentences) > 3 and text[-1:] not in ".?!" and a and a[-1] in DANGLING: found[s["id"]] = "trails off"
        elif len(a) <= 2 and text[-1:] not in ".?!": found[s["id"]] = "false start"
    return found

def restarts(words):
    """Stumbles inside a sentence ("so the first, so the first thing"): [[s, e]] covering the abandoned words."""
    keyed, trims, i = [_norm(w["word"]) for w in words], [], 0
    while i < len(words):
        hit = None
        for n in (5, 4, 3, 2):
            if i + n > len(words) or (n == 2 and len(keyed[i]) + len(keyed[i + 1]) < 6): continue
            for j in range(i + n, min(i + n + 4, len(words) - n + 1)):
                if keyed[i:i + n] == keyed[j:j + n] and all(keyed[i:i + n]):
                    hit = j; break
            if hit: break
        if hit:
            trims.append([round(words[i]["start"], 3), round(words[hit]["start"], 3)])
            i = hit
        else:
            i += 1
    return trims

def listen(video, first=None):
    """Join the sound of the clips and transcribe it. `first` is a patch applied only when this folder has no edit yet."""
    fresh = read(video, "edit.json") is None
    words = path(video, "transcript.json")
    table = heard(video)
    if os.path.exists(words) and os.path.getmtime(words) >= os.path.getmtime(sound(video)):
        res = read(video, "transcript.json")
    else:
        res = cp.transcribe(sound(video), words)
    sentences = sentences_of(res["words"], table)
    write(video, "sentences.json", sentences)
    auto = retakes(sentences)
    write(video, "hints.json", {str(k): v for k, v in auto.items()})
    previous = read(video, "edit.json", {})
    edit = {**load_edit(video), "cut": sorted(auto), "auto": sorted(auto), "trims": restarts(res["words"]), "nudges": [], "moments": [], "drops": []}
    for k in ("format", "pace", "zoom", "hook", "captions"):
        if k in previous: edit[k] = previous[k]
    write(video, "edit.json", edit)
    if fresh and first: apply(video, first)
    return show(video)

def listen_once(video, first=None):
    """listen(), one at a time per folder: a second call waits for the first and shows what it heard."""
    with _alone(video, "listen"):
        return listen(video, first) if status(video)["stale"] else show(video)

def ingest(video, first=None):
    shown = listen(video, first)
    prepare(video)
    return shown

# ------------------------------------------------------------------ show / set
def _clock(t): return f"{int(t // 60)}:{t % 60:04.1f}"

def united(ranges, bridge=0.0):
    out = []
    for a, b in sorted(tuple(r) for r in ranges):
        if out and a <= out[-1][1] + bridge: out[-1] = (out[-1][0], max(out[-1][1], b))
        else: out.append((a, b))
    return out

def without(ranges, holes):
    for x, y in united(holes):
        ranges = [part for a, b in ranges for part in ((a, min(b, x)), (max(a, y), b)) if part[1] > part[0]]
    return ranges

def kept_seconds(sentences, edit):
    cut = set(edit["cut"])
    spoken = without([(s["s"], s["e"]) for s in sentences if s["id"] not in cut], edit["trims"])
    return sum(b - a for a, b in without(united([*spoken, *edit["moments"]]), edit["drops"]))

def wordless(sentences, total):
    """Stretches of footage where nobody is heard: the action between the lines."""
    edges = [0.0, *(t for s in sentences for t in (s["s"], s["e"])), total]
    return [(a, b) for a, b in zip(edges[::2], edges[1::2]) if b - a >= WORDLESS]

def show(video):
    sentences, edit = read(video, "sentences.json"), load_edit(video)
    if sentences is None: raise SystemExit("nothing ingested yet: run ingest first")
    hints, table = read(video, "hints.json", {}), read(video, "clips.json", [])
    cut = set(edit["cut"])
    lines = [f"{len(table)} clip(s), {_clock(sum(c['duration'] for c in table))} of footage, "
             f"{len(sentences)} sentences, about {_clock(kept_seconds(sentences, edit))} kept.", ""]
    total = sum(c["duration"] for c in table)
    quiet = wordless(sentences, total)
    seen = united([*edit["moments"]])
    silent = [f"     {_clock(a)} to {_clock(b)}  no speech" + (", in a kept moment" if any(x < b and y > a for x, y in seen) else ", NOT in the cut")
              for a, b in quiet]
    clip, waiting = -1, list(zip(quiet, silent))
    for s in sentences:
        while waiting and waiting[0][0][0] < s["s"]: lines.append(waiting.pop(0)[1])
        if s["clip"] != clip and len(table) > 1:
            clip = s["clip"]; lines.append(f"-- clip {clip + 1}: {table[clip]['name']}")
        mark = "CUT " if s["id"] in cut else "keep"
        why = f"  [{hints[str(s['id'])]}]" if str(s["id"]) in hints else ""
        lines.append(f"#{s['id']} {mark} {_clock(s['s'])}  {s['text']}{why}")
    lines += [line for _, line in waiting]
    spoken = {s["clip"] for s in sentences}
    for n, c in enumerate(table):
        if n not in spoken and not any(a < c["start"] + c["duration"] and b > c["start"] for a, b in seen):
            lines.append(f"-- clip {n + 1}: {c['name']} ({_clock(c['start'])} to {_clock(c['start'] + c['duration'])}): nobody speaks in it, so it is NOT in the cut. "
                         "Keep its best part with moments, or tell the person in your reply.")
    talk = sum(s["e"] - s["s"] for s in sentences)
    if total and talk / total < MOSTLY_TALK:
        lines += ["", f"Only {talk / total:.0%} of this footage is speech, so the picture matters more than the words. Run the action command, open its pages and keep the best action with moments."]
    c = edit["captions"]
    lines += ["", f"settings: template={edit['template']}, captions={c['style']}" + (f" at {c['position']}" if c["position"] else "")
              + f", caption size={c['size']:g}"
              + f", format={edit['format']}, pace={edit['pace']}, zoom={edit['zoom']}, hook={json.dumps(edit['hook'])}",
              f"emphasis={json.dumps(c['emphasis'])} fixes={json.dumps(c['fixes'])}",
              f"effects={json.dumps(edit['effects'])}", f"effects library: {fx.library()}",
              "styles: " + "; ".join(f"{k} ({', '.join(g['like'][:3])})" for k, g in STYLE_GUIDES.items()),
              *style_lines(edit.get("style")),
              f"moments={json.dumps(edit['moments'])} drops={json.dumps(edit['drops'])} (source seconds)",
              f"{len(edit['trims'])} stumble(s) trimmed inside sentences.",
              f"Pauses are already out: at pace={edit['pace']} every silence over {PACES[edit['pace']]['max_pause']:g}s, "
              "inside a sentence or between two, is closed up when the video is made, except inside moments. There is nothing to measure or cut by hand."]
    if TEMPLATES.get(edit["template"], {}).get("hook") and not edit["hook"]:
        lines.append("This template opens with a hook title: write one (7 words or fewer).")
    return "\n".join(lines)

def style_lines(sid):
    guide = STYLE_GUIDES.get(sid)
    if not guide: return []
    direction = "built-in animation" if guide.get("recipe") else f"about {guide['effects_a_minute']} effects a minute from {', '.join(guide['effects'])}"
    return [f"style {sid}: {direction}. {guide['guide']}"]

def status(video):
    sentences, table = read(video, "sentences.json"), read(video, "clips.json", [])
    edit = load_edit(video)
    renders = versions(video)
    names = [os.path.basename(f) for f in clips(video)]
    latest = f"cut_v{renders[-1]}.mp4" if renders and os.path.exists(path(video, f"cut_v{renders[-1]}.mp4")) else None
    planned = (read(video, f"plan_v{renders[-1]}.json") or read(video, f"live_v{renders[-1]}.json")) if renders and not latest else None
    return {"clips": names, "ingested": [c["name"] for c in table], "pictured": pictured(video), "stale": names != [c["name"] for c in table] or (bool(names) and sentences is None),
            "sentences": len(sentences or []), "kept": round(kept_seconds(sentences, edit), 1) if sentences else 0,
            "footage": round(sum(c["duration"] for c in table), 1), "versions": renders, "latest": latest,
            "duration": round(probe_duration(path(video, latest)), 1) if latest else planned["duration"] if planned else 0,
            "settings": {"template": edit["template"], "captions": edit["captions"]["style"], "format": edit["format"],
                         "pace": edit["pace"], "zoom": edit["zoom"], "hook": edit["hook"]}}

def stretches(ranges, total, name):
    found = []
    for a, b in ranges:
        a, b = max(0.0, float(a)), min(total, float(b))
        if b - a < 0.2: raise SystemExit(f"{name} are source seconds, start before end, inside the {total:.1f}s of footage")
        found.append((round(a, 3), round(b, 3)))
    return [list(x) for x in united(found)]

def apply(video, patch):
    """Merge a patch into edit.json. `cut` and `keep` are lists of sentence ids; the rest replaces settings."""
    edit, sentences = load_edit(video), read(video, "sentences.json", [])
    ids = {s["id"] for s in sentences}
    cut = set(edit["cut"])
    before = (edit.get("style"), edit["template"])
    if "template" in patch:
        if STYLE_GUIDES.get(edit.get("style"), {}).get("recipe"): edit["style"] = None
        look = TEMPLATES.get(patch["template"])
        if not look: raise SystemExit(f"template is one of {', '.join(TEMPLATES)}")
        edit.update(template=patch["template"], pace=look["pace"], zoom=look["zoom"], format=look["format"])
        edit["captions"]["style"] = look["captions"]
        if not look["hook"]: edit["hook"] = ""
    if "style" in patch:
        sid = style_named(patch["style"]) if patch["style"] else None
        if patch["style"] and not sid:
            raise SystemExit("no style like that: styles are " + "; ".join(f"{k} ({', '.join(g['like'][:3])})" for k, g in STYLE_GUIDES.items())
                             + ". Pick the closest one, or set template, pace and zoom yourself")
        edit["style"] = sid
        if sid:
            g, look = STYLE_GUIDES[sid], TEMPLATES[STYLE_GUIDES[sid]["template"]]
            edit.update(template=g["template"], pace=g["pace"], zoom=g["zoom"], format=look["format"])
            if not g.get("recipe") or edit["captions"]["style"] != "none":
                edit["captions"]["style"] = look["captions"]
            if not look["hook"]: edit["hook"] = ""
    unknown = [i for i in [*patch.get("cut", []), *patch.get("keep", [])] if i not in ids]
    if unknown: raise SystemExit(f"no sentence {unknown}: ids run 1 to {len(sentences)}")
    cut |= set(patch.get("cut", [])); cut -= set(patch.get("keep", []))
    if patch.get("keep_only"): cut = ids - set(patch["keep_only"])
    edit["cut"] = sorted(cut)
    for k, allowed in (("format", ("vertical", "source")), ("pace", tuple(PACES)), ("zoom", ("punch", "none"))):
        if k in patch:
            if patch[k] not in allowed: raise SystemExit(f"{k} is one of {', '.join(allowed)}")
            edit[k] = patch[k]
    if "effects" in patch: edit["effects"] = fx.chosen(patch["effects"])
    if "hook" in patch: edit["hook"] = str(patch["hook"] or "").strip()
    if "hook_seconds" in patch: edit["hook_seconds"] = max(0.5, float(patch["hook_seconds"])) if patch["hook_seconds"] else None
    c = patch.get("captions") or {}
    if "style" in c:
        if c["style"] not in STYLES: raise SystemExit(f"captions.style is one of {', '.join(STYLES)}")
        edit["captions"]["style"] = c["style"]
    if "position" in c:
        if c["position"] not in (None, *POSITIONS): raise SystemExit("captions.position is top, middle, bottom or null")
        edit["captions"]["position"] = c["position"]
    if "size" in c: edit["captions"]["size"] = min(max(float(c["size"] or 1), SIZES[0]), SIZES[1])
    if edit["captions"]["size"] != 1 and "size" in c and edit["captions"]["style"] in EDITORIAL:
        raise SystemExit(f"the {edit['captions']['style']} captions have a fixed size: switch captions.style to resize them")
    if "emphasis" in c: edit["captions"]["emphasis"] = [str(p) for p in c["emphasis"]]
    if "fixes" in c: edit["captions"]["fixes"] = {**edit["captions"]["fixes"], **c["fixes"]}
    if "trims" in patch: edit["trims"] = [[float(a), float(b)] for a, b in patch["trims"]]
    for k in ("moments", "drops"):
        if k in patch: edit[k] = stretches(patch[k], sum(c["duration"] for c in read(video, "clips.json", [])), k)
    for n in patch.get("nudges", []):
        if n.get("edge") not in ("start", "end"): raise SystemExit("nudge edge is start or end")
        edit["nudges"].append({"edge": n["edge"], "at": round(float(n["at"]), 3), "by": round(max(-0.4, min(0.4, float(n["by"]))), 3)})
    if patch.get("clear_nudges"): edit["nudges"] = []
    write(video, "edit.json", edit)
    if (edit.get("style"), edit["template"]) != before: retire_scene(video)
    return edit

# ------------------------------------------------------------------ render
def keeps_of(sentences, words, edit):
    """Kept sentences as source ranges: neighbours merged, trims carved out, each range ending in the pause after it."""
    cut, runs = set(edit["cut"]), []
    for s in sentences:
        if s["id"] in cut: continue
        if runs and runs[-1]["last"] == s["id"] - 1 and s["s"] - runs[-1]["e"] < 1.5: runs[-1].update(e=s["e"], last=s["id"])
        else: runs.append({"s": s["s"], "e": s["e"], "last": s["id"]})
    starts = sorted(w["start"] for w in words)
    keeps = []
    for r in runs:
        after = next((t for t in starts if t > r["e"] + 0.01), r["e"] + 0.4)
        a, b = max(0.0, r["s"] - 0.06), min(r["e"] + 0.18, max(r["e"] + 0.02, after - 0.03))
        for ts, te in sorted(edit["trims"]):
            if a < ts and te < b:
                keeps.append((a, ts - 0.02, 0.03)); a = te - 0.02
        keeps.append((a, b))
    return [k for k in keeps if k[1] - k[0] > 0.15]

def out_words(words, meta, fixes):
    mapped = []
    for w in words:
        mid = (w["start"] + w["end"]) / 2
        t = cp.src_to_out(mid, meta)
        if t is None: continue
        half = (w["end"] - w["start"]) / 2
        text = w["word"].strip()
        core = re.sub(r"[,.?!]+$", "", text)
        if core in fixes: text = fixes[core] + text[len(core):]
        if text: mapped.append({"w": text, "s": max(0.0, t - half), "e": t + half})
    for i, w in enumerate(mapped):
        if i: w["s"] = max(w["s"], mapped[i - 1]["s"] + 0.04)
    for i, w in enumerate(mapped):
        nxt = mapped[i + 1]["s"] if i + 1 < len(mapped) else w["e"] + 0.5
        w["e"] = max(min(w["e"], nxt), w["s"] + 0.06)
    return mapped

def _sentence_starts(spoken):
    return [w["s"] for i, w in enumerate(spoken)
            if i == 0 or re.search(r"[.?!]$", spoken[i - 1]["w"]) or w["s"] - spoken[i - 1]["e"] >= 0.3]

def beat_rate(spoken, cuts, total):
    """Beats a minute: about fifteen, more for quick talk and a choppy cut, fewer over long sentences."""
    least, usual, most = BEATS_A_MINUTE
    if total <= 0: return usual
    quick = max(-1.0, min(1.0, (len(spoken) / total - QUICK_WORDS) / QUICK_WORDS))
    choppy = min(1.0, len(cuts) * 60 / total / 4)
    starts = _sentence_starts(spoken) + [total]
    long = sum(b - a for a, b in zip(starts, starts[1:]) if b - a > LONG_SENTENCE) / total
    return max(least, min(most, usual + SWING * quick + SWING * choppy - 2 * SWING * long))

def zoom_points(meta, total, spoken=(), keys=()):
    """Output times where the punch-in flips: about one beat every four seconds, the first by OPENS_BY,
    landing on a real cut or a key word first, else on the start of a sentence, never mid-word."""
    spoken = list(spoken)
    cuts = real_cuts(meta)
    weighted = {round(t, 3): 2 for t in cuts}
    for t in _sentence_starts(spoken): weighted.setdefault(round(t, 3), 1)
    for w in spoken:
        if _norm(w["w"]) in keys: weighted[round(w["s"], 3)] = 2
    usable = lambda t: 0.6 <= t and total - t > 1.0
    candidates = sorted((t, k) for t, k in weighted.items() if usable(t))
    starts = [w["s"] for w in spoken if usable(w["s"])] or [t for t, _ in candidates]
    every = 60 / beat_rate(spoken, cuts, total)

    def best(lo, hi, aim):
        inside = [(t, k) for t, k in candidates if lo <= t <= hi]
        if inside: return max(inside, key=lambda c: (c[1], -abs(c[0] - aim)))[0]
        near = [t for t in starts if lo <= t <= hi]
        return min(near, key=lambda t: abs(t - aim)) if near else None

    points, last = [], None
    while True:
        lo, hi, aim = (0.6, OPENS_BY + 1.0, OPENS_BY - 0.3) if last is None else (last + ZOOM_HOLD, last + every * 1.5, last + every)
        t = best(lo, hi, aim)
        if t is None:
            t = next((c for c, _ in candidates if c > hi), None)
            if t is None: break
        points.append(round(t, 3)); last = t
    return points

def real_cuts(meta):
    return [m["out_start"] for prev, m in zip(meta, meta[1:]) if m["src_start"] - prev["src_end"] > 0.3]

def effects_of(edit, spoken, total):
    hook_end = min(edit.get("hook_seconds") or HOOK_SECONDS, total) if edit["hook"] else 0.0
    return fx.place(fx.chosen(edit["effects"]), spoken, total, hook_end, _norm)

def keys_of(edit):
    return {_norm(k) for phrase in edit["captions"]["emphasis"] for k in phrase.split()} - {""}

def _facer():
    if sys.platform != "darwin" or not shutil.which("swiftc"): return None
    swift = os.path.join(ENGINE, "facebox.swift")
    tool = os.path.join(os.path.expanduser("~/Library/Caches/cutroom"), "facebox")
    if not os.path.exists(tool) or os.path.getmtime(tool) < os.path.getmtime(swift):
        os.makedirs(os.path.dirname(tool), exist_ok=True)
        subprocess.run(["swiftc", "-O", swift, "-o", tool], check=True, capture_output=True)
    return tool

def focus_of(video, size):
    """Where the face sits in the output frame, as shares of it, so punch-ins zoom on the face and captions stay off it."""
    media = path(video, "source.mp4")
    try: stamp_ = f"{os.path.getsize(media)}-{int(os.path.getmtime(media))}-{size[0]}x{size[1]}"
    except OSError: return dict(FOCUS)
    known = read(video, "face.json")
    if known and known.get("stamp") == stamp_: return known["focus"]
    focus = dict(FOCUS)
    try:
        tool = _facer()
        if tool:
            seconds = probe_duration(media)
            folder = path(video, "faces")
            os.makedirs(folder, exist_ok=True)
            frames = []
            for k in range(FACE_SAMPLES):
                out = os.path.join(folder, f"{k}.png")
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{(k + 0.5) / FACE_SAMPLES * seconds:.2f}", "-i", media,
                                "-frames:v", "1", "-vf", "scale=480:-2", out], check=True)
                frames.append(out)
            boxes = [b for b in json.loads(subprocess.run([tool, *frames], capture_output=True, text=True, check=True).stdout) if b]
            shutil.rmtree(folder, ignore_errors=True)
            if len(boxes) * 2 >= FACE_SAMPLES:
                mid = lambda i: sorted(b[i] for b in boxes)[len(boxes) // 2]
                sw, sh = probe_size(media)
                w, h = size
                s = max(w / sw, h / sh)
                x = (mid(0) * sw * s - (sw * s - w) / 2) / w
                y = (mid(1) * sh * s - (sh * s - h) / 2) / h
                half = mid(3) * sh * s / h / 2
                focus = {"cx": round(min(max(x, 0.2), 0.8), 3), "cy": round(min(max(y, 0.15), 0.6), 3), "bottom": round(y + half, 3)}
    except (subprocess.CalledProcessError, OSError, ValueError) as error:
        print(f"no face found, punch-ins zoom on the upper middle: {error}", file=sys.stderr)
    write(video, "face.json", {"stamp": stamp_, "focus": focus})
    return focus

def caption_y(default, focus, zoomed):
    """The caption line kept under the chin, at the face's punched-in size too."""
    if focus.get("bottom") is None: return default
    bottom = focus["cy"] + (focus["bottom"] - focus["cy"]) * (ZOOM if zoomed else 1)
    return min(max(default, bottom + 0.08), 0.8)

def caption_art(span, t, style):
    if style in EDITORIAL: style = "plain"
    if style in cap.WORD_STYLES:
        active = max((i for i, w in enumerate(span["words"]) if w["s"] <= t), default=0)
        return cap.words_img(span["words"], active, style)
    if style == "subtitle": return cap.subtitle_img(span["text"])
    if style == "plain": return cap.caption_img(span["text"], "kallaway")
    return cap.caption_img(span["text"], style, pill=style == "rpn", em=span["em"])

def hook_lines(text, f, width=1080):
    limit = width - 150
    lines = wrap(text, f, limit)
    for _ in range(8):
        if len(lines) < 2 or f.getlength(lines[-1]) >= 0.5 * max(f.getlength(l) for l in lines): break
        limit -= 40
        tighter = wrap(text, f, limit)
        if len(tighter) > len(lines): break
        lines = tighter
    return lines[:3]

def hook_art(text, width):
    f = display(64, 800)
    lines = hook_lines(text, f, width)
    asc, desc = f.getmetrics()
    lh, px, py = asc + desc + 6, 34, 22
    w = int(max(f.getlength(l) for l in lines)) + 2 * px
    im = Image.new("RGBA", (w, lh * len(lines) + 2 * py), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, im.width - 1, im.height - 1), 28, fill=(255, 255, 255, 255))
    for i, line in enumerate(lines):
        d.text(((im.width - f.getlength(line)) / 2, py + i * lh), line, font=f, fill=(12, 12, 14))
    return im

def versions(video):
    names = os.listdir(edit_dir(video)) if os.path.isdir(edit_dir(video)) else []
    return sorted({int(m.group(1) or m.group(2)) for n in names if (m := re.match(r"(?:cut_v(\d+)\.mp4|(?:plan|live)_v(\d+)\.json)$", n))})

def next_version(video):
    return max(versions(video), default=0) + 1

def segments_of(video, edit):
    sentences = read(video, "sentences.json")
    if sentences is None: raise SystemExit("nothing ingested yet: run ingest first")
    words = read(video, "transcript.json")["words"]
    keeps = keeps_of(sentences, words, edit)
    if not keeps and not edit["moments"]: raise SystemExit("nothing is kept: keep a sentence or a moment")
    env, thresh = cp.speech_env(sound(video))
    spoken = [(w["start"], w["end"]) for w in words]
    segs = cp.trim_edges(cp.plan(keeps, env, thresh=thresh, words=spoken, **PACES[edit["pace"]]), env, thresh=thresh, words=spoken)
    segs = pictured_cut(nudged(segs, edit["nudges"]), edit, spoken)
    if not segs: raise SystemExit("the drops remove everything that was kept")
    return segs, words, sentences

def pictured_cut(segs, edit, spoken):
    """The spoken cut with the moments added whole and the drops taken out. A moment never starts or ends mid-word."""
    if not edit["moments"] and not edit["drops"]: return segs
    whole = []
    for a, b in edit["moments"]:
        a = min([a, *(s for s, e in spoken if s < a < e)])
        b = max([b, *(e for s, e in spoken if s < b < e)])
        whole.append((a, b))
    joined = united([*segs, *whole], BRIDGE) if whole else segs
    return [(round(a, 3), round(b, 3)) for a, b in without(joined, edit["drops"]) if b - a > 0.15]

def nudged(segs, nudges):
    """Move single cut edges: each nudge finds the edge within 0.3 s of `at` and keeps `by` more seconds of sound there."""
    segs = [list(s) for s in segs]
    for n in nudges:
        col = 1 if n["edge"] == "end" else 0
        if not segs: break
        i = min(range(len(segs)), key=lambda k: abs(segs[k][col] - n["at"]))
        if abs(segs[i][col] - n["at"]) > 0.3: continue
        if col:
            limit = segs[i + 1][0] if i + 1 < len(segs) else float("inf")
            segs[i][1] = round(max(segs[i][0] + 0.1, min(segs[i][1] + n["by"], limit)), 3)
        else:
            limit = segs[i - 1][1] if i else 0.0
            segs[i][0] = round(min(segs[i][1] - 0.1, max(segs[i][0] - n["by"], limit)), 3)
    return [tuple(s) for s in segs]

def _edge(word, at, edge, env, thresh):
    """What a cut edge does to the word it touches: None, or (problem, nudge that fixes it)."""
    mid = (word["start"] + word["end"]) / 2
    said = word["word"].strip()
    if edge == "end":
        over = word["end"] - at
        if over <= 0.03: return None
        if mid < at: return f'"{said}" loses its last {over:.2f}s', round(over + 0.05, 2)
        return f'{at - word["start"]:.2f}s of the cut word "{said}" is left in', round(-(at - word["start"]) - 0.03, 2)
    over = at - word["start"]
    if over <= 0.03: return None
    if mid > at: return f'"{said}" loses its first {over:.2f}s', round(over + 0.04, 2)
    return f'{word["end"] - at:.2f}s of the cut word "{said}" is left in', round(-(word["end"] - at) - 0.03, 2)

def check(video):
    """Listen back to the cut before rendering: each join with the words either side, edges that clip a kept word or
    leave part of a cut one (from the word timings), and what a fresh transcript of the cut audio hears."""
    edit = load_edit(video)
    segs, words, _ = segments_of(video, edit)
    src = sound(video)
    env, thresh = cp.speech_env(src)
    spoken = lambda ws: " ".join(w["word"].strip() for w in ws)
    lines, flags, kept, t = [], 0, [], 0.0
    for i, (a, b) in enumerate(segs):
        touching = [w for w in words if w["end"] > a and w["start"] < b]
        inside = [w for w in touching if a <= (w["start"] + w["end"]) / 2 <= b]
        kept += inside
        notes = []
        for edge, at, word in (("start", a, touching[:1]), ("end", b, touching[-1:])):
            found = word and _edge(word[0], at, edge, env, thresh)
            if found:
                flags += 1
                notes.append(f'    ! {found[0]}. Fix: {{"edge": "{edge}", "at": {at}, "by": {found[1]}}}')
        lines.append(f'{i + 1:2d}. {_clock(t)}  src {a:.2f}-{b:.2f}  "{spoken(inside[:4])} ... {spoken(inside[-4:])}"')
        lines += notes
        t += b - a
    heard = path(video, "check.m4a")
    pieces = ";".join(f"[0:a]atrim={a}:{b},asetpts=PTS-STARTPTS[a{i}]" for i, (a, b) in enumerate(segs))
    joined = "".join(f"[a{i}]" for i in range(len(segs))) + f"concat=n={len(segs)}:v=0:a=1[out]"
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-filter_complex", f"{pieces};{joined}", "-map", "[out]",
                        "-ac", "1", "-ar", "16000", heard], check=True)
        got = cp.transcribe(heard, path(video, "check.json"))["words"]
        want, have = [_norm(w["word"]) for w in kept], [_norm(w["word"]) for w in got]
        diffs = []
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, want, have, autojunk=False).get_opcodes():
            if op == "equal": continue
            near = spoken(kept[max(0, i1 - 2):i1])
            diffs.append(f'    after "{near}": meant "{spoken(kept[i1:i2])}", heard "{spoken(got[j1:j2])}"')
        listened = ["Heard back the same words as the plan."] if not diffs else [
            "Listening back heard these differently (a missing or half word next to a join is a clipped cut; a spelling change is not):", *diffs[:20]]
    except Exception as error:
        listened = [f"Could not listen back: {error}"]
    head = f"{len(segs)} pieces, {flags} edge(s) flagged." + (" Send each Fix in change_edit nudges, then check again." if flags else "")
    return "\n".join([head, *lines, *listened])


def plan(video):
    """The cut render() would make, as data: edit/plan_vN.json for a device that renders from its own copy of the clips."""
    edit = load_edit(video)
    prepare(video)
    segs, words, sentences = segments_of(video, edit)
    meta, total = [], 0.0
    for s, e in segs:
        meta.append({"src_start": s, "src_end": e, "out_start": round(total, 4)}); total += e - s
    sw, sh = probe_size(path(video, "source.mp4"))
    w, h = (1080, 1920) if edit["format"] == "vertical" else (sw - sw % 2, sh - sh % 2)
    c = edit["captions"]
    style = c["style"]
    spoken = out_words(words, meta, c["fixes"])
    spans = [] if style == "none" else cap.chunk(cap.join_phrases(spoken, c["emphasis"]), chunks_of(edit), c["size"])
    default_y = (0.78 if style == "subtitle" else 0.6) if h > w else 0.86
    focus = focus_of(video, (w, h)) if edit["zoom"] == "punch" or h > w else dict(FOCUS)
    if h > w: default_y = caption_y(default_y, focus, edit["zoom"] == "punch")
    n = next_version(video)
    made = {"version": n, "size": [w, h], "frame": [sw, sh], "fps": FPS, "duration": round(total, 3),
            "footage": round(probe_duration(path(video, "source.mp4")), 1), "cuts": len(segs) - 1,
            "clips": read(video, "clips.json", []), "segments": meta,
            "captions": {"style": "plain" if style in EDITORIAL else style, "y": POSITIONS[c["position"]] if c["position"] else default_y, "scale": min(w, h) / 1080 * c["size"],
                         "marker": list(cap.MARKER), "accent": list(cap.ACCENT),
                         "spans": [{"s": round(x["s"], 3), "e": round(x["e"], 3), "text": x["text"], "em": x["em"],
                                    "words": [{"w": k["w"], "s": round(k["s"], 3), "e": round(k["e"], 3)} for k in x["words"]]} for x in spans]},
            "hook": {"text": edit["hook"], "end": round(min(edit.get("hook_seconds") or HOOK_SECONDS, total), 3), "y": 0.13},
            "zoom": {"scale": ZOOM, "cx": focus["cx"], "cy": focus["cy"],
                     "flips": [round(t, 3) for t in zoom_points(meta, total, spoken, keys_of(edit))] if edit["zoom"] == "punch" else []}}
    write(video, f"plan_v{n}.json", made)
    write(video, "cut_transcript.json", {"words": [{"word": x["w"], "start": round(x["s"], 3), "end": round(x["e"], 3)} for x in spoken]})
    with open(path(video, "cut.script.md"), "w") as f:
        cut = set(edit["cut"])
        f.write("\n".join(s["text"] for s in sentences if s["id"] not in cut) + "\n")
    return {"file": f"edit/plan_v{n}.json", "version": n, "duration": round(total, 1), "footage": made["footage"],
            "cuts": len(segs) - 1, "size": [w, h], "device": True,
            **({"fallback": "Device plans include the cut and captions only. Creator graphics require HTML rendering."}
               if STYLE_GUIDES.get(edit.get("style"), {}).get("recipe") else {})}

def graphics_of(video, effects=(), size=(1080, 1920), focus=None):
    listed = read(video, "graphics.json", [])
    folder = path(video, "graphics")
    for g in listed:
        if not os.path.exists(os.path.join(folder, f"{g['id']}.html")):
            raise RuntimeError(f"graphics.json lists {g['id']} but edit/graphics/{g['id']}.html is missing")
    listed = [*fx.write(path(video, "effects"), effects, size, focus), *listed]
    pictures = scene_of(video) and os.path.isdir(os.path.join(folder, "assets"))
    return {"dir": folder, "list": listed} if listed or pictures else None

def renderer():
    from . import htmlcut
    chosen = os.environ.get("CUTROOM_RENDERER", "").lower()
    if chosen == "pillow": return "pillow"
    if not htmlcut.available(): return "pillow"
    return "html" if chosen == "html" or sys.platform == "darwin" else "pillow"

def chunks_of(edit):
    style = edit["captions"]["style"]
    if style in ("plain", "kallaway") and STYLE_GUIDES.get(edit.get("style"), {}).get("recipe"): return "phrase"
    return "plain" if style in EDITORIAL else style

def look_of(video, edit, words, meta, total, size):
    w, h = size
    c = edit["captions"]
    style = c["style"]
    spoken = out_words(words, meta, c["fixes"])
    spans = [] if style == "none" else cap.chunk(cap.join_phrases(spoken, c["emphasis"]), chunks_of(edit), c["size"])
    scale = min(w, h) / 1080
    default_y = (0.78 if style == "subtitle" else 0.6) if h > w else 0.86
    focus = focus_of(video, size) if edit["zoom"] == "punch" or h > w else dict(FOCUS)
    if h > w: default_y = caption_y(default_y, focus, edit["zoom"] == "punch")
    y = (POSITIONS[c["position"]] if c["position"] else default_y) * h
    magazine = style in EDITORIAL and (w, h) == (1080, 1920)
    keys = set()
    if magazine:
        from . import viral as V
        keys = {V.key_of(V.clean(k)) for p in c["emphasis"] for k in p.split()}
    return {"size": (w, h), "total": total, "style": style, "spoken": spoken, "words": spoken, "spans": spans, "scale": scale,
            "y": y / scale, "stage": (w / scale, h / scale), "text": c["size"], "cy": y if c["position"] else None, "magazine": magazine, "keys": keys,
            "flips": zoom_points(meta, total, spoken, keys_of(edit)) if edit["zoom"] == "punch" else [], "zoom": ZOOM, "focus": focus,
            "hook": edit["hook"], "hook_end": min(edit.get("hook_seconds") or HOOK_SECONDS, total),
            "effects": effects_of(edit, spoken, total)}

def cut_key(video, segs):
    return hashlib.sha1(json.dumps([segs, os.path.getmtime(sound(video))]).encode()).hexdigest()

def ahead(video):
    """Make the first cut while nobody is waiting for it: render() takes it when the edit still cuts the same way."""
    with _alone(video, "ahead"):
        if versions(video): return
        segs, _, _ = segments_of(video, load_edit(video))
        key = cut_key(video, segs)
        if "meta" in read(video, "ahead.json", {}) and read(video, "ahead.json")["key"] == key: return
        write(video, "ahead.json", {"key": key})
        prepare(video)
        from . import htmlcut
        os.makedirs(path(video, "ahead"), exist_ok=True)
        base = path(video, "ahead/base.mp4")
        meta = cp.build(path(video, "source.mp4"), segs, base)
        htmlcut.shrink(base, path(video, "ahead/live.mp4"))
        write(video, "ahead.json", {"key": key, "meta": meta})

def taken_ahead(video, key, base):
    if read(video, "ahead.json", {}).get("key") != key: return None
    with _alone(video, "ahead"):
        meta = read(video, "ahead.json", {}).get("meta")
        if not meta or not os.path.exists(path(video, "ahead/base.mp4")): return None
        os.replace(path(video, "ahead/base.mp4"), base)
        shutil.copyfile(path(video, "ahead/segments.json"), path(video, "segments.json"))
        return meta

def cut_picture(video, src, segs, base):
    key = cut_key(video, segs)
    made, kept = path(video, "cut/assets/base.mp4"), read(video, "cut_key.json", {})
    if kept.get("key") == key and os.path.exists(made):
        os.replace(made, base)
        return kept["meta"]
    meta = taken_ahead(video, key, base) or cp.build(src, segs, base)
    write(video, "cut_key.json", {"key": key, "meta": meta})
    return meta

def scene_of(video):
    file = path(video, "scene.html")
    if not os.path.exists(file): return None
    with open(file) as f: return f.read()

def retire_scene(video):
    if os.path.exists(path(video, "scene.html")): os.replace(path(video, "scene.html"), path(video, "scene_before.html"))

def scene(video):
    """Start edit/scene.html from the current creator look, or from an empty scene."""
    if scene_of(video): return {"file": "edit/scene.html", "kept": True}
    return render(video, start=True)

def frames(video, times):
    """Stills of the edit as it stands, laid out with their times. Makes no version."""
    return render(video, stills=times)

def laid(segs):
    """Where each kept stretch lands in the cut, before the cut is made."""
    out, meta = 0.0, []
    for s, e in segs:
        meta.append({"src_start": s, "src_end": e, "out_start": round(out, 4)})
        out += e - s
    return meta, out

def pieces(meta):
    return [[round(m["out_start"], 2), m["src_start"], m["src_end"]] for m in meta]

def source_time(t, meta):
    m = [m for m in meta if m["out_start"] <= t][-1]
    return min(m["src_start"] + t - m["out_start"], m["src_end"] - 1 / FPS)

def undrawn(video, edit, look):
    """True when the video is only the footage cut together, so its stills are the footage's own frames."""
    recipe = STYLE_GUIDES.get(edit.get("style"), {}).get("recipe")
    return not (recipe or look["spans"] or look["hook"] or look["flips"] or look["magazine"] or look["effects"][0]
                or read(video, "graphics.json", []) or scene_of(video))

def footage_stills(video, segs, edit, words, times):
    """Stills straight from the footage in under a second, or None when the edit draws anything over it."""
    src = path(video, "source.mp4")
    sw, sh = probe_size(src)
    size = (1080, 1920) if edit["format"] == "vertical" else (sw - sw % 2, sh - sh % 2)
    if size != (sw, sh): return None
    meta, total = laid(segs)
    look = look_of(video, edit, words, meta, total, size)
    if not undrawn(video, edit, look): return None
    out = path(video, "frames")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    def still(t):
        file = os.path.join(out, f"at-{t:g}s.png")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{source_time(t, meta):.3f}", "-i", src, "-frames:v", "1", file], check=True)
        return t, file
    with ThreadPoolExecutor(4) as pool: shots = list(pool.map(still, with_closing(times, total)))
    return sheet_of(video, shots, look, meta, total)

def sheet_of(video, shots, look, meta, total, fallback=None):
    contact(shots, path(video, "frames.jpg"))
    return {"sheet": "edit/frames.jpg", "stills": [os.path.relpath(f, video) for _, f in shots],
            "pieces": pieces(meta), **told_of(look, total, fallback)}

def told_of(look, total, fallback=None):
    return {"duration": round(total, 1), "words": [[w["w"], round(w["s"], 2)] for w in look["spoken"]], **({"fallback": fallback} if fallback else {})}

def with_closing(times, total):
    """The times asked for plus the last thing people see, which is where a cut most often goes wrong."""
    closing = round(max(0.0, total - CLOSING), 2)
    return sorted({t for t in times if 0 <= t < total and abs(t - closing) > 0.1} | {closing})

def contact(shots, out, cols=4):
    wide, gap, ims = 360, 8, []
    for t, file in shots:
        im = Image.open(file).convert("RGB")
        ims.append((t, im.resize((wide, round(im.height * wide / im.width)), Image.LANCZOS)))
    tall, cols = max(im.height for _, im in ims), min(cols, len(ims))
    sheet = Image.new("RGB", (cols * (wide + gap) - gap, -(-len(ims) // cols) * (tall + 40)), (18, 18, 18))
    d = ImageDraw.Draw(sheet)
    for i, (t, im) in enumerate(ims):
        x, y = i % cols * (wide + gap), i // cols * (tall + 40)
        d.text((x + 6, y + 6), f"{t:.2f}s", font=font(HELV, 24), fill=(255, 255, 255))
        sheet.paste(im, (x, y + 40))
    sheet.save(out, quality=88)

def render(video, export=True, stills=None, start=False):
    edit = load_edit(video)
    clock = [time.time()]
    segs, words, sentences = segments_of(video, edit)
    prepare(video)
    clock.append(time.time())
    direct = footage_stills(video, segs, edit, words, stills) if stills else None
    if direct: return direct
    src = path(video, "source.mp4")
    base = path(video, "base.mp4")
    meta = cut_picture(video, src, segs, base)
    clock.append(time.time())
    total = probe_duration(base)
    sw, sh = probe_size(base)
    size = (1080, 1920) if edit["format"] == "vertical" else (sw - sw % 2, sh - sh % 2)
    look = look_of(video, edit, words, meta, total, size)
    look["scene"] = None if start else scene_of(video)
    recipe = edit.get("style") if STYLE_GUIDES.get(edit.get("style"), {}).get("recipe") else None
    mask = person_mask(video, base, segs) if look["magazine"] and look["style"] == "masthead" else None
    n = next_version(video)
    out = path(video, f"cut_v{n}.mp4")
    drawn = renderer()
    fallback = None
    if recipe:
        from . import htmlcut, reels
        if size != (1080, 1920) or not look["spoken"]:
            fallback = "Creator graphics need a vertical edit with timed speech."
        elif not htmlcut.available() or os.environ.get("CUTROOM_RENDERER", "").lower() == "pillow":
            fallback = "Creator graphics need the HTML renderer."
        else:
            drawn = "html"
            look["reel"] = reels.plan(dict(style=recipe, look=look, emphasis=edit["captions"]["emphasis"], meta=meta, source=src, words=words))
            if recipe == "splitreveal" and not edit["captions"]["position"]: look["y"] = 930
            if look["reel"]: reels.captions(look)
            if not look["reel"]:
                fallback = "No words found for creator graphics."
            elif recipe == "wavecut":
                wave = look["reel"]["wave"]
                if not wave: fallback = "No measurable source audio for the waveform."
                elif not wave["gap"]: fallback = "Showing the source waveform only. No suitable quiet cut was found."
            if recipe in ("wordclones", "coverswitch") and not mask:
                try:
                    mask = person_mask(video, base, segs)
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    fallback = "No subject mask. Using foreground type without cutouts."
    if look["scene"] or start or stills:
        from . import htmlcut
        if not htmlcut.available(): raise SystemExit("the scene needs the HTML renderer")
        drawn = "html"
        if not mask and (start or 'of="person"' in (look["scene"] or "") or "#person" in (look["scene"] or "")):
            try: mask = person_mask(video, base, segs)
            except (OSError, RuntimeError, subprocess.SubprocessError): fallback = "No person cutout could be made for this video."
    home = path(video, "cut")
    if start:
        from . import scenes
        spare = path(video, "scene_fonts")
        look["scene"] = scenes.starter(look=look, fonts=htmlcut.Fonts(spare), matte=bool(mask))
        shutil.rmtree(spare, ignore_errors=True)
        with open(path(video, "scene.html"), "w") as f: f.write(look["scene"])
    if start or stills:
        htmlcut.write(home, look, base, mask, graphics_of(video, look["effects"][0], size, look["focus"]))
        if start: return {"file": "edit/scene.html", **told_of(look, total, fallback)}
        shots = htmlcut.stills(home, with_closing(stills, total), path(video, "frames"))
        return sheet_of(video, shots, look, meta, total, fallback)
    if drawn == "html":
        from . import htmlcut
        try:
            htmlcut.write(home, look, base, mask, graphics_of(video, look["effects"][0], size, look["focus"]))
            made = {"version": n, "duration": round(total, 1), "footage": round(probe_duration(src), 1)}
            key = cut_key(video, segs)
            small = path(video, "ahead/live.mp4") if read(video, "ahead.json", {}).get("key") == key else None
            staged = htmlcut.stage(home, made, key, small, 2 if export else 0) if os.environ.get("CUTROOM_STAGE") or not export else None
            if export: htmlcut.render(home, out)
            else:
                shutil.copytree(home, path(video, f"versions/v{n}"), dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns("render.mp4", "node_modules"))
                if staged: staged.join()
                write(video, f"live_v{n}.json", made)
        except Exception as error:
            print(f"the html render failed, drawing with pillow instead: {error}", file=sys.stderr)
            drawn = "pillow"
            fallback = str(error)[:300]
            if not os.path.exists(base): os.replace(os.path.join(home, "assets", "base.mp4"), base)
    if drawn == "pillow":
        if read(video, "graphics.json", []): print("the graphics in edit/graphics.json only draw with the html renderer", file=sys.stderr)
        draw(look, base, mask, out)
    if os.path.exists(base): os.remove(base)
    clock.append(time.time())
    print("waited for the picture {:.0f}s, cut {:.0f}s, drew {:.0f}s".format(*(b - a for a, b in zip(clock, clock[1:]))), file=sys.stderr)
    spoken = look["spoken"]
    write(video, "cut_transcript.json", {"words": [{"word": x["w"], "start": round(x["s"], 3), "end": round(x["e"], 3)} for x in spoken]})
    write(video, "storyboard.json", {"beats": [], "transcript": "cut_transcript.json"})
    with open(path(video, "cut.script.md"), "w") as f:
        cut = set(edit["cut"])
        f.write("\n".join(s["text"] for s in sentences if s["id"] not in cut) + "\n")
    live = drawn == "html" and not export
    return {"file": f"edit/versions/v{n}" if live else f"edit/cut_v{n}.mp4", "version": n, "duration": round(total, 1),
            "footage": round(probe_duration(src), 1), "cuts": len(segs) - 1, "size": list(size), "renderer": drawn,
            **({"live": True} if live else {}), **({"fallback": fallback} if fallback else {}),
            **({"effects_skipped": look["effects"][1]} if look["effects"][1] else {})}

def export(video, n):
    """A version built as a live preview, rendered to edit/cut_vN.mp4."""
    from . import htmlcut
    made = read(video, f"live_v{n}.json")
    if not made: raise SystemExit(f"version {n} was not built as a live preview")
    out = path(video, f"cut_v{n}.mp4")
    if not os.path.exists(out): htmlcut.render(path(video, f"versions/v{n}"), out)
    return {"file": f"edit/cut_v{n}.mp4", "version": n, "duration": made["duration"], "footage": made["footage"]}

def draw(look, base, mask, out):
    w, h = look["size"]
    total, style, spans, scale, spoken = look["total"], look["style"], look["spans"], look["scale"], look["spoken"]
    y, flips, hook_end, magazine, keys = look["y"] * scale, look["flips"], look["hook_end"], look["magazine"], look["keys"]
    hook = hook_art(look["hook"], 1080) if look["hook"] else None
    lines = {"cy": look["cy"]} if look["cy"] is not None else {}
    if magazine:
        from . import viral as V

    def sized(im, text=1):
        k = min(scale * text, w * cap.FIT / im.width)
        if abs(k - 1) < 0.02: return im
        return im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.LANCZOS)

    @functools.lru_cache(maxsize=None)
    def hook_sized(): return sized(hook)

    def frame(i, srcs):
        t = i / FPS
        img = srcs[0].next()
        zoomed = sum(1 for p in flips if p <= t) % 2
        if zoomed: img = cover(img, w, h, z=ZOOM, cx=look["focus"]["cx"], cy=look["focus"]["cy"])
        if magazine: return magazine_frame(t, img, srcs[1].next() if mask else None, zoomed)
        span = next((s for s in spans if s["s"] <= t < s["e"]), None)
        if not span and not (hook and t < hook_end): return img
        canvas = img.copy()
        if hook and t < hook_end:
            im = hook_sized()
            fade = min(1.0, t / 0.18, (hook_end - t) / 0.2)
            stamp(canvas, im, w / 2 - im.width / 2, h * 0.13, fade)
        if span:
            im = sized(caption_art(span, t, style), look["text"])
            stamp(canvas, im, w / 2 - im.width / 2, y - im.height / 2)
        return canvas

    def magazine_frame(t, img, matte, zoomed):
        canvas = img.convert("RGBA")
        if matte is not None:
            if zoomed: matte = cover(matte, w, h, z=ZOOM, cx=look["focus"]["cx"], cy=look["focus"]["cy"])
            V.masthead_back(canvas, t, spoken, keys, V.person(canvas, matte))
        V.CAPTIONS[style](canvas, t, spoken, keys, **lines)
        if hook and t < hook_end:
            im = hook_sized()
            stamp(canvas, im, w / 2 - im.width / 2, h * 0.13, min(1.0, t / 0.18, (hook_end - t) / 0.2))
        return canvas

    def sources(t0):
        base_reader = Reader(base, w, h, t0, fill=True)
        return (base_reader, Reader(mask, w, h, t0, fill=True)) if mask else (base_reader,)

    parallel.render(out, int(total * FPS), frame, sources, audio=base, size=(w, h))

def _masker():
    if sys.platform != "darwin":
        return [sys.executable, os.path.join(ENGINE, "personmask.py")]
    swift = os.path.join(ENGINE, "personmask.swift")
    tool = os.path.join(os.path.expanduser("~/Library/Caches/cutroom"), "personmask")
    if not os.path.exists(tool) or os.path.getmtime(tool) < os.path.getmtime(swift):
        os.makedirs(os.path.dirname(tool), exist_ok=True)
        subprocess.run(["swiftc", "-O", swift, "-o", tool], check=True)
    return [tool]

def person_mask(video, media, segs):
    """A person matte of the cut (white where the person is), kept per cut so re-renders of the same cut reuse it."""
    name = "mask_" + hashlib.sha1(json.dumps(segs).encode()).hexdigest()[:10] + ".mp4"
    out = path(video, name)
    if os.path.exists(out): return out
    for old in os.listdir(edit_dir(video)):
        if old.startswith("mask_") and old.endswith((".mp4", ".webm")): os.remove(path(video, old))
    sw, sh = probe_size(media)
    mw, mh = sw // 2 - sw // 2 % 2, sh // 2 - sh // 2 % 2
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [ENGINE, os.environ.get("PYTHONPATH")]))}
    part = out + ".part.mp4"
    maker = subprocess.Popen([*_masker(), media, str(mw), str(mh)], stdout=subprocess.PIPE, env=env)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{mw}x{mh}", "-r", str(FPS), "-i", "-",
                    "-c:v", "libx264", "-crf", "8", "-pix_fmt", "yuv420p", part], stdin=maker.stdout, check=True)
    maker.stdout.close()
    if maker.wait(): raise RuntimeError("the person mask failed")
    os.replace(part, out)
    return out

def action_pages(total):
    """(start, step, pictures) for each page of the close look: a picture a second, further apart in long footage."""
    step = max(1.0, total / (ACTION_PAGE * ACTION_PAGES))
    count = max(1, round(total / step))
    return [(first * step, step, min(ACTION_PAGE, count - first)) for first in range(0, count, ACTION_PAGE)]

def action(video):
    """The whole footage close up, a picture a second with its source time, for choosing moments."""
    prepare(video)
    media, cols, gap, tall = path(video, "source.mp4"), 8, 4, 360
    def page(numbered):
        n, (start, step, count) = numbered
        out = path(video, f"action_{n}.jpg")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{count * step:.3f}", "-i", media, "-frames:v", "1", "-vf",
                        f"fps=1/{step:.3f},scale=-2:{tall},tile={cols}x{-(-count // cols)}:padding={gap}", "-q:v", "4", out], check=True)
        im = Image.open(out).convert("RGB")
        d, wide = ImageDraw.Draw(im), (im.width - gap * (cols - 1)) / cols
        for i in range(count):
            x, y, said = (i % cols) * (wide + gap) + 6, (i // cols) * (tall + gap) + 6, f"{start + (i + 0.5) * step:.1f}"
            d.rectangle((x, y, x + 12 * len(said) + 8, y + 26), fill=(0, 0, 0))
            d.text((x + 4, y + 2), said, font=font(HELV, 20), fill=(255, 255, 255))
        im.save(out, quality=85)
        return out
    pages = action_pages(probe_duration(media))
    with ThreadPoolExecutor(len(pages)) as pool:
        return {"files": list(pool.map(page, enumerate(pages, 1))), "times": "source seconds", "every": round(pages[0][1], 2)}

def sheet(video, media=None, fps=None):
    now = status(video)
    latest = now["latest"]
    built = path(video, f"versions/v{now['versions'][-1]}/assets/base.mp4") if now["versions"] else None
    if not latest and built and os.path.exists(built): latest = built
    if not media and not latest: prepare(video)
    media = media or path(video, latest or "source.mp4")
    if not os.path.exists(media): raise SystemExit(f"no such file: {media}")
    os.makedirs(edit_dir(video), exist_ok=True)
    total = probe_duration(media)
    cols, rows = 6, 4
    step = 1 / float(fps) if fps else max(total / (cols * rows), 0.25)
    rows = max(1, min(8, -(-int(total / step + 0.999) // cols)))
    out = path(video, f"sheet_{os.path.splitext(os.path.basename(media))[0]}.jpg")
    gap = 4
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", media, "-frames:v", "1", "-vf",
                    f"fps=1/{step:.3f},scale=-2:360,tile={cols}x{rows}:padding={gap}", "-q:v", "4", out], check=True)
    im = Image.open(out).convert("RGB")
    d = ImageDraw.Draw(im)
    cw, ch = (im.width - gap * (cols - 1)) / cols, (im.height - gap * (rows - 1)) / rows
    for i in range(cols * rows):
        t = i * step + step / 2
        if t > total: break
        x, y = (i % cols) * (cw + gap) + 6, (i // cols) * (ch + gap) + 6
        stamp = _clock(t)
        d.rectangle((x, y, x + 12 * len(stamp) + 8, y + 26), fill=(0, 0, 0))
        d.text((x + 4, y + 2), stamp, font=font(HELV, 20), fill=(255, 255, 255))
    im.save(out, quality=82)
    return {"file": out, "frames": cols * rows, "every": round(step, 2), "duration": round(total, 1)}

def adopt(video, media):
    if not os.path.exists(media): raise SystemExit(f"no such file: {media}")
    n = next_version(video)
    out = path(video, f"cut_v{n}.mp4")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", media, "-c", "copy", "-movflags", "+faststart", out], check=True)
    src = path(video, "source.mp4")
    return {"file": f"edit/cut_v{n}.mp4", "version": n, "duration": round(probe_duration(out), 1),
            "footage": round(probe_duration(src), 1) if os.path.exists(src) else 0, "cuts": 0}

def shots(media):
    """Seconds where the picture jumps: a cut, a punch-in or a full-screen graphic."""
    log = subprocess.run(["ffmpeg", "-v", "info", "-i", media, "-an", "-vf", "scale=320:-2,select='gt(scene,0.08)',showinfo",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    found = []
    for t in (round(float(t), 2) for t in re.findall(r"pts_time:([0-9.]+)", log)):
        if not found or t - found[-1] >= 0.3: found.append(t)
    return found

def reference(video, name):
    name = os.path.basename(name)
    media = os.path.join(video, "clips", name)
    if not os.path.exists(media): raise SystemExit(f"no such clip: {name}")
    held = references(video)
    if name not in held:
        with open(os.path.join(video, "clips", "references.json"), "w") as f: json.dump(held + [name], f)
    total = probe_duration(media)
    w, h = _display_size(media)
    cuts = shots(media)
    lengths = [round(b - a, 2) for a, b in zip([0.0] + cuts, cuts + [total])]
    return {"reference": name, "sheet": sheet(video, media, min(4.0, max(0.5, 48 / max(total, 1))))["file"],
            "duration": round(total, 1), "shape": "vertical" if h > w else "square" if h == w else "wide", "size": [w, h],
            "shots": len(lengths), "average_shot": round(total / len(lengths), 2), "shortest_shot": min(lengths),
            "longest_shot": max(lengths), "cuts_at": cuts[:80], "footage": [os.path.basename(f) for f in clips(video)]}

# ------------------------------------------------------------------ cli
def main(argv):
    if len(argv) < 2: print(__doc__); return 1
    cmd, video = argv[0], argv[1]
    if cmd in ("ingest", "listen"): print((ingest if cmd == "ingest" else listen_once)(video, json.loads(argv[2]) if len(argv) > 2 and argv[2] else None))
    elif cmd == "prepare": prepare(video); print(json.dumps({"pictured": pictured(video)}))
    elif cmd == "ahead": ahead(video)
    elif cmd == "status": print(json.dumps(status(video)))
    elif cmd == "show": print(show(video))
    elif cmd == "set":
        apply(video, json.loads(argv[2])); print(show(video))
    elif cmd == "render": print(json.dumps(render(video)))
    elif cmd == "build": print(json.dumps(render(video, export=False)))
    elif cmd == "export": print(json.dumps(export(video, int(argv[2]))))
    elif cmd == "scene": print(json.dumps(scene(video)))
    elif cmd == "frames": print(json.dumps(frames(video, sorted({round(float(t), 2) for t in argv[2].split(",")})[:12])))
    elif cmd == "plan": print(json.dumps(plan(video)))
    elif cmd == "check": print(check(video))
    elif cmd == "sheet": print(json.dumps(sheet(video, *[a for a in argv[2:4] if a])))
    elif cmd == "action": print(json.dumps(action(video)))
    elif cmd == "adopt": print(json.dumps(adopt(video, argv[2])))
    elif cmd == "reference": print(json.dumps(reference(video, argv[2])))
    else: print(__doc__); return 1
    return 0

if __name__ == "__main__":
    try: sys.exit(main(sys.argv[1:]))
    except subprocess.CalledProcessError as e: sys.exit(f"{os.path.basename(str(e.cmd[0]))} exited with {e.returncode}")
