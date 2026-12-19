# Edit styles (visual templates)

A **style** controls the look of a rendered Short independently of its hook
format (`hook_card`, `stat_card`, `question_hook`, `commentary_intro`):

- caption font, size, colours, outline and position
- optional top headline strip
- framing bars / accent lines
- zoom / punch-in plan and shot lengths
- arrow, sticker and pull-quote overlays
- shot transition (hard cut, dip to black, white flash)
- audio normalisation (integrated loudness, true peak, LRA)

Every style keeps the same delivery contract: **1080×1920**, **30–60 s**,
`libx264` / `yuv420p` / 30 fps, `aac` 160 kbps 48 kHz stereo, **−14 LUFS**
integrated, true peak **−1.5 dBFS**, and must pass the same QC gate in
`shorts_auto/probe.py`. A Short shorter than 30 s or longer than 60 s is never
uploaded: the run skips it with a clear warning in the log and dashboard.

`news_clean` is the default. It reproduces the previous look and FFmpeg filter
graph exactly, so existing channels keep their output until the owner enables a
different style.

> The newer styles are **look-alikes built from generic editing grammar**
> (loud captions, arrow, top headline strip, quick cuts). No third-party
> channel's logos, watermarks, footage, music or templates are copied or
> downloaded.

---

## 1. Included styles

| Style key | Label | Layout | Look |
|---|---|---|---|
| `news_clean` | News clean (default) | channel layout (`blur_frame` or `cover`) | Unchanged look: karaoke captions in channel accent, 3–5 s punch-in zooms, hard cuts, no extra overlays. |
| `behindwoods_quote` | Behindwoods-style quote | `cover` (vertical crop) | Big bold yellow/white Tamil lower-third captions (sizes 86/82), pull-quote card at the top for the first ~3.4 s, red arrow pointing at the speaker, quicker punch-in zooms (2.8–3.6 s shots), short dip-to-black transitions. |
| `gallata_headline` | Gallata-style headline | `blur_frame` | Bold dark Tamil headline on a yellow strip at the top, black 120 px framing bars with yellow accent lines, sparkle + lightning vector stickers alternating left/right every shot, fast cuts (2.0–2.8 s shots) with white-flash transitions. |
| `podcast_highlight` | Podcast highlight | channel layout | Cyan topic chip at the top, bold white/cyan captions (74/80), thin cyan bottom bar, slow punch-ins (3.8–5.0 s shots), hard cuts. |

### What each style changes

| Style | Caption font | Caption colours | Headline strip | Framing bars | Zoom / shots | Transition | Overlays | Audio |
|---|---|---|---|---|---|---|---|---|
| `news_clean` | Channel default (`caption_font_*`) | Channel accent + white | off | none | `[1.0, 1.09, 1.04, 1.11, …]`, 3.0–5.0 s | cut | none | −14 LUFS / −1.5 dBTP / LRA 11 |
| `behindwoods_quote` | Bundled `Noto Sans Tamil` Bold (Indic) | Yellow `&H0000E6FF` + white, dark outline 8 | off | none | `[1.0, 1.14, 1.06, 1.18, 1.03, 1.11]`, 2.8–3.6 s | dip to black, 0.14 s | pull-quote card, red vector arrow | −14 LUFS / −1.5 dBTP / LRA 11 |
| `gallata_headline` | Bundled `Noto Sans Tamil` Bold (Indic) | Yellow `&H0000EBFF` + white, outline 8 | yellow box `0xFFD400`, size 64, y=155 | top/bottom 120 px black + 8 px accent line | `[1.0, 1.10, 1.16, 1.04, 1.12, 1.02]`, 2.0–2.8 s | white flash, 0.12 s | sparkle + bolt stickers per shot | −14 LUFS / −1.5 dBTP / LRA 11 |
| `podcast_highlight` | Bundled `Noto Sans Tamil` Bold (Indic) | Cyan `&H00FFE500` + white, outline 7 | cyan box `0x00E5FF`, size 50, y=120 | 8 px cyan bottom bar | `[1.0, 1.05, 1.0, 1.08, 1.02]`, 3.8–5.0 s | cut | none | −14 LUFS / −1.5 dBTP / LRA 11 |

