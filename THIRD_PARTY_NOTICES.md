# Third-party notices & attribution

Auto Shorts reuses prompt logic, scoring rubrics and editing guidelines from
open-source YouTube creator skills. Claude Code / Codex is **not** invoked in
the pipeline; only ideas, rubric text and one small heuristic scorer are
adapted. No third-party repository is vendored except where noted.

## Code and data adapted directly (MIT)

### Jakeschincariol/youtube-agent-skill
- Repository: https://github.com/Jakeschincariol/youtube-agent-skill
- License: MIT (Copyright (c) 2026 Jake Schincariol). The full licence text is
  included in this repository as [`LICENSE-youtube-agent-skill.txt`](LICENSE-youtube-agent-skill.txt).
- What was used:
  - `shorts_auto/skills/deadair.py` — copied from `skills/yt-edit/deadair.py`
    (with the `/yt-edit` dead-air / filler-only cue): detects cues that are
    nothing but fillers ("um", "so yeah", "basically") so a Short never opens
    on dead air. Only the cut helper is kept; the pipeline uses it as a
    sentence-boundary guard in `shorts_auto/analyse.py`.
  - `shorts_auto/skills/hookscore.py` (and the `shorts_auto/hookscore.py`
    compatibility shim) — copied/adapted from `skills/yt-script/hookscore.py`
    (five-property 0–100 scoring panel, STRONG / WORKABLE / WEAK bands). Extensions
    in this copy: Unicode-aware word counting and Tamil/Indic keyword lists so
    hooks in Indian languages are scored too. Run on every spoken hook; hooks
    below WORKABLE (55) are rejected and regenerated once before upload is
    blocked.
  - `shorts_auto/skills/title.py` — copied from `skills/yt-package/title.py`
    (desktop 60 / mobile 40 / hard 100 character limits, word-aware, duplicate
    overlay-word check). Adaptations: Unicode-aware word splitting so Tamil
    titles are measured correctly. Run on every title, title option and the
    on-screen hook pairing.
  - `shorts_auto/data/hooks.json` — the 21 hook formulas (shape, example,
    failure mode, matching patterns) come from that repository's
    `skills/yt-script/hooks.json` / `hookscore.py`.
  - Prompt rubrics in `shorts_auto/analyse.py` — moment-finder rules from
    `/yt-shorts` (self-contained span, complete opening thought, turn/claim,
    ends on a line; on-screen text for the first two seconds differing from the
    spoken line), hook writing from `/yt-script`, and the metadata rules
    (search phrase first, limits, title lint) from `/yt-seo` and `/yt-package`.
- As the original warns, the hook score is a heuristic, not a view predictor.

### op7418/Youtube-clipper-skill
- Repository: https://github.com/op7418/Youtube-clipper-skill
- License: MIT (Copyright (c) 2026 op7418). The full licence text is included
  in this repository as [`LICENSE-youtube-clipper-skill.txt`](LICENSE-youtube-clipper-skill.txt).
- What was used: **only** the semantic chaptering / sentence-boundary cut idea
  from the part 2 ("analyse subtitles → natural topic switches") workflow, as
  an idea in `shorts_auto/analyse.py` (candidates are validated against
  sentence/topic boundaries in the transcript; cuts never fall mid-sentence or
  on arbitrary seconds). No code or skill files were copied or installed; its
  download/translation/bilingual caption workflow is not used.

### AgriciDaniel/claude-youtube
- Repository: https://github.com/AgriciDaniel/claude-youtube
- License: MIT (Copyright (c) 2025 Daniel Agrici). The full licence text is
  included in this repository as [`LICENSE-claude-youtube.txt`](LICENSE-claude-youtube.txt).
- What was used: **prompt rules / rubric text only** (no scripts, no audit,
  analytics or content-calendar features):
  - `references/shorts-playbook.md` — Shorts signal hierarchy (completion,
    loop, viewed vs swiped away), 1–3 s hook window, visual change every ~3 s,
    title/description/hashtag limits used in the hook, caption and metadata
    prompts.
  - `references/seo-playbook.md` — title/description/tag hygiene and
    clickbait/suppression rules used in the metadata prompt and lint.
  - `sub-skills/metadata.md` — metadata package structure (title options,
    hook-first description, 10–15 tags, 3–5 hashtags, pinned comment) reflected
    in `shorts_auto/analyse.py` and `shorts_auto/metadata.py`.
  - `references/thumbnail-ctr-guide.md` and the `/youtube thumbnail` brief/A-B
    sub-skill — condensed into [`docs/thumbnail-guide.md`](docs/thumbnail-guide.md)
    as a manual **long-form** reference only. No thumbnails are generated or
    uploaded by the Shorts pipeline.

## Rubrics and prompt logic adapted (MIT; no code copied)

These repositories informed the prompts, scoring and editing decisions in
`shorts_auto/analyse.py`, `shorts_auto/metadata.py`, `shorts_auto/render.py`,
`shorts_auto/probe.py` and `shorts_auto/scheduling.py`. All implementations are
original Python/FFmpeg code written for this project.

