---
name: scene
description: Write or change edit/scene.html, the HTML drawn around the speaker in an Autocut video (type behind the head, copies of the person, split screens, panels, grades). Use for the creator reel looks and any designed edit the templates and effects cannot do.
---

# The scene

`edit/scene.html` is one HTML fragment: elements first, then one `<script>`. It is placed in the 1080 × 1920 page that HyperFrames renders, over the cut footage. No `<html>`, `<head>` or `<template>`.

```html
<layer id="copy" of="person"></layer>
<div id="big" style="position:absolute;left:0;width:100%;top:120px;z-index:2;text-align:center;font-family:Display;font-weight:900;font-size:380px;color:#fff36a">COFFEE</div>

<script>
const big = at("coffee");
const gone = at("instead", big);
tl.set("#big", { opacity: 0, scale: 0.3 }, 0);
tl.to("#big", { opacity: 1, scale: 1, duration: 0.3, ease: "back.out(1.6)" }, big);
tl.to("#big", { opacity: 0, y: -200, duration: 0.2 }, gone - 0.2);
tl.set("#copy-zoom", { opacity: 0 }, 0);
</script>
```

## What you have

- `at("words", after)`: the second those words are said in the cut. Always time to words, never to typed-in seconds, so the scene survives a re-cut. `after` finds a later repeat. The words must be in the cut exactly as spoken.
- `tl`: the page's paused GSAP timeline. `total`: the length of the video.
- `<layer id="x" of="person">`: another copy of the cut-out speaker, in sync. `of="video"`: another copy of the whole shot. Animate `#x-zoom` for position, scale, grade and masks, and `#x` for what part of the shot it frames. A layer sits at z-index 2 unless you give `z="3"`.
- `#footage-zoom` is the shot, `#person-zoom` the cut-out speaker in front of it, `#captions` the captions. Grade the shot and the cut-out together or the edges show.
- Depth: `z-index:2` is behind the speaker, `3` in front of them, captions are at 4.
- Fonts: `Display` (heavy sans, use `font-weight` 400 to 900), `Instrument` (italic serif, one weight), `Mono`. Images go in `edit/graphics/assets/` and are used as `assets/<file>`.

## Rules the renderer needs

- Only `tl`. No CSS transitions or animations, timers, `Date.now()` or `Math.random()`.
- Set the starting state of everything at 0. Nothing may show before its cue.
- Give every element its own id. Never set `transform` in CSS on something GSAP moves.
- The sound is already there. Never add audio or play media.

## What good looks like

- One idea per video, landing on a word. Four to seven visible moments in 15 seconds, with plain stretches between them.
- A title longer than about 10 letters goes on two lines, so it stays big without reaching the sides.
- Big means big: a hero word spans 900 to 1000 px, and is never smaller than the captions.
- The face stays clear. Eyes, mouth and what they hold are never covered. Put cards at chest height and numbers beside the face.
- Entrances take 0.15 to 0.35 s, with a small overshoot. Exits are faster. Nothing drifts for no reason.
- Text never crosses text. If a title or card needs the caption's space, hide the captions for exactly that time: `tl.set("#captions", { opacity: 0 }, a)` and back to 1 after.
- Only write words they actually said, and numbers that are measured. Never invent a name, brand or claim.
- Keep 60 px clear at the sides, 110 px at the top and 320 px at the bottom, where phones draw their buttons.

## Looking

Call `see_frames` with up to 12 times: for each cue, 0.1 s after it, the middle of its hold and just after it leaves. In each still ask: is the face clear, does any text overlap or run off the frame, is the big thing big enough, does the cut-out have holes, is something showing that should have gone? Fix the worst thing first and look at those moments again.

A mic, cup or hand the cut-out missed shows as a hole when something passes behind it. Bring it back with `<layer id="held" of="video">` and a soft radial `maskImage` over that spot, shown for as long as the thing behind is.
