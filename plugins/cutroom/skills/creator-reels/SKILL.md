---
name: creator-reels
description: Apply Word Clones, Cover Switch, Three Beats, Wave Cut or Split Reveal to a creator's own vertical footage. Use when someone asks for one of the five looks or a clear description of its signature effect.
---

# Creator reels

Use the speaker, words, objects, audio and brand of this project. The example names describe an editing move. Never bring a demo creator, voice, sponsor or asset into the edit. Keep the project's review process. Offer the five names and a short description when asked. A cleanup request, a list of tips or the word “viral” on its own is insufficient to pick a look.

## Applying a look

With Autocut, call `get_edit`, choose the kept lines and set `change_edit.style` to one ID below. Supply `emphasis` in spoken order from the kept transcript. Only Three Beats supports full short phrases as visible labels. For the other looks use individual words, since the first word of a phrase becomes the title. A repeated cue matches its first occurrence following the previous match. A missing cue uses a nearby word. Check spelling, avoid filler and respect caption settings. Use the normal render and revision flow. These styles draw their own graphics. Skip a second hook and redundant effects. Setting a regular template removes the treatment. Keep account defaults intact.

With a project editor, use the same timing rules on the cut transcript in the project's usual storyboard. When the video already uses Autocut, the command is `"$PY" -m cutroom.autocut set . '{"style":"wordclones","captions":{"emphasis":["large","copies"]}}'` in the video folder. Substitute the actual cues. The look is a starting point. `"$PY" -m cutroom.autocut scene .` writes it out as `edit/scene.html`, timed to this cut, and from then on that file is what renders: edit it to fit the video as `scene/SKILL.md` shows. For a composition outside Autocut, recreate the layers below on the project's own timeline.

Each look also takes one more emphasis word after its own cues, for its second move: Word Clones numbers the three people, Cover Switch returns to the warm cover, Wave Cut opens the panel, Split Reveal ends on a spotlight.

## Word Clones · wordclones

“Put the big word behind me, then bring in two copies.” Choose one short, strong noun or adjective and the later multiplication or reaction cue. Use a steady centered take with space on both sides. Stack the original shot, oversized marker-colored type, two offset masked copies, the centered masked speaker and captions. Grow the word on the first cue. Overshoot and clear it before sliding in both copies 190 ms apart. Keep the center mouth and mic unobscured. Retreat to one person for the button. Use upper-frame type alone if the mask is unavailable and disclose the missing copies.

## Cover Switch · coverswitch

“Make this a magazine cover, then a thriller.” Pick the masthead and a later word that turns the mood. Warm the same shot, add a thin inset cream frame, a serif masthead behind the subject and a small barcode. On the change of tone remove the frame, darken, desaturate and letterbox the shot. Place a red title below the face. Return to the warm cover for the reaction. Never assume a name from a face. Prefer a short spoken subject as the headline. Without a mask, keep the headline above the eyes.

## Three Beats · threebeats

“Cross out the old advice and count through my three fixes.” Choose a premise of one to four words, then three very short action phrases. For example, use “more gear”, “move closer”, “face daylight”, “lock exposure” only if those words occur in that order. Strike the premise on cream paper, replace it with one numbered marker at a time, then clear everything for the punchline. Leave breathing room. If there are fewer than three distinct points, suggest a simpler treatment and never invent steps.

## Wave Cut · wavecut

“Show me the gap you actually removed.” Keep the two lines meeting at a quiet cut. The renderer examines the source audio around real segment boundaries, plots RMS in 20 ms bins, and closes a highlighted gap at the output join. The label reports the removed source interval. Do not label a retake as silence. A waveform without a delta is illustrative of the audio only. Missing audio cannot support a waveform. Mention a fallback when it happens.

## Split Reveal · splitreveal

“Show the same take twice, with the styled version below.” Use one spoken object or concept as the reveal. The top and bottom share time zero. Play audio from the base once. Frame the eyes in the upper panel and retain the reveal in the lower crop. Grade the lower half, punch in on the noun and float its title near the bottom. Keep captions near the seam. The upper panel is the same edited timeline with a lighter treatment. Never call it untouched raw footage.

## Checks

The full effect requires HTML rendering and a vertical 1080 × 1920 output. The native device plan and Pillow can carry the cut and captions only. Explain any reduced result. Re-anchor cues if a revision removes one. Keep a readable face, one audio track, clean captions and a clear final line. A time measurement must come from the current edit. Do not promise a view count or engagement result.