- **kajisho5/ffmpeg-skill** — https://github.com/kajisho5/ffmpeg-skill — render
  recipe and delivery-gate criteria: 1080×1920 9:16, H.264 + AAC, yuv420p,
  ≤ 60 s, loudness normalised to −14 LUFS with true peak ≤ −1.5 dBFS, plus the
  "platform check before export" idea implemented in `shorts_auto/probe.py`.
- **AgriciDaniel/claude-youtube** — see the specific files and licence above
  (metadata package structure, hook variants, Shorts packaging ideas, and the
  daily quota tracker concept implemented as `QuotaTracker` in
  `shorts_auto/scheduling.py`).
- **nateherkai/herk-edit-kit** — https://github.com/nateherkai/herk-edit-kit —
  editing playbook rules (hook/payoff, caption timing, visual change every few
  seconds). No brand assets or scene templates were reused; HyperFrames is not
  used in GitHub Actions.
- **RajkumarDake/clipwise** — https://github.com/RajkumarDake/clipwise — the
  0–3 scoring rubric per candidate moment (hook, emotion, curiosity, story,
  value, relatability), word-by-word captions and the hook-first edit recipe.
- **DontHash/Optimized-AI-ShortsGenerator (ClipClipper)** —
  https://github.com/DontHash/Optimized-AI-ShortsGenerator — ranked clip
  moments from LLM + transcript, captions-first transcription approach.
- **social-media-skills/youtube-skill** —
  https://github.com/social-media-skills/youtube-skill — search-phrase-first
  metadata, 3–5 hashtags, title/description/tag limit checks.
- **ravsau/youtuber-skills** — https://github.com/ravsau/youtuber-skills —
  title and tag hygiene rules used in the metadata lint.
- **ahmedsakri/youtube-agent-pro** — https://github.com/ahmedsakri/youtube-agent-pro
  — SEO/package structure and the creator-voice profile idea
  (`prompts.voice_profile` in `channels/<name>.yaml`).
- **gargvr/shorts-autopilot** — https://github.com/gargvr/shorts-autopilot —
  architecture reference for a self-hosted discover → cut → caption → upload
  pipeline with a persistent state ledger.
- **TubeLabHQ/youtube-research-skills** —
  https://github.com/TubeLabHQ/youtube-research-skills — one-time manual
  research ideas (channel audit, reverse-engineering, title formulas). Not wired
  into the automated pipeline and not required at runtime.

Each project remains the property of its respective authors under its own
licence; consult the linked repositories before reusing their material.

## Bundled font (SIL Open Font License 1.1)

- **Noto Sans Tamil Bold** (`NotoSansTamil-Bold.ttf`) is bundled in
  [`shorts_auto/styles/fonts/`](shorts_auto/styles/fonts/) for the bold Tamil
  captions and headline strips used by the opt-in edit styles.
  - Copyright 2022 The Noto Project Authors (https://github.com/notofonts/tamil);
    Noto is a trademark of Google LLC.
  - Licensed under the **SIL Open Font License, Version 1.1**. The full licence
    text is included beside the font as
    [`shorts_auto/styles/fonts/OFL.txt`](shorts_auto/styles/fonts/OFL.txt).
  - Copies are placed in each render's working directory (`fonts/`) only so
    FFmpeg/libass can resolve the family via `fontsdir`; the font is not sold
    and is used solely to render captions.

## Optional local matting model (runtime download, not bundled)

The `arasiyal_poster` edit style can optionally cut out the speaker for its
poster panel using a local ONNX model:

- **MODNet** (`Xenova/modnet` ONNX export on HuggingFace, `onnx/model.onnx`,
  ~25.9 MB) — original research/code by Zhanghan Ke et al.
  (https://github.com/ZHKKKe/MODNet), Apache License 2.0; the ONNX export is
  from https://huggingface.co/Xenova/modnet.
- The model file is **not stored in this repository**. It is downloaded once at
  runtime to the git-ignored `cache/models/modnet.onnx` when
  `numpy` + `onnxruntime` are importable; otherwise the poster renders
  procedural-only. `SHORTS_POSTER_MODEL` can point at a local copy,
  `SHORTS_POSTER_CUTOUT=0` / `SHORTS_POSTER_CUTOUT_DOWNLOAD=0` disable the
  cutout / download. Inference is local CPU only; no API or paid service is
  called.

## Runtime dependencies

Installed from PyPI or the operating system, under their own licences:

| Component | Role |
|---|---|
| FFmpeg / ffprobe | cutting, compositing, captions (libass), loudness normalisation, QC probing |
| yt-dlp | metadata, captions and section downloads (owner's own videos only) |
| edge-tts | free, keyless neural text-to-speech for hook / commentary voices (uses Microsoft Edge's online read-aloud service; voices remain Microsoft's) |
| faster-whisper | offline fallback transcription (model: `small`) when a video has no captions (also brings `numpy` + `onnxruntime`, reused by the optional poster cutout) |
| google-api-python-client, google-auth, google-auth-oauthlib | YouTube Data API v3 upload, comments and stats |
| PyYAML, requests, tzdata | configuration, HTTP, time zones |

Fonts installed in CI (`fonts-dejavu-core`, `fonts-noto-core`,
`fonts-lohit-taml`) are distributed under their respective open font licences
(DejaVu, SIL OFL, Lohit). The bundled `NotoSansTamil-Bold.ttf` is covered by
the SIL OFL 1.1 section above.
