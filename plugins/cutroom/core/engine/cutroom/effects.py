"""Beat effects from the HyperFrames registry (Apache-2.0), chosen by the editor and drawn as graphic files.

edit.json lists them: {"effect": "title", "on": "frame by frame", "text": "frame by frame"}. Each lands where its
phrase is first said in the cut, so it follows the words through recuts. Each is a registry block kept as-is in
core/assets/effects; a copy per beat gets its own ids, the frame size and its words, so any number share one page.
"""
import json, math, os, re, shutil

CORE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LIBRARY = os.path.join(CORE, "assets", "effects")
BLOCKS = {
    "title": {"file": "hw-title.html", "id": "hw-title", "names": ["hw-t-"], "seconds": 1.8, "lead": 0.1,
              "use": "handwritten words with an underline above the head, for a name or a key phrase; text is what it says (1-4 words)"},
    "flash": {"file": "editorial-flash-overlay.html", "id": "editorial-flash-overlay", "names": ["ef-"], "seconds": 0.6, "lead": 0.35,
              "use": "a quick camera flash on the word, for a reveal or a turn"},
    "leak": {"file": "organic-light-leak-overlay.html", "id": "organic-light-leak-overlay", "names": ["hf-light-leak", "hf-leak-"], "seconds": 2.6, "lead": 0.4,
             "use": "a warm light leak drifting over the frame, for a soft moment or the closing line"},
    "circle": {"file": "hw-callout-circle.html", "id": "hw-callout-circle", "names": ["hw-co-"], "seconds": 2.2, "lead": 0.15,
               "use": "a hand-drawn circle around the speaker's face with a handwritten note beside it, for who they are or how they feel; text is the note (1-3 words)"},
    "arrow": {"file": "hw-arrow.html", "id": "hw-arrow", "names": ["hw-ar-"], "seconds": 2.2, "lead": 0.3,
              "ids": ['data-composition-id="hw-arrow"', '__timelines["hw-arrow"]'],
              "use": "a handwritten note with a drawn arrow pointing at the speaker, for calling them out or a self-aware aside; text is the note (1-4 words)"},
}
NOTED = {"title", "circle", "arrow"}
FLASH_PEAK = 0.6
LEAK_LEVELS = {"opacity: 0.9, duration": "opacity: 0.45, duration", "opacity: 0.46, duration": "opacity: 0.25, duration"}
APART = 1.0
SAME_APART = 1.5
TITLE_Y = 0.12
FACE = {"cx": 0.5, "cy": 0.38, "bottom": 0.47}


def library():
    return "; ".join(f"{name}: {b['use']}" for name, b in BLOCKS.items())


def chosen(listed):
    """The edit's effects, checked: a known effect, the phrase it lands on, and words for a title."""
    if not isinstance(listed, list): return []
    out = []
    for e in listed:
        kind, on = e.get("effect"), str(e.get("on") or "").strip()
        if kind not in BLOCKS: raise SystemExit(f"effect is one of {', '.join(BLOCKS)}")
        if not on: raise SystemExit(f"each effect needs on: the words it lands on, as said")
        text = str(e.get("text") or on).strip(" ,.?!\"'")
        out.append({"effect": kind, "on": on, **({"text": text} if kind in NOTED else {})})
    return out


def _phrase_starts(spoken, phrase, norm):
    want = [norm(k) for k in phrase.split() if norm(k)]
    said = [norm(x["w"]) for x in spoken]
    return [i for i in range(len(said) - len(want) + 1) if want and said[i:i + len(want)] == want]


def place(effects, spoken, total, hook_end, norm):
    """Times for the chosen effects: each at the first time its phrase is said after the hook. One shows at a time,
    APART seconds between any two and SAME_APART between two of a kind; an effect that can't fit is skipped with why."""
    taken, placed, skipped = [], [], []
    for e in effects:
        block = BLOCKS[e["effect"]]
        starts = [spoken[i]["s"] - block["lead"] for i in _phrase_starts(spoken, e["on"], norm)]
        if not starts:
            skipped.append(f'{e["effect"]} on "{e["on"]}": not said in the cut'); continue
        fits = [s for s in starts if s >= hook_end + 0.2 and s + block["seconds"] <= total - 0.2
                and all(s + block["seconds"] + gap <= a or s >= b + gap for a, b, k in taken for gap in [SAME_APART if k == e["effect"] else APART])]
        if not fits:
            skipped.append(f'{e["effect"]} on "{e["on"]}": ' + ("during the hook or the last moment" if all(s < hook_end + 0.2 or s + block["seconds"] > total - 0.2 for s in starts) else "too close to another effect"))
            continue
        taken.append((fits[0], fits[0] + block["seconds"], e["effect"]))
        placed.append({"kind": e["effect"], "start": fits[0], "duration": block["seconds"], **({"text": e["text"]} if "text" in e else {})})
    return sorted(placed, key=lambda g: g["start"]), skipped


