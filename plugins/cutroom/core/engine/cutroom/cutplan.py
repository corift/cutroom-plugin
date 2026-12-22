"""Cut planning: transcription, energy envelope, silence-snapped segments, base assembly, QA.

Rules this module enforces (see references/cut-rules.md):
  * boundaries snap to the quietest 10 ms point near the requested time (never mid-word)
  * pauses are found on the DRIED voice (speech_env: Apple voice isolation): room echo otherwise keeps every
    pause above SIL_DB and nothing gets trimmed
  * on face-visible sections, pauses > MAX_PAUSE are shortened, leaving HANDLE of air on both sides (~0.16 s joins)
  * inside `tight` windows (face covered by full-screen B-roll) pauses > 0.25 s are trimmed
  * QA re-transcribes the assembled cut and fails on doubled words ("so so") / lost words
"""
import json, os, re, subprocess, tempfile, wave
import numpy as np

from . import account
from .core import mezzanine, probe_size

HOP = 0.01          # envelope resolution (s)
MAX_PAUSE = 0.25    # trim pauses longer than this (was 0.50: left 0.3-0.5 s of dead air at most joins)
TIGHT_PAUSE = 0.25  # face hidden under B-roll: trim pauses longer than this
HANDLE = 0.08       # air kept either side of a trimmed pause (was 0.12)
SIL_DB = -42        # silence threshold on the RAW audio (dBFS)
SIL_DB_DRY = -38    # silence threshold on the dried voice (speech_env)

# ------------------------------------------------------------------ transcription
VERBATIM = "Um, so, uh, I wanted to, I wanted to say, wait, let me start again. So, um, I wanted to say this."

def transcribe(media, out_json, prompt=""):
    """Word-timestamped transcript -> {"text", "words": [{"word", "start", "end"}], "provider"}.
    Groq whisper-large-v3 with a verbatim prompt, so repeats and false starts stay in: GROQ_API_KEY, else the
    signed-in Cutroom account. ElevenLabs Scribe (ELEVENLABS_API_KEY) steps in when Groq is unavailable.
    Keys are never printed. `prompt` adds names and spellings for Groq."""
    with tempfile.TemporaryDirectory() as td:
        mp3 = os.path.join(td, "a.mp3")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", media, "-ac", "1", "-ar", "16000", "-b:a", "64k", mp3], check=True)
        ways = []
        if os.environ.get("GROQ_API_KEY"): ways.append(lambda: _groq(mp3, td, prompt))
        if cutroom_site() and account.key(): ways.append(lambda: _hosted(mp3, td))
        if os.environ.get("ELEVENLABS_API_KEY"): ways.append(lambda: _scribe(mp3, td))
        if not ways: raise RuntimeError("no transcription: sign in to Cutroom, or set GROQ_API_KEY")
        res, failed = None, []
        for way in ways:
            try:
                res = way()
                break
            except (RuntimeError, ValueError, subprocess.CalledProcessError) as error:
                failed.append(str(error))
        if res is None: raise RuntimeError("; ".join(failed))
        if "groq" in str(res.get("provider", "")):
            spoken = [w for w in res["words"] if any(c.isalnum() for c in w["word"])]
            res["words"] = tightened(spoken, envelope(mp3))
    json.dump(res, open(out_json, "w"), indent=1)
    return res

def _curl_json(td, header, url, fields):
    # The key goes through a curl config file so it never shows up in the process list.
    cfg = os.path.join(td, "h")
    with open(cfg, "w") as f: f.write(f'header = "{header}"\n')
    cmd = ["curl", "-s", "-m", "600", "--retry", "2", "-K", cfg, url]
    for k, v in fields: cmd += ["-F" if k == "file" else "--form-string", f"{k}={v}"]
    return json.loads(subprocess.check_output(cmd))

