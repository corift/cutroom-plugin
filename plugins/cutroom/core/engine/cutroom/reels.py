import html
import json
import re
import subprocess

import numpy as np

from . import brand, core


EXTRA = {"wordclones": 2, "coverswitch": 2, "threebeats": 4, "wavecut": 2, "splitreveal": 1}


def tokens(text):
    return re.findall(r"\w+", text.casefold())


def waveform(job):
    meta = job["meta"]
    if not meta:
        return None
    gaps = []
    for index, right in enumerate(meta[1:]):
        left_segment = meta[index]
        gaps.append((right["src_start"] - left_segment["src_end"], left_segment, right))
    said = job.get("words", [])
    wanted = {t for phrase in job.get("emphasis", []) for t in tokens(phrase)}

    def beside(gap):
        _, a, b = gap
        before = [w for w in said if (w["start"] + w["end"]) / 2 <= a["src_end"]]
        after = [w for w in said if (w["start"] + w["end"]) / 2 >= b["src_start"]]
        return [w.get("word", "").strip(" .,?!;:\"'“”") for w in (before[-1:] + after[:1])]

    def named(gap):
        return sum(bool(wanted & set(tokens(word))) for word in beside(gap))

    gaps = sorted((g for g in gaps if 0.14 <= g[0] <= 2.5), key=lambda g: (-named(g), -g[0]))
    for gap, a, b in [*gaps[:3], (0, meta[0], meta[0])]:
        if gap and any(
            a["src_end"] < (w["start"] + w["end"]) / 2 < b["src_start"] for w in said
        ):
            continue
        left = a["src_end"] if gap else a["src_start"]
        start = max(a["src_start"], left - 1.15)
        end = min(b["src_end"], left + gap + (1.15 if gap else 2.3))
        if end - start < 0.4:
            continue
        try:
            audio = subprocess.check_output(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-ss",
                    str(start),
                    "-i",
                    job["source"],
                    "-t",
                    str(end - start),
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "8000",
                    "-f",
                    "f32le",
                    "-",
                ],
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        samples = np.frombuffer(audio, dtype="<f4")
        if len(samples) < 3200:
            continue
        rms = np.sqrt(np.mean(samples[: len(samples) // 160 * 160].reshape(-1, 160) ** 2, axis=1))
        peak = float(np.max(rms))
        if not peak:
            continue
        lo, hi = round((left - start) * 50), round((left + gap - start) * 50)
        if gap and (not 0 < lo < hi < len(rms) or np.mean(rms[lo:hi]) > peak * 0.12):
            continue
        return {
            "bars": (rms / peak * 140).round().astype(int).tolist(),
            "lo": lo,
            "hi": hi,
            "gap": round(gap, 2),
            "names": beside((gap, a, b)) if gap else [],
            "at": b["out_start"] if gap else job["look"]["total"] * 0.5,
        }
    return None


def plan(job):
    total = job["look"]["total"]
    words = [w for w in job["look"]["spoken"] if 0 <= w["s"] < total and tokens(w["w"])]
    style = job["style"]
    if not words or (style == "threebeats" and len(words) < 4):
        return None
    keys = [tokens(w["w"]) for w in words]
    anchors = []
    cursor = 0
    for phrase in job["emphasis"][:4]:
        match = tokens(phrase)
        anchor = None
        if 0 < len(match) <= 8:
            for i in range(cursor, len(keys)):
                if keys[i][0] != match[0]:
                    continue
                span = []
                for j in range(i, min(len(keys), i + len(match))):
                    span.extend(keys[j])
                    if len(span) >= len(match):
                        break
                if span == match:
                    anchor = dict(words[i])
                    if style == "threebeats":
                        label = " ".join(w["w"] for w in words[i : j + 1])
                        if len(label) <= 24:
                            anchor["w"] = label
                    cursor = j + 1
                    break
        anchors.append(anchor)
    ratios = {
        "wordclones": [0.32, 0.57],
        "coverswitch": [0.25, 0.56],
        "threebeats": [0.17, 0.37, 0.54, 0.71],
        "wavecut": [],
        "splitreveal": [0.58],
    }[style]
    cues = []
    for n, fraction in enumerate(ratios):
        target = total * fraction
        floor = cues[-1]["t"] + min(0.35, total * 0.08) if cues else 0
        latest = total - min(0.35, total * 0.08) * (len(ratios) - n)
        next_anchor = next((w for w in anchors[n + 1 : len(ratios)] if w), None)
        if next_anchor:
            latest = min(latest, next_anchor["s"] - min(0.35, total * 0.08))
        if n < len(anchors) and anchors[n]:
            word = anchors[n]
        else:
            nearby = [w for w in words if floor <= w["s"] <= latest and len(w["w"]) >= 4]
            word = min(nearby or words, key=lambda w: abs(w["s"] - target))
        text = word["w"].strip(" .,?!;:\"'“”")
        cues.append({"t": round(max(floor, min(word["s"], latest)), 3), "text": text})
    spare = anchors[EXTRA[style] :][:1]
    turn = spare[0]["s"] if spare and spare[0] else None
    if turn is not None and cues and turn <= cues[-1]["t"]:
        turn = None
    return {
        "style": style,
        "cues": cues,
        "turn": turn,
        "turn_text": spare[0]["w"].strip(" .,?!;:\"'“”") if turn is not None else "",
        "wave": waveform(job) if style == "wavecut" else None,
    }


def captions(look):
    reel = look["reel"]
    if look["style"] in ("plain", "kallaway"):
        look["bold"] = "pill" if reel["style"] == "splitreveal" else "marker"
    if reel["style"] == "threebeats":
        premise = tokens(reel["cues"][0]["text"])
        start = reel["cues"][0]["t"]
        look["spans"] = [
            s
            for s in look["spans"]
            if tokens(s["text"]) != premise or abs(s["s"] - start) > 0.3
        ]


class Scene:
    def __init__(self, config):
        self.parts = []
        self.moves = []
        self.look = config["look"]
        self.total = config["look"]["total"]
        self.reel = config["look"]["reel"]
        self.cues = self.reel["cues"]
        self.matte = config["matte"]
        self.video = config["video"]
        self.focus = config["look"]["focus"]
        self.accent = "#{:02x}{:02x}{:02x}".format(*brand.color("marker", (255, 243, 106)))
        self.font = config["fonts"].display(70, 900)[0]
        self.serif = f"font-family:'{config['fonts'].family(core.INSTRUMENT, 0)}',Georgia,serif;font-style:normal;"

    def panel(self, *, key, css, body="", z=3):
        self.parts.append(
            f'<div id="reel-{key}" style="position:absolute;pointer-events:none;z-index:{z};{self.font}line-height:1;{css}">{body}</div>'
        )

    def move(self, *, key, at, duration=0, **props):
        target = key if key.startswith("#") else "#reel-" + key
        t = round(max(0, min(at, self.total)), 3)
        length = round(min(duration, self.total - t), 3)
        if length > 0:
            props = {"ease": "power3.out", **props, "duration": length}
        self.moves.append(f'tl.{"to" if length > 0 else "set"}("{target}",{json.dumps(props)},{t});')

    def show(self, *, key, start, end):
        self.move(key=key, at=0, opacity=0)
        self.move(key=key, at=start, opacity=1, duration=min(0.14, (end - start) / 4))
        self.move(key=key, at=end, opacity=0)

    def fit(self, *, text, wide, limit, serif=False):
        face = core.font(core.INSTRUMENT, 100) if serif else core.font(core.DISPLAY, 100, [36, 100, 900, 0])
        return round(min(limit, wide * 100 / max(1, face.getlength(text))))

    def title(self, *, index, top, color, size, extra="", z=3):
        self.panel(
            key=f"title{index}",
            z=z,
            body=html.escape(self.cues[index]["text"].upper()),
            css=f"left:0;width:100%;text-align:center;top:{top:g}px;color:{color};font-size:{size:g}px;letter-spacing:-.03em;white-space:nowrap;text-shadow:0 4px 15px #0006;{extra}",
        )

    def wordclones(self):
        a, b = [c["t"] for c in self.cues]
        turn = self.reel["turn"]
        face = self.focus["cy"] * 1920
        size = self.fit(text=self.cues[0]["text"].upper(), wide=1000, limit=430)
        top = max(50, face - size * 1.25) if self.matte else 80
        self.title(
            index=0,
            top=top,
            size=size,
            color=self.accent,
            extra="-webkit-text-stroke:8px #1c1824;paint-order:stroke fill;",
            z=2,
        )
        self.show(key="title0", start=a, end=b)
        self.move(key="title0", at=a, scale=0.3, y=180)
        self.move(key="title0", at=a, scale=1, y=0, duration=0.35)
        steady = b
        if b - a >= 1.6:
            grown, burst = a + (b - a) * 0.5, b - min(0.9, (b - a) * 0.3)
            steady = burst
            self.move(key="title0", at=grown, scale=1.35, duration=0.3)
            self.move(key="title0", at=burst, scale=5, y=960 - top - size / 2, duration=0.32)
        if not self.matte:
            return
        leave = b + (self.total - b) * 0.65
        if turn:
            leave = min(self.total - 0.3, max(leave, turn + 1.7))
        for n, side in enumerate((-1, 1)):
            key = f"#echo{n}-zoom"
            self.parts.append(self.video(f"echo{n}", "assets/person.webm", 11 + n))
            fade = "linear-gradient(#000 52%,transparent 74%)"
            self.move(
                key=key, at=0, opacity=0, zIndex=2, scale=0.88, y=70,
                filter="brightness(.9) saturate(.94)", maskImage=fade, webkitMaskImage=fade,
            )
            self.move(key=key, at=b + n * 0.19, opacity=1, x=side * 345, duration=0.32)
            self.move(key=key, at=leave, x=side * 1000, opacity=0, duration=0.3)
        self.parts.append(self.video("held", "assets/base.mp4", 13))
        near = f"radial-gradient(ellipse 270px 400px at {self.focus['cx'] * 100:.1f}% {min(80, (face + 640) / 19.2):.1f}%,#000 60%,transparent)"
        self.move(key="#held-zoom", at=0, opacity=0, zIndex=2, maskImage=near, webkitMaskImage=near)
        self.move(key="#held-zoom", at=steady, opacity=1)
        self.move(key="#held-zoom", at=leave + 0.3, opacity=0)
        if turn:
            for n, x in enumerate((-345, 0, 345)):
                middle = max(80, min(1000, self.focus["cx"] * 1080 + x))
                self.panel(
                    key=f"count{n}",
                    css=f"left:{middle - 52:.0f}px;top:{max(60, face - 440 + (70 if x else 0)):.0f}px;width:104px;line-height:104px;border-radius:50%;background:{self.accent};color:#151419;text-align:center;font-size:72px;box-shadow:0 5px #151419;",
                    body=str(n + 1),
                )
                self.show(key=f"count{n}", start=turn + n * 0.12, end=min(leave, turn + 1.8))

    def coverswitch(self):
        a, b = [c["t"] for c in self.cues]
        reset = self.reel["turn"] or b + (self.total - b) * 0.78
        size = self.fit(text=self.cues[0]["text"].upper(), wide=960, limit=400, serif=True)
        self.panel(
            key="frame",
            css="inset:0;border:26px solid #fff3dc;color:#fff5e6;background:linear-gradient(transparent 72%,#4f170c55);",
            body='<span style="position:absolute;bottom:250px;right:56px;width:190px;height:88px;background:repeating-linear-gradient(90deg,currentColor 0 5px,transparent 5px 9px,currentColor 9px 11px,transparent 11px 14px,currentColor 14px 22px,transparent 22px 26px)"></span>',
        )
        self.title(
            index=0,
            top=70,
            size=size,
            color="#fff5e6",
            extra=f"{self.serif}line-height:1.05;",
            z=2,
        )
        self.panel(key="flash", css="inset:0;background:#fff;")
        self.move(key="flash", at=0, opacity=0)
        for t in (a, reset):
            self.move(key="flash", at=t, opacity=0.8)
            self.move(key="flash", at=t + 0.02, opacity=0, duration=0.25)
        for key in ("title0", "frame"):
            self.show(key=key, start=a, end=b)
            self.move(key=key, at=reset, opacity=1)
        warm = "sepia(.2) saturate(1.2) brightness(1.05) contrast(1.02)"
        for key in ["#footage-zoom", "#person-zoom"] if self.matte else ["#footage-zoom"]:
            for t, grade in [
                (a, warm),
                (b, "saturate(.55) brightness(.76) contrast(1.22) hue-rotate(-10deg)"),
                (reset, warm),
            ]:
                self.move(key=key, at=t, filter=grade)
        self.panel(
            key="bars",
            css="inset:0;border-block:262px solid #0a0d11;background:radial-gradient(ellipse at center,transparent 25%,#071122b0 82%),linear-gradient(115deg,#03636c40,transparent 65%,#f1281528);",
        )
        self.show(key="bars", start=b, end=reset)
        self.title(
            index=1,
            top=1440,
            size=self.fit(text=self.cues[1]["text"].upper(), wide=700, limit=120),
            color="#f0584a",
            extra="letter-spacing:.14em;text-indent:.14em;",
        )
        self.show(key="title1", start=b, end=reset)
        self.move(key="title1", at=b, scaleX=0.86)
        self.move(key="title1", at=b, scaleX=1.04, duration=min(2.4, reset - b))

    def threebeats(self):
        a, b, c, d = [cue["t"] for cue in self.cues]
        text = html.escape(self.cues[0]["text"])
        size = self.fit(text=self.cues[0]["text"], wide=740, limit=104)
        self.panel(
            key="note",
            css=f"top:{self.look['y'] - 90:.0f}px;left:110px;width:860px;padding:58px 40px 62px;background:#fffef6;border:3px solid #1d1f21;border-radius:36px;box-shadow:0 14px #191b1a;color:#1b1e1b;text-align:center;font-size:{size}px;letter-spacing:-.04em;white-space:nowrap;",
            body=f'{text}<div id="reel-line" style="position:absolute;inset:50% 9% auto;height:14px;border-radius:9px;background:#e54230;transform-origin:left"></div>',
        )
        after = [s["s"] for s in self.look.get("spans", []) if s["s"] > a + 0.8]
        end = min(b, a + 1.9, *after)
        self.show(key="note", start=a, end=end)
        self.move(key="note", at=a, rotation=-9, y=60)
        self.move(key="note", at=a, rotation=-3, y=0, duration=0.24)
        self.move(key="line", at=0, scaleX=0, rotation=-4)
        self.move(key="line", at=a + (end - a) * 0.42, scaleX=1, duration=0.26)
        side = 66 if self.focus["cx"] >= 0.5 else 1080 - 66 - 216
        level = max(240, min(self.look["y"] - 330, self.focus["cy"] * 1920 + 130))
        for i, (t, end) in enumerate(zip([b, c, d], [c, d, d + (self.total - d) * 0.6]), 1):
            key = f"step{i}"
            self.panel(
                key=key,
                css=f"top:{level:.0f}px;left:{side}px;width:216px;height:216px;border-radius:50%;background:{self.accent};color:#161b16;border:4px solid #161b16;box-shadow:0 7px #161b16;text-align:center;{self.serif}font-size:178px;line-height:196px;",
                body=str(i),
            )
            self.show(key=key, start=t, end=end)
            self.move(key=key, at=t, scale=0.2, rotation=-28)
            self.move(key=key, at=t, scale=1, rotation=-6, duration=0.3)

    def wavecut(self):
        wave = self.reel["wave"]
        if not wave:
            return
        lo, hi, bars = wave["lo"], wave["hi"], wave["bars"]
        width = 880 / len(bars)
        start = self.reel["turn"] or max(0, wave["at"] - (1.5 if wave["gap"] else 0.6))
        start = max(0, min(start, self.total - 4.4))
        end = min(self.total, start + 5.8)
        top = min(1330, self.look["y"] + 105)
        blocks = []
        for name, begin, stop in (("left", 0, lo), ("gap", lo, hi), ("right", hi, len(bars))):
            if begin == stop:
                continue
            ticks = "".join(
                f'<rect x="{i * width:.2f}" y="{100 - max(5, h) / 2:g}" width="{width * 0.62:.2f}" height="{max(5, h)}" rx="2"/>'
                for i, h in enumerate(bars)
                if begin <= i < stop
            )
            tone = ("#ff903038", "#ff9757") if name == "gap" else ("#25493c", "#65d6ac")
            box = f'<rect x="{begin * width:.2f}" y="4" width="{(stop - begin) * width:.2f}" height="192" rx="12" fill="{tone[0]}" stroke="{tone[1]}" stroke-width="3"/>'
            word = ""
            if name != "gap" and len(wave.get("names", [])) == 2:
                word = f'<text x="{(begin + stop) / 2 * width:.1f}" y="252" text-anchor="middle" font-size="36" letter-spacing="2">{html.escape(wave["names"][name == "right"].upper()[:14])}</text>'
            blocks.append(f'<g id="reel-{name}" fill="#b7ffdc">{box}{ticks}{word}</g>')
        label = f"−{wave['gap']:.2f} s" if wave["gap"] else ""
        self.panel(
            key="wave",
            css=f"left:56px;top:{top:.0f}px;width:968px;padding:34px 42px 30px;background:#101817f7;border:2px solid #819488;border-radius:34px;box-shadow:0 21px 70px #0006;color:#fff;font-size:42px;letter-spacing:-.02em;",
            body=f'<div style="position:relative;height:66px"><span id="reel-before">Original audio</span><span id="reel-after" style="position:absolute;left:0">Edited audio</span><span id="reel-delta" style="position:absolute;right:0;color:#f9c38e">{label}</span></div>'
            f'<svg width="880" height="{266 if wave.get("names") else 200}" style="display:block;overflow:visible">{"".join(blocks)}<rect id="reel-head" width="5" height="212" y="-6" fill="#fff"/></svg>',
        )
        self.show(key="wave", start=start, end=end)
        self.move(key="wave", at=start, y=140)
        self.move(key="wave", at=start, y=0, duration=0.27)
        self.move(key="after", at=0, opacity=0)
        self.move(key="delta", at=0, opacity=0)
        self.move(key="head", at=start + 0.2, x=875, duration=1.5, ease="none")
        self.move(key="head", at=start + 1.75, opacity=0)
        if wave["gap"]:
            t = start + 2.7
            self.move(key="delta", at=start + 1.75, opacity=1, duration=0.2)
            self.move(key="gap", at=t, y=-150, opacity=0, duration=0.3)
            self.move(key="before", at=t + 0.25, opacity=0)
            self.move(key="after", at=t + 0.25, opacity=1)
            for key, sign in [("left", 1), ("right", -1)]:
                self.move(key=key, at=t + 0.25, x=sign * width * (hi - lo) / 2, duration=0.55)

    def splitreveal(self):
        a = self.cues[0]["t"]
        turn = self.reel["turn"]
        self.parts.append(self.video("detail", "assets/base.mp4", 2))
        y = max(0, min(100, (self.focus["cy"] * 1920 - 435) / 9.92))
        self.move(key="#footage", at=0, objectPosition=f"50% {y:.1f}%")
        self.move(key="#detail", at=0, objectPosition=f"50% {min(100, y + 8):.1f}%")
        self.move(key="#footage-zoom", at=0, height=904)
        self.move(key="#detail-zoom", at=0, top=918, filter="saturate(1.25) contrast(1.09) brightness(1.05)")
        self.move(
            key="#detail-zoom", at=a, filter="saturate(1.38) contrast(1.1) brightness(1.1)", duration=0.34
        )
        self.move(key="#detail", at=a, scale=1.16, duration=0.34)
        self.panel(key="seam", css="top:904px;height:14px;width:100%;background:#19241c;")
        for name, top, tone in [("Before", 116, "background:#122716;color:#fffde6"), ("After", 958, f"background:{self.accent};color:#102b1b")]:
            self.panel(
                key=name.lower(),
                css=f"left:45px;top:{top}px;{tone};font-size:39px;padding:14px 24px 16px;border-radius:36px;",
                body=name,
            )
        end = min(self.total, max(a + 2.6, turn or a + (self.total - a) * 0.6))
        self.panel(
            key="shade",
            css="left:0;right:0;bottom:0;height:560px;background:linear-gradient(transparent,#253510b8);",
        )
        self.show(key="shade", start=a, end=end)
        size = self.fit(text=self.cues[0]["text"], wide=820, limit=230, serif=True)
        self.panel(
            key="title0",
            css=f"left:56px;top:{1650 - size:g}px;color:#fff258;white-space:nowrap;{self.serif}font-size:{size}px;letter-spacing:-.02em;text-shadow:0 8px 0 #153621,0 10px 24px #1b2618;",
            body=html.escape(self.cues[0]["text"][:1].upper() + self.cues[0]["text"][1:]),
        )
        self.show(key="title0", start=a, end=end)
        self.move(key="title0", at=a, x=-700, scale=0.5, rotation=-15)
        self.move(key="title0", at=a, x=0, scale=1, rotation=-7, duration=0.45)
        for n, (x, top, wide) in enumerate([(110, 1130, 88), (880, 1050, 60), (930, 1420, 100)]):
            self.panel(
                key=f"star{n}",
                css=f"left:{x}px;top:{top}px;width:{wide}px;height:{wide}px;background:#ffffad;clip-path:polygon(50% 0,60% 40%,100% 50%,60% 60%,50% 100%,40% 60%,0 50%,40% 40%);",
            )
            self.show(key=f"star{n}", start=a + n * 0.15, end=end)
            self.move(key=f"star{n}", at=a + n * 0.15, scale=0, rotation=-45)
            for k in range(int((end - a) / 0.6)):
                self.move(key=f"star{n}", at=a + n * 0.15 + k * 0.6, scale=0.55 if k % 2 else 1, rotation=20 * (k % 2), duration=0.58)
        if turn:
            self.panel(
                key="spot",
                css=f"left:0;top:918px;width:100%;height:1002px;background:radial-gradient(ellipse 430px 470px at {self.focus['cx'] * 100:.0f}% 45%,#fff9ae30,transparent 60%,#0b1238a0 100%);",
            )
            self.show(key="spot", start=max(turn, end), end=self.total)


def draw(config):
    scene = Scene(config)
    styles = {
        "wordclones": scene.wordclones,
        "coverswitch": scene.coverswitch,
        "threebeats": scene.threebeats,
        "wavecut": scene.wavecut,
        "splitreveal": scene.splitreveal,
    }
    styles[scene.reel["style"]]()
    return scene.parts, "\n".join(scene.moves)
