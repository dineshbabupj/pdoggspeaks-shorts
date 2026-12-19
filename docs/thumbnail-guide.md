# Thumbnail guide (long-form reference — not part of the Shorts pipeline)

**Scope.** This is a manual reference for long-form YouTube videos only. The
automated Shorts pipeline **does not generate or upload custom thumbnails**:
Shorts auto-play in the feed, so the thumbnail is not the click surface (the
hook in the first 1–3 s and swipe-away rate are; see **Shorts: why no custom
thumbnails** below). Long-video thumbnail support is optional and **off by
default**; if it is ever added it must go through the same glossary/spelling
gate as every other text field (section 6).

Adapted from the MIT-licensed `AgriciDaniel/claude-youtube` skill:
`references/thumbnail-ctr-guide.md` and the `/youtube thumbnail` brief/A-B
sub-skill (`sub-skills/thumbnail.md`). Credits and licence details are in
[`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md).

---

## 1. Shorts: why no custom thumbnails

Per `shorts-playbook.md` (from the same skill) and YouTube's Shorts surface:

- Shorts auto-play in the feed; **thumbnails are irrelevant in feed**. The
  viewer decides from the first 1–3 s of video, captions and the title.
- YouTube Studio A/B thumbnail testing is **not available for Shorts** (or
  kids content).
- The Shorts click surface is the **on-screen hook overlay + spoken hook +
  title** — those are what this repo gates (`hookscore.py`, `title.py`,
  `terms.py`). Shorts titles front-load the search phrase in the first ~40
  characters; 3–5 hashtags.
- Do not add a thumbnail generation step to `shorts_auto/pipeline.py`. If the
  owner ever wants custom thumbnails for long-form uploads, it should be a
  separate opt-in path, default off, with the checks below.

---

## 2. Hard specifications (long-form)

| Property | Requirement |
|---|---|
| Minimum resolution | 1280×720 |
| Recommended resolution | **1920×1080** (sharp on TV/CTV and large screens) |
| Aspect ratio | 16:9 |
| File formats | JPG, PNG, GIF, BMP |
| Max file size | 2 MB |
| Text overlay | **Max 3 words** in the brief (ideally 1–2); never more than 5, and hard-reject > 3 in a brief |
| Colour palette | 2–3 primary colours, specified as **exact hex codes** |
| Negative space | 30–40% of the thumbnail area |
| Focal points | One clear focal point; viewer must "get it" in under 1 second |
| Mobile legibility | Readable at **168×94 px** feed size (70%+ of views are mobile) |
| Faces | If a face is used: strong, authentic emotion (neutral faces underperform; faces can add ~20–30% CTR) |
| Title pairing | **Never duplicate text** between thumbnail and title |

---

## 3. Information split rule

- **Thumbnail** = visual + emotional hook (the question the video answers).
- **Title** = keyword + promise (searchable and clickable).
- Each surface must contribute **new** information; if the thumbnail text
  repeats words already in the title, one of the two persuasion surfaces is
  wasted.
- **Title–thumbnail synergy check** (all five must pass before publishing):

| Rule | Check |
|---|---|
| Information split | Thumbnail adds something the title does not say |
| Emotional alignment | Thumbnail emotion matches the title's tone |
| Curiosity amplification | Together they create more curiosity than either alone |
| Text overlap | No thumbnail word duplicates the title's hook words |
| Mobile readability | Both title (front-loaded in first ~45 chars) and thumbnail pass the 168×94 px test |

---

## 4. Thumbnail brief template (for a designer or future tool)

Every primary brief must be specific enough for a designer to execute with no
follow-up questions and must use spatial language (e.g. "subject occupies the
right third, 3 px white stroke on text"):

1. **Title–thumbnail analysis** — chosen title; what the title already
   communicates; what the thumbnail must add; one-line information split.
2. **Focal point** — primary subject (face, object, result), position (rule of
   thirds), size (share of frame), and what the eye hits first.
3. **Expression / emotion** (if face-based) — exact emotion (e.g. "genuine
   disbelief, raised eyebrows, open mouth"), eye direction, and what to avoid
   (no fake surprise, no neutral smile).
4. **Text overlay** — 1–3 words (hard max 3), bold sans-serif, high-contrast
   pairing with an outline/stroke, placed so it never covers the face/focal
   point, legible at 168×94 px.
5. **Colour palette** — primary, secondary and contrast colours as **hex
   codes** with roles and a one-line reason they fit the niche/emotion.
6. **Composition** — layout grid, where the 30–40% negative space sits,
   foreground/background depth, and the visual flow from entry to exit point.
7. **Mobile legibility check** — what survives at 168×94 px; what is removed
   because it becomes noise; text-size minimum.
8. **DO NOT include** — at least three specific elements to avoid and why
   (e.g. clutter, duplicate title words, misleading imagery, fake expression).
9. **Title + thumbnail synergy verdict** — the five-rule table above; fix any
   FAIL before publishing.

### Three A/B variants

Create exactly three variants (A/B/C). Each variant changes **one** meaningful
variable from the primary concept (colour, text, expression or composition —
not several at once), states the hypothesis, target segment (new viewers,
returning, search, browse) and predicted CTR direction.

**A/B protocol notes**

- Desktop YouTube Studio only, up to 3 thumbnails, not available for Shorts or
  kids content; results take up to ~2 weeks.
- Optimisation metric is **watch time share**, not just CTR — a lower-CTR
  thumbnail can win if it attracts viewers who watch longer.
- A 0.5% CTR difference can be meaningful on high-impression videos; do not
  dismiss small margins or judge from a tiny sample.
- CTR naturally declines as reach expands; sustained **4–8%** across broader
  audiences is a healthy benchmark (niche reference: gaming ~8.5%, health ~8%,
  tech ~7.5%, beauty ~6.5%, entertainment ~6%, finance ~5.5%, education ~4.5%).

---

## 5. Title rules that pair with thumbnails (long-form)

- Front-load the hook in the first **45 characters**; keep titles under ~50
  characters where possible and obey YouTube's 100-character hard limit.
- High-CTR formulas from the guide:
  - Dense value + time compression ("30 Years of Investing in 30 Minutes")
  - System / framework ("The Blueprint for Building a $1M Channel")
  - Searchable + clickable hybrid ("[Keyword]: [Benefit/Curiosity Hook]")
  - Contradiction + promise ("Why Working Less Made Me More Productive")
  - "How I + Specific Result + Timeframe"
  - Bracketed context ("Complete Guide to YouTube SEO [2025 Update]")
- Search-intent traffic wants keyword-heavy, direct titles; browse traffic
  wants curiosity-driven, emotional titles.
- The first ~5 seconds of video are an extension of the thumbnail on auto-play
  surfaces: the thumbnail should create a question the opening answers.
- **No clickbait/misleading claims**: YouTube's AI compares thumbnail/title
  claims against the actual video content (suppression/clickbait penalties).
  Suppression triggers also include nudity, graphic violence, hate speech,
  vulgar text, child-safety violations and pornographic thumbnails (immediate
  channel termination).

---

## 6. Accuracy rule (if long-video thumbnails are ever automated)

Any thumbnail text added to this repo in future must:

- Be processed through `shorts_auto/terms.py` — NFC Tamil Unicode, the
  channel's `channels/terms/<channel>.yaml` glossary (wrong/misspelled names
  rejected or auto-corrected), and `terms.caption_size_issues` / a 3-word cap.
- Pass deterministic Unicode checks (no wrong script, no mixed-script tokens,
  no replacement/control characters).
- Never invent names or numbers; only use names present in the channel
  glossary and claims supported by the video.

The current automated pipeline does not take this path for Shorts; custom
thumbnails remain off by default.