def _scribe(mp3, td):
    model = os.environ.get("SCRIBE_MODEL", "scribe_v2")
    res = _curl_json(td, f"xi-api-key: {os.environ['ELEVENLABS_API_KEY']}", "https://api.elevenlabs.io/v1/speech-to-text",
                     [("model_id", model), ("language_code", "en"), ("timestamps_granularity", "word"),
                      ("tag_audio_events", "false"), ("file", f"@{mp3}")])
    if "words" not in res: raise RuntimeError(f"transcription failed: {str(res)[:300]}")
    words = [{"word": w["text"], "start": w["start"], "end": w["end"]} for w in res["words"] if w.get("type") == "word"]
    return {"text": res.get("text", ""), "words": words, "provider": f"elevenlabs/{model}"}

def cutroom_site():
    return account.site()

def _hosted(mp3, td):
    cfg = os.path.join(td, "h")
    with open(cfg, "w") as f: f.write(f'header = "Authorization: Bearer {account.key()}"\n')
    out = subprocess.check_output(["curl", "-s", "-m", "600", "-K", cfg, "-H", "content-type: audio/mpeg",
                                   "--data-binary", f"@{mp3}", f"{cutroom_site()}/transcribe"])
    res = json.loads(out)
    if "words" not in res: raise RuntimeError(f"transcription failed: {res.get('error', str(res)[:300])}")
    return res

def _groq(mp3, td, prompt):
    fields = [("model", "whisper-large-v3"), ("response_format", "verbose_json"),
              ("timestamp_granularities[]", "word"), ("language", "en"), ("temperature", "0"),
              ("prompt", f"{VERBATIM} {prompt}".strip()), ("file", f"@{mp3}")]
    res = _curl_json(td, f"Authorization: Bearer {os.environ['GROQ_API_KEY']}",
                     "https://api.groq.com/openai/v1/audio/transcriptions", fields)
    if "words" not in res: raise RuntimeError(f"transcription failed: {str(res)[:300]}")
    res["provider"] = "groq/whisper-large-v3"
    return res

# ------------------------------------------------------------------ energy / silence
def envelope(media, sr=16000):
    """RMS dBFS per 10 ms."""
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", media, "-ac", "1", "-ar", str(sr),
                                   "-f", "s16le", "-"])
    a = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
    h = int(sr * HOP); n = len(a) // h
    return 20 * np.log10(np.sqrt((a[:n * h].reshape(n, h) ** 2).mean(1)) + 1e-9)

def speech_env(src):
    """(envelope, silence threshold) for planning a cut: the dried voice (Apple voice isolation, macOS) when available,
    else the raw audio. Use: env, th = cp.speech_env(SRC); cp.trim_edges(cp.plan(KEEPS, env, thresh=th), env, thresh=th)"""
    from . import voice
    dry = voice.dried(src, 100)
    return (envelope(dry), SIL_DB_DRY) if dry else (envelope(src), SIL_DB)

def silences(env, thresh=SIL_DB, min_d=0.12):
    quiet = env < thresh
    out, start = [], None
    for i, q in enumerate(quiet):
        if q and start is None: start = i
        if (not q or i == len(quiet) - 1) and start is not None:
            if (i - start) * HOP >= min_d: out.append((start * HOP, i * HOP))
            start = None
    return out

def snap(t, env, window=0.15):
    """Move t to the quietest point within ±window (ties -> closest)."""
    i0, i1 = max(0, int((t - window) / HOP)), min(len(env) - 1, int((t + window) / HOP))
    seg = env[i0:i1 + 1]
    if not len(seg): return t
    cand = np.where(seg <= seg.min() + 1.5)[0] + i0
    best = cand[np.argmin(np.abs(cand * HOP - t))]
    return round(best * HOP, 3)

def tightened(words, env):
    """Whisper stretches a word over the silence beside it. Pull each word's edges back to where the voice is."""
    if not len(env): return words
    floor, loud = np.percentile(env, 5), np.percentile(env, 95)
    quiet = silences(env, max(SIL_DB, floor + 0.3 * (loud - floor)), 0.14)
    out = []
    for w in words:
        s, e = float(w["start"]), float(w["end"])
        voiced, at = [], s
        for a, b in quiet:
            if b <= s or a >= e: continue
            if a - at > 0.05: voiced.append((at, a))
            at = max(at, b)
        if e - at > 0.05: voiced.append((at, e))
        if voiced:
            ends = w["word"].strip()[-1:] in ".,?!"
            s, e = voiced[0] if ends else max(voiced, key=lambda v: v[1] - v[0])
        out.append({**w, "start": round(s, 3), "end": round(e, 3)})
    return out