def _sized(html, size):
    w, h = size
    return html.replace("1920", "\0W").replace("1080", "\0H").replace("\0W", str(w)).replace("\0H", str(h))


def _title(html, effect, size):
    w, h = size
    text = effect["text"]
    fit = int(0.84 * w / (0.46 * max(len(text), 4)))
    swap = {
        'text: "shine like the star you are"': f"text: {json.dumps(text)}",
        "fontSize: 120": f"fontSize: {min(150, fit)}",
        "start: 0.8, end: 3.2": "start: 0.15, end: 0.75",
        "y: null,": f"y: {int(h * TITLE_Y)},",
        "var DUR = 6;": f"var DUR = {effect['duration']};",
        "text-shadow: 0 2px 18px rgba(0, 0, 0, 0.4);": "text-shadow: 0 2px 4px rgba(0, 0, 0, 0.55), 0 4px 28px rgba(0, 0, 0, 0.6);",
    }
    for a, b in swap.items():
        if a not in html: raise RuntimeError(f"the registry title block changed: no {a!r}")
        html = html.replace(a, b)
    return html


def _face(focus, size):
    w, h = size
    fx, fy = focus["cx"] * w, focus["cy"] * h
    chin = focus.get("bottom") or focus["cy"] + FACE["bottom"] - FACE["cy"]
    r = max((chin - focus["cy"]) * h, 0.06 * h)
    return fx, fy, r


def _circle(html, effect, size, focus):
    w, h = size
    fx, fy, r = _face(focus, size)
    bw, bh = int(r * 1.9), int(r * 2.3)
    side = "left" if fx > w / 2 else "right"
    swap = {
        'style="left: 640px; top: 370px; width: 340px; height: 250px"':
            f'style="left: {int(fx - bw / 2)}px; top: {int(fy - bh / 2)}px; width: {bw}px; height: {bh}px; filter: drop-shadow(0 2px 6px rgba(0,0,0,0.45))"',
        'label: "look here!",\n          scribble: true,': f"label: {json.dumps(effect['text'])},\n          scribble: false,",
        'labelAt: "right", //': f'labelAt: "{side}", //',
        "font-size: 54px;": f"font-size: {int(w * 0.1)}px;",
        '"#hw-co-demo", 0.4);': '"#hw-co-demo", 0.05);',
        '"#hw-co-demo", 3.3);': f'"#hw-co-demo", {effect["duration"] - 0.4});',
        '{ visibility: "hidden" }, 3.98);': f'{{ visibility: "hidden" }}, {effect["duration"] - 0.02});',
        "</style>": "#hw-co-scene, #hw-co-target { display: none; }\n    </style>",
    }
    html = html.replace('viewBox="0 0 340 250"', f'viewBox="0 0 {bw} {bh}"').replace('data-duration="4"', f'data-duration="{effect["duration"]}"')
    for a, b in swap.items():
        if a not in html: raise RuntimeError(f"the registry circle block changed: no {a!r}")
        html = html.replace(a, b, 1)
    return html


