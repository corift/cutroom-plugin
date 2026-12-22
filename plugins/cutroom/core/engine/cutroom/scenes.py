"""The scene: one HTML file, edit/scene.html, holding everything drawn around the speaker."""
import html
import json
import os
import re
import subprocess
import tempfile

from . import core
from .reels import draw, tokens

FAMILIES = {"Display": core.DISPLAY, "Instrument": core.INSTRUMENT, "Mono": os.path.join(core.ASSETS, "fonts", "JetBrainsMono[wght].ttf")}
LAYER = re.compile(r"<layer\b([^>]*)>(?:\s*</layer>)?", re.I)
SCRIPT = re.compile(r"<script>(.*?)</script>", re.S | re.I)
PHRASE = re.compile(r"""\bat\(\s*(["'`])(.+?)\1""")
SOURCES = {"person": "assets/person.webm", "video": "assets/base.mp4"}
BLANK = """<div id="note" style="position:absolute;left:90px;top:200px;width:900px;z-index:3;text-align:center;font-family:Display;font-size:120px;font-weight:900;color:#fff36a"></div>

<script>
tl.set("#note", { opacity: 0 }, 0);
</script>
"""


def spoken(look):
    return [{"w": " ".join(tokens(w["w"])), "s": round(w["s"], 3)} for w in look["spoken"] if tokens(w["w"])]


def moment(words, phrase, after=-1):
    want = tokens(phrase)
    said = [(key, w["s"]) for w in words for key in w["w"].split()]
    for i, (_, start) in enumerate(said):
        if start > after and want and [k for k, _ in said[i : i + len(want)]] == want:
            return start
    return None


def starter(*, look, fonts, matte):
    if not look.get("reel"):
        return BLANK
    layer = lambda name, src, _: f'<layer id="{name}" of="{"person" if src == SOURCES["person"] else "video"}"></layer>'
    parts, moves = draw(dict(look=look, fonts=fonts, matte=matte, video=layer))
    words, reel = spoken(look), look["reel"]
    names, lines, last = [], [], None
    for cue in [*reel["cues"], *([{"t": reel["turn"], "text": reel["turn_text"]}] if reel["turn"] else [])]:
        after = names[-1][1] if names else -1
        name = f"cue{len(names) + 1}"
        found = moment(words, cue["text"], after)
        if found is not None and abs(found - cue["t"]) < 0.02:
            lines.append(f"const {name} = at({json.dumps(cue['text'])}{f', {last}' if last else ''});")
        else:
            lines.append(f"const {name} = {cue['t']:g};")
        names.append((name, cue["t"]))
        last = name
    for move in moves.split("\n"):
        head, _, tail = move.rpartition(",")
        t = float(tail[:-2])
        near = [n for n in names if n[1] <= t + 0.001]
        if near:
            offset = round(t - near[-1][1], 3)
            tail = near[-1][0] + (f" + {offset:g}" if offset > 0.002 else "") + ");"
        lines.append(f"{head}, {tail}")
    text = "\n".join(parts) + "\n\n<script>\n" + "\n".join(lines) + "\n</script>\n"
    for family, path in FAMILIES.items():
        if (path, 0) in fonts.faces:
            text = text.replace(fonts.faces[(path, 0)], family)
    return text


def problem(script):
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write("(tl, gsap, at, total) => {" + script + "\n};")
    try:
        done = subprocess.run(["node", "--check", f.name], capture_output=True, text=True)
    finally:
        os.unlink(f.name)
    if not done.returncode:
        return None
    said = [line for line in done.stderr.splitlines() if line.strip() and not line.lstrip().startswith("at ")]
    return " ".join(said[1:5]).strip() or "it does not parse"


def built(*, text, look, matte, video):
    script = "\n".join(SCRIPT.findall(text))
    body = SCRIPT.sub("", text)
    broken = problem(script)
    if broken:
        raise SystemExit(f"the script in edit/scene.html has a mistake: {broken}")
    words = spoken(look)
    lost = [phrase for _, phrase in PHRASE.findall(script) if moment(words, phrase) is None]
    if lost:
        raise SystemExit(f"edit/scene.html waits for words that are not in the cut: {', '.join(lost)}")
    count = 0

    def layer(match):
        nonlocal count
        marks = dict(re.findall(r'(\w+)="([^"]*)"', match.group(1)))
        if not re.fullmatch(r"[a-z][\w-]*", marks.get("id", "")) or marks.get("of") not in SOURCES:
            raise SystemExit('a layer in edit/scene.html needs an id and of="person" or of="video"')
        if marks["of"] == "person" and not matte:
            raise SystemExit("there is no person cutout for this video, so edit/scene.html cannot use of=\"person\"")
        count += 1
        made = video(marks["id"], SOURCES[marks["of"]], 10 + count)
        return made.replace(f'z-index:{10 + count}"', f'z-index:{html.escape(marks.get("z", "2"))}"', 1)

    parts = LAYER.sub(layer, body)
    find = (
        f"const said = {json.dumps([[key, w['s']] for w in words for key in w['w'].split()])}, total = {look['total']:g};"
        "const at = (phrase, after = -1) => { const want = phrase.toLowerCase().match(/[\\p{L}\\p{N}]+/gu) ?? [];"
        "const i = said.findIndex(([, s], k) => s > after && want.every((w, n) => said[k + n]?.[0] === w));"
        "return i < 0 ? total : said[i][1]; };"
    )
    return [parts], find + "\n(() => {\n" + script + "\n})();"