Caption sizes are written as `font_size_cover / font_size_panel` (cover layout
uses the vertical-crop size; `blur_frame` uses the panel size). Colours are ASS
`&HAABBGGRR` or raw `0xRRGGBB`; the channel accent is still used for framing
bars, boxes and stickers' companion accents.

Each style also carries an on-screen hook caption-size budget
(`caption.max_chars` / `caption.max_words`): **news_clean 24 chars / 4 words**,
**behindwoods_quote 18 chars / 3 words**, `gallata_headline` 20 / 4,
`podcast_highlight` 24 / 4. The hook writer is told the limit, prefers a fitting
on-screen hook, and any overflow is reported as a warning before upload
(see `shorts_auto/terms.py::caption_size_issues`).

Styles are defined in [`shorts_auto/styles/__init__.py`](../shorts_auto/styles/__init__.py)
(`STYLE_SPECS`, `plan_shots_for_style`, `resolve_style`,
`validate_style_config`). Overlay ASS is built by `build_extras_ass` in
[`shorts_auto/ass.py`](../shorts_auto/ass.py): the pull-quote card, arrow,
headline strip and stickers are ASS vector drawings (`\p1`) or styled text, so
no image/emoji font is required and there are no third-party assets.

---

## 2. Choosing a style per channel (rotation)

Each channel YAML has an optional `styles` block, and `config.yaml` carries the
defaults under `channel_defaults.styles`:

```yaml
# channels/savukku.yaml (current — owner-approved two-style rotation)
styles:
  enabled: true
  default: news_clean
  slot_rotation:              # local HH:MM publish slot -> style (12:00 / 19:00 IST)
    "12:00": news_clean
    "19:00": behindwoods_quote
  weights:                    # both enabled styles, 50/50 fallback when no slot matches
    news_clean: 0.5
    behindwoods_quote: 0.5
```

```yaml
# channels/pdoggspeaks.yaml (current — same two-style rotation)
styles:
  enabled: true
  default: news_clean
  slot_rotation:
    "12:00": news_clean
    "19:00": behindwoods_quote
  weights:
    news_clean: 0.5
    behindwoods_quote: 0.5
```

Only `news_clean` and `behindwoods_quote` are enabled for these two channels;
`gallata_headline` and `podcast_highlight` stay in the library but are **off**
(not in `slot_rotation` or `weights`) and can only be previewed with an explicit
`--style` override. Both channels have `limits.min_duration_sec: 30` and
`limits.max_duration_sec: 60`.

How a style is resolved (`shorts_auto.styles.resolve_style`), in order:

1. **CLI `--style <name>`** — always wins.
2. **`styles.enabled: false`** (for a channel that wants a fixed look) — the
   channel's `styles.default` is used for every clip.
3. **`slot_rotation`** when enabled — the style mapped to the publish slot's
   local `HH:MM` (in the channel's `schedule.timezone`, e.g. 12:00 IST or
   19:00 IST). So the 12:00 slot renders `news_clean` and the 19:00 slot renders
   `behindwoods_quote` on both channels.
4. **`weights`** when enabled and no slot matches — deterministic weighted pick
   seeded by `channel:local-date-time`, so the same slot always resolves to the
   same style.
5. Fallback: `styles.default`.

Publish slot selection already happens in `Pipeline._make_clip` **before**
rendering, so the style is chosen for the actual slot the Short will occupy,
then passed to `render_short`.

> **Live rotation is enabled** for both channels (`savukku` and `pdoggspeaks`)
> with the owner-approved `news_clean` (12:00) / `behindwoods_quote` (19:00)
> schedule; the 30–45 s demo renders for both styles are listed in section 5.
> Changing the schedule only needs a channel YAML edit plus `check-config`.

`config.py` validates every channel's `styles` block (`validate_style_config`):
unknown style names, malformed `HH:MM` slot keys, non-numeric or non-positive
weights are config errors.

---

## 3. CLI, persistence and dashboard

