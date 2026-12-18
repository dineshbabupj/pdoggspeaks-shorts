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

Every style keeps the same delivery contract: **1080×1920**, **10–60 s**,
`libx264` / `yuv420p` / 30 fps, `aac` 160 kbps 48 kHz stereo, **−14 LUFS**
integrated, true peak **−1.5 dBFS**, and must pass the same QC gate in
`shorts_auto/probe.py`.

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
# channels/savukku.yaml (current — rotation stays OFF until owner approves)
styles:
  enabled: false              # safe default: always use `default` (news_clean)
  default: news_clean
  slot_rotation:              # local HH:MM publish slot -> style (12:00 / 19:00 IST)
    "12:00": news_clean
    "19:00": behindwoods_quote
  weights: {}                 # optional weighted fallback when no slot matches
```

```yaml
# channels/pdoggspeaks.yaml (current — rotation stays OFF until owner approves)
styles:
  enabled: false
  default: news_clean
  slot_rotation:
    "12:00": gallata_headline
    "19:00": news_clean
  weights: {}
```

How a style is resolved (`shorts_auto.styles.resolve_style`), in order:

1. **CLI `--style <name>`** — always wins, even while rotation is disabled.
2. **`styles.enabled: false`** (the committed default) — the channel's
   `styles.default` is used for every clip (`news_clean`), so the live look does
   **not** change.
3. **`slot_rotation`** when enabled — the style mapped to the publish slot's
   local `HH:MM` (in the channel's `schedule.timezone`, e.g. 12:00 IST or
   19:00 IST). This makes the two daily Shorts use different styles.
4. **`weights`** when enabled and no slot matches — deterministic weighted pick
   seeded by `channel:local-date-time`, so the same slot always resolves to the
   same style.
5. Fallback: `styles.default`.

Publish slot selection already happens in `Pipeline._make_clip` **before**
rendering, so the style is chosen for the actual slot the Short will occupy,
then passed to `render_short`.

> **Live rotation is intentionally disabled** in both channel YAMLs until the
> owner has reviewed the four demo clips below. Ask the owner for OK first, then
> set `styles.enabled: true` for the channel and run
> `python -m shorts_auto validate-config` / `check-config`.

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

`scripts/make_demo.py` renders one real 10–15 s demo Short per style through
the real pipeline (real source section, FFmpeg, karaoke captions, QC gate,
loudness check). It overrides only the throw-away project's channel style; the
repo's live config and rotation stay untouched (`styles.enabled: false`).

```bash
# on the cloud machine (repo at /data/shorts/repo)
for s in news_clean behindwoods_quote gallata_headline podcast_highlight; do
  /data/shorts/venv/bin/python scripts/make_demo.py \
    --style "$s" --out "output/demo/styles/$s"
done
```

Each output folder contains `demo_short.mp4`, `demo_<style>.mp4`,
`demo_short.json`, `report.txt` and `project/`. The sidecar records
`"style"`, `render.style`, the format and publish slot.

| Style | Demo clip (cloud machine, `/data/shorts/repo/`) | Local copy (git-ignored `output/`) |
|---|---|---|
| `news_clean` | `output/demo/styles/news_clean/demo_news_clean.mp4` | `output/demo/styles/news_clean/demo_news_clean.mp4` |
| `behindwoods_quote` | `output/demo/styles/behindwoods_quote/demo_behindwoods_quote.mp4` | `output/demo/styles/behindwoods_quote/demo_behindwoods_quote.mp4` |
| `gallata_headline` | `output/demo/styles/gallata_headline/demo_gallata_headline.mp4` | `output/demo/styles/gallata_headline/demo_gallata_headline.mp4` |
| `podcast_highlight` | `output/demo/styles/podcast_highlight/demo_podcast_highlight.mp4` | `output/demo/styles/podcast_highlight/demo_podcast_highlight.mp4` |

Each render's `report.txt` lists the ffprobe summary (1080×1920, 30 fps,
h264/yuv420p + aac 48 kHz stereo, 14.73 s), EBU R128 loudness (−14.10 LUFS
integrated, true peak −1.20 dBFS for `news_clean`/`−1.50 dBFS` for the styled
demos on the cloud machine) and all passing QC rows; the sidecar records
`"style": "<name>"` and `"qc_passed": true`.

---

## 6. Tests

`tests/test_styles.py` covers:

- registry, spec fields, `copy_spec`, layout resolution, unknown style errors
- `plan_shots_for_style` (default unchanged; shorter shots for `behindwoods_quote`
  / `gallata_headline`; shots cover the full clip)
- rotation: disabled → default, slot rotation by local publish time, deterministic
  weights covering both styles, fallback, `--style` override precedence
- config validation issues and committed channel config (rotation off, defaults
  and slot maps for `savukku` and `pdoggspeaks`)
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