def _arrow(html, effect, size, focus):
    w, h = size
    fx, fy, r = _face(focus, size)
    toward = -1 if fx > w / 2 else 1
    lx, ly = fx + toward * 0.22 * w, max(fy - r - 0.2 * h, 0.2 * h)
    tx, ty = lx - toward * 0.02 * w, ly + 0.035 * h
    a = math.atan2(fy - ty, fx - tx)
    hx, hy = fx - math.cos(a) * r * 1.05, fy - math.sin(a) * r * 1.05
    reach = math.hypot(hx - tx, hy - ty)
    bw, bh = int(reach), int(reach * 0.36)
    native = math.atan2(-0.42 * bh, bw - 14)
    turn = math.degrees(a - native)
    label = (f'<div id="hw-ar-note" style="position:absolute; left:{int(lx)}px; top:{int(ly - 0.03 * h)}px; transform:translate(-50%,-50%); '
             f'font-family:Caveat, cursive; font-weight:700; font-size:{int(w * 0.085)}px; color:#f4f2ec; white-space:nowrap; '
             f'text-shadow:0 2px 4px rgba(0,0,0,0.55), 0 4px 24px rgba(0,0,0,0.55); opacity:0">{effect["text"]}</div>')
    swap = {
        '<div\n        class="hw-arrow"\n        id="hw-ar-demo"\n        style="left: 560px; top: 320px; width: 380px; height: 180px"\n      >\n        <svg viewBox="0 0 380 180"></svg>\n      </div>':
            f'<div style="position: absolute; left: {int(tx - 4)}px; top: {int(ty - 0.72 * bh)}px; width: {bw}px; height: {bh}px; '
            f'transform-origin: 4px {0.72 * bh:.0f}px; transform: rotate({turn:.1f}deg); filter: drop-shadow(0 2px 6px rgba(0,0,0,0.45))">'
            f'<div class="hw-arrow" id="hw-ar-demo" style="left: 0; top: 0; width: {bw}px; height: {bh}px"><svg viewBox="0 0 {bw} {bh}"></svg></div></div>',
        '<div id="hw-ar-scene"><span>point at things</span></div>': label,
        '"#hw-ar-demo", 0.4);': ('"#hw-ar-demo", 0.3);\n        tl.fromTo("#hw-ar-note", { opacity: 0, scale: 0.85 }, { opacity: 1, scale: 1, duration: 0.25, ease: "back.out(2)" }, 0.02);'
                                 f'\n        tl.to("#hw-ar-note", {{ opacity: 0, duration: 0.3 }}, {effect["duration"] - 0.4});'),
        '"#hw-ar-demo", 3.4);': f'"#hw-ar-demo", {effect["duration"] - 0.4});',
        '{ visibility: "hidden" }, 3.98);': f'{{ visibility: "hidden" }}, {effect["duration"] - 0.02});',
    }
    html = html.replace('data-duration="4"', f'data-duration="{effect["duration"]}"')
    for a_, b in swap.items():
        if a_ not in html: raise RuntimeError(f"the registry arrow block changed: no {a_!r}")
        html = html.replace(a_, b, 1)
    return html


def write(folder, effects, size, focus=None):
    """Writes edit/effects/<id>.html for each placed effect and returns them as graphics.json entries."""
    if os.path.isdir(folder): shutil.rmtree(folder)
    if not effects: return []
    os.makedirs(folder)
    shutil.copytree(os.path.join(LIBRARY, "assets"), os.path.join(folder, "assets"))
    listed = []
    for k, effect in enumerate(effects):
        block = BLOCKS[effect["kind"]]
        gid = f"fx{k}-{effect['kind']}"
        with open(os.path.join(LIBRARY, block["file"])) as f: html = f.read()
        if effect["kind"] == "title": html = _title(html, effect, size)
        if effect["kind"] == "circle": html = _circle(html, effect, size, focus or FACE)
        if effect["kind"] == "arrow": html = _arrow(html, effect, size, focus or FACE)
        if effect["kind"] == "flash": html = html.replace("opacity: 0.92, duration: 0.04", f"opacity: {FLASH_PEAK}, duration: 0.04")
        if effect["kind"] == "leak":
            for x, y in LEAK_LEVELS.items():
                if x not in html: raise RuntimeError(f"the registry leak block changed: no {x!r}")
                html = html.replace(x, y)
        html = _sized(html, size)
        for named in block.get("ids", [f'"{block["id"]}"']): html = html.replace(named, named.replace(block["id"], gid))
        for name in block["names"]: html = html.replace(name, f"{gid}-")
        with open(os.path.join(folder, f"{gid}.html"), "w") as f: f.write(html)
        listed.append({"id": gid, "start": round(effect["start"], 3), "duration": effect["duration"], "dir": folder, "over": True})
    return listed