```bash
# Force one style for a single dry run (does not change channel config)
python -m shorts_auto run --dry-run --channel pdoggspeaks --style gallata_headline

# Force one style for a single channel / all channels
python -m shorts_auto run --channel savukku --style behindwoods_quote

# Unknown style -> exit code 2 before anything runs
python -m shorts_auto run --style unknown
```

A run picks the style once per clip and persists it everywhere:

| Place | Field |
|---|---|
| Renderer call | `render_short(..., style=...)` and returned `style` |
| SQLite `clips` table | `style TEXT` (legacy DBs are migrated by `_migrate()`; old rows default to `news_clean`) |
| Clip metadata JSON (`full_meta`) | `render.style` |
| Sidecar `<clip>.json` | `style` |
| Pipeline result / logs | clip `style`; dry-run log line `[dry-run] <format> [<style>] | ...` |
| Dashboard data (`docs/data.json`) | `recent[].style` / `style_label`, `planned_today[].style`, channel `styles` summary |
| Dashboard UI (`docs/index.html`) | Style column pill on recent Shorts, style on planned clips and run pills, channel facts show default + rotation state |

`python -m shorts_auto list-channels` prints each channel's `style=<default>`
and whether rotation is enabled (`+rotation` plus the slot map when present).

---

## 4. Bundled Tamil font and safe fallback

- **Font:** `shorts_auto/styles/fonts/NotoSansTamil-Bold.ttf`
  (Noto Sans Tamil Bold, family name `Noto Sans Tamil`; 77 KB).
- **Licence:** SIL Open Font License 1.1 — full text in
  [`shorts_auto/styles/fonts/OFL.txt`](../shorts_auto/styles/fonts/OFL.txt);
  see also [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md).
- **Why bundled:** the cloud machine/CI images don't ship a Tamil bold weight;
  bundling the font keeps the bold Tamil look identical everywhere without a
  system install.
- **How it is applied:** for styles that request `bundled_tamil`
  (`behindwoods_quote`, `gallata_headline`, `podcast_highlight`),
  `styles.prepare_fonts(style, work_dir)` copies the `.ttf` into
  `<work_dir>/fonts/`, and the FFmpeg `ass` filter gets `fontsdir=fonts`
  (`ass=filename=captions.ass:fontsdir=fonts`). `build_captions_ass` /
  `build_extras_ass` use family `Noto Sans Tamil` for the caption/headline/pull
  quote styles.
- **Safe fallback:** if the bundled file is missing or empty, or the clip's
  language is not Indic (`styles.INDIC_LANGUAGES`), `styles.font_for_style`
  returns the existing config font (`caption_font_tamil` / `caption_font_latin`,
  default `Noto Sans Tamil` / `DejaVu Sans`), and `fontsdir` is omitted. Nothing
  crashes; captions still render with the old font.
- `news_clean` never uses the bundled font and its ASS output/filter graph is
  byte-for-byte unchanged.

---

## 5. Demos

`scripts/make_demo.py` renders one real **30–45 s** demo Short per style through
the real pipeline (real source section, exact-quote/sentence-boundary moment gate,
hook panel + title lint, glossary + proofread gate, FFmpeg, karaoke captions, QC
gate, loudness check). The demo moment is sentences 12–17 of the caption fixture
(`43.66–76.05 s`, **32.39 s**) and its exact verbatim quote; the cached 32.7 s
section starts at `43.6 s` in the source video. `--style` overrides the throw-away
project's style only; the repo's live config is untouched. Both live styles
(`news_clean` and `behindwoods_quote`, the only two enabled for the two channels)
were regenerated on this build:

```bash
# on the cloud machine (repo at /data/shorts/repo)
for s in news_clean behindwoods_quote; do
  /data/shorts/venv/bin/python scripts/make_demo.py \
    --style "$s" --out "output/demo/styles/$s"
done
```

