# What the reference channels do, and what this module takes from each

Inputs to this analysis: English captions of 8 recent videos from the five channels, measured
with a script (words per minute, sentence length, numbers per minute, how the first 75 seconds
are built); contact sheets of each channel's recent thumbnails; frames from their videos; and
published interviews and write-ups about how they work (linked at the end). YouTube rate-limited
caption downloads after eight videos, so the numbers are indicative, not a corpus study.

## Measurements

| Channel | Pace (wpm) | Avg sentence | Numbers / min | Cold open |
|---|---|---|---|---|
| Wendover Productions | ~182 | ~21 words | ~3.8 | Paradox: "X should not work, yet it does" |
| RealLifeLore | ~173 | ~30 words | not measured | Superlative + place: "the most ... in the world is ..." |
| CaspianReport | 133–141 | 15–16 words | moderate | Thesis: dated event, then "So, how did ...?" |
| PolyMatter | 134–142 | not measured | ~3.4 | Anecdote that turns, dry aside |
| Vox | not measured (no captions fetched) | – | – | From frames: a document, headline or chart, then the question |

## Per channel

**CaspianReport**: the best *structure* of the five. Thesis cold open, then one central
question asked plainly, then: how the system works, the dated chain of events, each actor's
logic ("From Tehran's perspective ..."), a counter-comparison, the structural insight, an outlook
and an aphoristic closing line before the sign-off. Visuals are deliberately simple: muted maps,
red highlights, timelines with red date tags, a coordinate HUD on the map edge.
*Taken:* the script spine (`prompts/_style.md`), actor-by-actor fairness, the `dossier` theme
(dark muted map, HUD ruler, chapter tag, red accent).

**RealLifeLore**: the map *is* the video. Hypsometric terrain, the subject country in red,
fat curved white arrows, distances and rings, labels in condensed caps; thumbnails are terrain +
red highlight + curved arrow + black caps boxes with one red/yellow keyword. Narration walks the
eye across the map in order. Reportedly built with After Effects map plugins (GEOlayers).
*Taken:* the `atlas` theme (shaded relief from Natural Earth × ETOPO1 colour, teal shelves),
camera flights on a globe, progressive fat arrows, rings, measured distances, the caption box,
and the thumbnail generator.

**Wendover Productions**: the clearest explanation of *systems* (logistics, aviation,
infrastructure): every claim is turned into "here is how the machine works", numbers are always
given a comparison, cold opens are paradoxes. Visuals are clean terrain maps, routes, simple
charts and caps boxes.
*Taken:* paradox hooks, "number + comparison" rule, routes with moving ships/planes, a
4–7 s shot cadence.

**PolyMatter**: a one-person animated essay (the creator teaches the method in a Skillshare class):
flat saturated blue world, black boxes, bold charts, kinetic text, dry humour once or twice per
section.
*Taken:* the `flat` theme, kinetic text revealed word by word with the voice, ranked bar charts,
compare cards, a licence for one dry aside per chapter.

**Vox**: explainers built in After Effects with a "2.5D" look: archival documents, highlighted
quotes, news headlines stacked as paper cards, annotated line charts, cream paper texture. Their
team describes explaining news with documents and data rather than anchors.
*Taken:* the `paper` theme, quote cards with a highlighter sweep, headline stacks (real
headlines of the cited sources), annotated line charts, grain.

## Rules the module enforces because of this

1. The picture changes every 3–7 s; no shot over `MAX_SHOT_SECONDS` without a camera move.
2. Visuals are cued to the words that mention them (word-level TTS timestamps).
3. Geography goes on a map; numbers go on screen; quotes are verbatim; charts use only researched data.
4. Every chapter starts with a chapter card; the cold open ends on the central question.
5. One accent colour for the subject, palette colours for others, white borders, black caption boxes.

## Sources about how these channels work

- Storybench on Vox's video team: https://www.storybench.org/?p=12232, https://www.storybench.org/?p=21229, https://www.storybench.org/?p=22821
- Nieman Lab on Vox explainers: https://www.niemanlab.org/?p=124626
- Fast Company, "Vox's Netflix ambitions are just the beginning": https://www.fastcompany.com/40575395/voxs-netflix-ambitions-are-just-the-beginning
- Digiday on Vox's YouTube growth and on explainer video: https://digiday.com/media/vox-com-tripled-youtube-viewership-one-year, https://digiday.com/media/publishers-flocking-explainer-videos/
- Kapwing, how to make videos like Vox: https://kapwing.com/resources/how-to-make-informational-videos-like-vox
- PolyMatter's Skillshare class on making animated YouTube videos: https://www.skillshare.com/en/classes/make-animated-youtube-videos/1143408374
- CaspianReport and RealLifeLore Q&A archives: https://rosetta.to/u/caspianreport, https://rosetta.to/u/reallifelore/2016