# ------------------------------------------------------------------ planning
def plan(keeps, env, tight=(), max_pause=MAX_PAUSE, tight_pause=TIGHT_PAUSE, handle=HANDLE, thresh=SIL_DB, words=()):
    """keeps: [(src_start, src_end[, snap_window]), ...] rough content ranges (sentence level).
    Use a tiny snap_window (e.g. 0.02) when a boundary must stay exactly where you measured it
    (e.g. right before a retake's first word).
    tight: [(src_start, src_end)] windows where the face is hidden -> trim harder.
    words: [(start, end)] transcribed words; a quiet stretch where one starts is speech, never a pause.
    thresh: silence level (dB). In an echo-y room plan on a dried voice track (voiceisolate.swift, 100% wet):
    the raw room tail sits above -42 dB and hides every pause.
    Returns [(s, e)] segments in source time."""
    sil = silences(env, thresh)
    segs = []
    for k in keeps:
        s, e = k[0], k[1]
        win = k[2] if len(k) > 2 else 0.15
        s = s if s <= 0.01 else snap(s, env, win)   # never snap the very first frame into a word
        e = snap(e, env, win)
        cur = s
        for a, b in sil:
            if a <= s or b >= e: continue
            if any(a + handle < ws < b - handle for ws, _ in words): continue
            limit = tight_pause if any(ta <= a and b <= tb for ta, tb in tight) else max_pause
            if b - a > limit:
                segs.append((cur, round(a + handle, 3)))
                cur = round(b - handle, 3)
        segs.append((cur, e))
    return [(a, b) for a, b in segs if b - a > 0.08]

def trim_edges(segs, env, thresh=SIL_DB, head=0.08, tail=0.10, words=()):
    """Waveform pass: pull every segment's start/end in to where speech energy actually begins/ends
    (+ a small handle). Kills dead air that sits at a keep's edges (e.g. reaching for the camera
    after the last word), which plan() never touches because it only trims pauses *inside* keeps.
    words: [(start, end)] transcribed words; an edge never moves past the first or last word inside the segment."""
    out = []
    for a, b in segs:
        i0, i1 = int(a / HOP), min(len(env) - 1, int(b / HOP))
        loud = np.where(env[i0:i1 + 1] >= thresh)[0]
        if not len(loud): continue
        na = max(a, round((i0 + loud[0]) * HOP - head, 3))
        nb = min(b, round((i0 + loud[-1]) * HOP + tail, 3))
        inside = [(ws, we) for ws, we in words if a <= ws and we <= b]
        if inside:
            na = min(na, max(a, round(inside[0][0] - head, 3)))
            nb = max(nb, min(b, round(inside[-1][1] + tail, 3)))
        if nb - na > 0.08: out.append((na, nb))
    return out

def report(segs):
    """Human-readable cut plan for the review gate."""
    t, lines = 0.0, []
    for i, (a, b) in enumerate(segs):
        lines.append(f"{i:02d}  src {a:6.2f}-{b:6.2f}  out {t:6.2f}  len {b - a:5.2f}"
                     + ("   <-- SHORT (<0.6s)" if b - a < 0.6 else ""))
        t += b - a
    lines.append(f"total {t:.2f}s, {len(segs)} segments, {len(segs) - 1} cuts")
    return "\n".join(lines)

# ------------------------------------------------------------------ assembly
MAX_INPUTS = 8
SKIP_GAP = 2.0

def _runs(segs):
    """Group segments into runs read from one seeked input each, splitting at the widest cut-away gaps, so the
    footage between keeps is skipped instead of decoded. At most MAX_INPUTS runs keeps memory flat on long takes."""
    gaps = sorted(((segs[i][0] - segs[i - 1][1], i) for i in range(1, len(segs))), reverse=True)
    starts = sorted([0] + [i for g, i in gaps[:MAX_INPUTS - 1] if g >= SKIP_GAP])
    return [segs[i0:i1] for i0, i1 in zip(starts, starts[1:] + [len(segs)])]