Each output folder contains `demo_short.mp4`, `demo_<style>.mp4`,
`demo_short.json`, `report.txt` and `project/`. The sidecar records `"style"`,
`render.style`, the format, publish slot, `clip` (`start_sec`/`end_sec`/`length_sec`/`quote`),
`corrected_text`, `proofread_changes`, `hook_score`, `title_gate`, `warnings` and
`metadata_issues`.

| Style | Demo clip (cloud machine, `/data/shorts/repo/`) | Local copy (git-ignored `output/`) |
|---|---|---|
| `news_clean` | `output/demo/styles/news_clean/demo_news_clean.mp4` | `output/demo/styles/news_clean/demo_news_clean.mp4` |
| `behindwoods_quote` | `output/demo/styles/behindwoods_quote/demo_behindwoods_quote.mp4` | `output/demo/styles/behindwoods_quote/demo_behindwoods_quote.mp4` |

`gallata_headline` and `podcast_highlight` remain in the library but are **off**
for both channels; preview one only with an explicit override
(`python scripts/make_demo.py --style gallata_headline --out output/demo/styles/gallata_headline`).

Each render's `report.txt` lists the ffprobe summary (1080×1920, 30 fps,
h264/yuv420p + aac 48 kHz stereo, 32.40 s), EBU R128 loudness (**−14.50 LUFS**
integrated, true peak **−1.40 dBFS** for both live-style demos), all 10 passing QC
rows (including `duration_min` 30.0 s and `duration_max` 60.0 s), the exact
transcript quote, the hook panel verdict and the corrected text for
`spoken_hook`, `on_screen_hook`, `commentary`, `title` and `description`.

---

## 6. Tests

`tests/test_styles.py` covers:

- registry, spec fields, `copy_spec`, layout resolution, unknown style errors
- `plan_shots_for_style` (default unchanged; shorter shots for `behindwoods_quote`
  / `gallata_headline`; shots cover the full clip)
- rotation: disabled → default, slot rotation by local publish time, deterministic
  weights covering both styles, fallback, `--style` override precedence
- config validation issues and committed channel config (`styles.enabled: true`,
  12:00 `news_clean` / 19:00 `behindwoods_quote`, 0.5/0.5 weights, 30–60 s limits
  for `savukku` and `pdoggspeaks`)
- ASS builders: `news_clean` identical to legacy output, yellow Tamil captions,
  fallback font when the bundled file is missing, pull-quote + arrow, headline
  strip + stickers, podcast cyan strip, styled hook overlay
- FFmpeg command builder: `news_clean` graph identical with/without explicit
  style; dip-to-black/fade, white flash, framing drawboxes, `fontsdir=fonts`,
  audio normalisation read from the style spec
- real FFmpeg renders for `behindwoods_quote` (bundled font copied, no hook
  overlay, pull-quote/arrow present, QC pass) and `gallata_headline`
- pipeline: `--style` reaches the renderer, DB `clips.style`, meta
  `render.style`, sidecar, dashboard recent/planned; disabled vs enabled slot
  rotation across 12:00/19:00 IST
- dashboard legacy rows (`style` column null → meta or `news_clean`)
- CLI: `run --style` forwards override; unknown style exits 2 before running

`tests/test_accuracy.py` covers the accuracy upgrade:

- **Glossary / names:** `channels/terms/<channel>.yaml` loading for both channels;
  `அம்பலராஜ் → அமல்ராஜ்` and `Ambalaraj/Amalaraj → Amalraj`; fuzzy misspelling
  (e.g. `Amalraaj`) flagged; English-channel misheard names; NFC normalisation
  (`ஒ` + `ௗ` → `ஔ`); mixed-script and unexpected-script rejection (Tamil in an
  English channel, Devanagari in a Tamil channel, U+FFFD, invisible/control chars)
- **Caption size:** per-style budgets (`news_clean` 24 chars / 4 words,
  `behindwoods_quote` 18 / 3) — overlays over budget are flagged as warnings, not
  silently dropped
- **Proofread gate:** `terms.proofread_fields` deterministic glossary/Unicode
  baseline + LLM overrides + change list; garbled LLM output falls back safely;
  `preupload_gate` checks spoken hook, on-screen hook, commentary, title,
  description, tags, pinned comment, title options; wrong/mixed names or scripts
  in title/description/tags block upload