def build(src, segs, out, fps=30, polish=True, speed=1.0):
    """Trim/concat with 12 ms audio fades at every join; writes out + segments.json next to it.
    speed > 1 speeds the whole cut up (setpts + atempo); segments.json out_start is in sped-up time."""
    parts, labels, inputs, i = [], [], [], 0
    for k, run in enumerate(_runs(segs)):
        t0 = run[0][0]
        inputs += ["-ss", str(t0), "-t", str(run[-1][1] - t0 + 0.5), "-i", src]
        for s, e in run:
            d = e - s; f = min(0.012, d / 4)
            parts.append(f"[{k}:v]trim={s - t0}:{e - t0},setpts=PTS-STARTPTS,fps={fps}[v{i}]")
            parts.append(f"[{k}:a]atrim={s - t0}:{e - t0},asetpts=PTS-STARTPTS,afade=t=in:d={f},afade=t=out:st={d - f:.4f}:d={f}[a{i}]")
            labels.append(f"[v{i}][a{i}]"); i += 1
    vout = "[vc]" if speed != 1.0 else "[v]"
    parts.append("".join(labels) + f"concat=n={len(segs)}:v=1:a=1{vout}[araw]")
    if speed != 1.0:
        parts.append(f"[vc]setpts=PTS/{speed},fps={fps}[v]")
    chain = ("highpass=f=80,equalizer=f=3500:t=q:w=1.2:g=2.5,"
             "acompressor=threshold=-20dB:ratio=3:attack=5:release=80:makeup=2,"
             "loudnorm=I=-16:TP=-1.5:LRA=9,aresample=48000") if polish else "aresample=48000"
    chain += ",aformat=channel_layouts=stereo"  # ffmpeg 5.x (cloud editor) can't pick a layout after loudnorm
    parts.append(f"[araw]{'atempo=%s,' % speed if speed != 1.0 else ''}{chain}[a]")
    subprocess.run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", ";".join(parts),
                    "-map", "[v]", "-map", "[a]", *mezzanine(probe_size(src)), "-c:a", "pcm_s16le" if out.endswith(".mov") else "aac",
                    "-b:a", "256k", out], check=True)
    t, meta = 0.0, []
    for s, e in segs:
        meta.append({"src_start": s, "src_end": e, "out_start": round(t, 4)}); t += (e - s) / speed
    json.dump(meta, open(os.path.join(os.path.dirname(out) or ".", "segments.json"), "w"), indent=1)
    return meta

def src_to_out(t, meta):
    """Map a source timestamp to output time (None if it was cut)."""
    for m in meta:
        if m["src_start"] <= t <= m["src_end"]:
            return round(m["out_start"] + t - m["src_start"], 3)
    return None

# ------------------------------------------------------------------ QA
def _norm(w): return re.sub(r"[^a-z0-9']", "", w.lower())

def qa(media, out_json, expected=""):
    """Re-transcribe the cut. Flags doubled words and (if `expected` given) missing words."""
    res = transcribe(media, out_json)
    ws = [_norm(w["word"]) for w in res["words"]]
    issues = []
    for a, b in zip(res["words"], res["words"][1:]):          # dead air the planner missed
        if b["start"] - a["end"] > MAX_PAUSE + 0.1:
            issues.append(f"pause {b['start'] - a['end']:.2f}s at {a['end']:.2f}s ('{a['word'].strip()}' -> '{b['word'].strip()}')")
    for i in range(1, len(ws)):
        if ws[i] and ws[i] == ws[i - 1] and ws[i] not in ("that", "had"):
            issues.append(f"doubled '{ws[i]}' at {res['words'][i]['start']:.2f}s")
    if expected:
        exp = [_norm(w) for w in expected.split() if _norm(w)]
        got = " ".join(ws)
        missing = [w for w in dict.fromkeys(exp) if w not in got]
        if missing: issues.append("possibly missing: " + ", ".join(missing[:20]))
    print("QA transcript:", res.get("text", "").strip())
    print("QA issues:", issues or "none")
    return issues