- **Exact quote + 30–60 s + sentence boundaries:** `normalise_moments` rejects
  `< 30 s`, `> 60 s`, non-exact quotes, quotes starting/ending mid-sentence, and
  declared times that do not match the quote's word timecodes; accepts complete
  sentence spans and records `sentence_start`/`sentence_end`
- **Prompt rules:** moment prompt sends the full timestamped transcript, exact
  quote requirement, sentence/topic boundaries, 30–60 s limits and the glossary;
  hook prompt sends ±60 s transcript context, the glossary and the style's
  caption-size limit
- **Skills:** dead-air filler-only detection; hook panel bands (STRONG ≥ 72,
  WORKABLE ≥ 55, WEAK < 55), hook gate rejecting weak/empty spoken hooks;
  `title.py` lint gate (60-char desktop, 40-char mobile, 100 hard, duplicate
  overlay words); `hook_pack_from_raw` picks the highest-scoring spoken hook and
  a fitting, different on-screen overlay
- **Pipeline end-to-end:** dry run logs style / clip start–end / length /
  corrected text and publishes nothing (only a `dry_run` row); short or over-long
  candidate moments and delivered duration outside 30–60 s block upload with
  warnings; misheard names auto-corrected by proofread before TTS/metadata/DB;
  unresolved wrong name or weak hook regenerates once then blocks upload with a
  warning and dashboard run error.

---

## 7. Accuracy & open-source skills in the pipeline

Every run, for both channels, now enforces:

1. **30–60 s only.** `limits.min_duration_sec: 30` / `max_duration_sec: 60` in
   both channel YAMLs; a moment shorter than 30 s or longer than 60 s is rejected
   before any LLM/TTS/render work, the rendered file must also be 30–60 s, and a
   skipped run shows the warning in the log and dashboard. If the source transcript
   cannot supply a 30 s span, the run is skipped with a warning.
2. **Exact quote, sentence-boundary clipping.** The moment prompt sends the **full**
   timestamped transcript and the channel glossary; the LLM returns an exact
   `quote` substring plus start/end. Code matches the quote against the transcript
   and contiguous word timecodes, rejects mid-sentence / mid-word starts and ends
   (never cutting by time, loudness, motion or still seconds), rejects filler-only
   starts, and derives the cut from the first/last quoted word. No usable
   transcript → run skipped with a warning.
3. **Name & spelling glossary.** `channels/terms/savukku.yaml` and
   `channels/terms/pdoggspeaks.yaml` hold canonical Tamil/English names, aliases
   and misheard forms. The glossary is sent to every LLM prompt (moment, hook,
   metadata, proofread). A proofread LLM pass checks Tamil and English spelling,
   grammar and sandhi and returns corrected text + a change list without altering
   meaning; deterministic NFC + glossary correction runs as a baseline. Every
   person name in the output is checked against the glossary; unresolved wrong
   names regenerate once, then the upload is blocked with a warning.
4. **Caption size.** On-screen hook overlays are checked against the style's
   caption budget (section 2) and overflow is reported as a warning.
5. **Open-source skill gates.** `shorts_auto/skills/` bundles MIT-licensed helpers
   from `Jakeschincariol/youtube-agent-skill`: `deadair.py` (never start on
   filler-only speech), `hookscore.py` (five-property hook panel run on every
   spoken hook; low-scoring hooks rejected and regenerated once), `title.py` (run
   on every title, title option and the on-screen hook pairing). The topic /
   sentence-boundary cut idea from `op7418/Youtube-clipper-skill` (part 2) is
   adopted in `analyse.py`; prompt rules from `AgriciDaniel/claude-youtube`
   (`shorts-playbook.md`, `seo-playbook.md`, `metadata.md`) inform the hook,
   caption and metadata prompts. Thumbnails are **not** part of the Shorts
   pipeline; see [`thumbnail-guide.md`](thumbnail-guide.md) for the manual
   long-video thumbnail reference. Credits and licence text are in
   [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md).
