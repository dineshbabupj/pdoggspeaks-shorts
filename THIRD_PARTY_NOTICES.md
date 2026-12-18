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
  - `shorts_auto/data/hooks.json` — the 21 hook formulas (shape, example,
    failure mode, matching patterns) come from that repository's
    `skills/yt-script/hooks.json` / `hookscore.py`.
  - `shorts_auto/hookscore.py` — adapted from `skills/yt-script/hookscore.py`
    (five-property 0–100 scoring panel). Extensions in this copy: Unicode-aware
    word counting and Tamil/Indic keyword lists so hooks in Indian languages are
    scored too.
  - Prompt rubrics in `shorts_auto/analyse.py` — moment-finder rules from
    `/yt-shorts`, hook writing from `/yt-script`, and the metadata rules
    (search phrase first, limits, title lint) from `/yt-seo` and `/yt-package`.
- As the original warns, the hook score is a heuristic, not a view predictor.

## Rubrics and prompt logic adapted (MIT; no code copied)

These repositories informed the prompts, scoring and editing decisions in
`shorts_auto/analyse.py`, `shorts_auto/metadata.py`, `shorts_auto/render.py`,
`shorts_auto/probe.py` and `shorts_auto/scheduling.py`. All implementations are
original Python/FFmpeg code written for this project.

- **kajisho5/ffmpeg-skill** — https://github.com/kajisho5/ffmpeg-skill — render
  recipe and delivery-gate criteria: 1080×1920 9:16, H.264 + AAC, yuv420p,
  ≤ 60 s, loudness normalised to −14 LUFS with true peak ≤ −1.5 dBFS, plus the
  "platform check before export" idea implemented in `shorts_auto/probe.py`.
- **AgriciDaniel/claude-youtube** — https://github.com/AgriciDaniel/claude-youtube
  — metadata package structure (title options, hook-first description, tags),
  hook variants with drop-off risk, Shorts packaging ideas, and the daily quota
  tracker concept implemented as `QuotaTracker` in `shorts_auto/scheduling.py`.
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

## Runtime dependencies

Installed from PyPI or the operating system, under their own licences:

| Component | Role |
|---|---|
| FFmpeg / ffprobe | cutting, compositing, captions (libass), loudness normalisation, QC probing |
| yt-dlp | metadata, captions and section downloads (owner's own videos only) |
| edge-tts | free, keyless neural text-to-speech for hook / commentary voices (uses Microsoft Edge's online read-aloud service; voices remain Microsoft's) |
| faster-whisper | offline fallback transcription (model: `small`) when a video has no captions |
| google-api-python-client, google-auth, google-auth-oauthlib | YouTube Data API v3 upload, comments and stats |
| PyYAML, requests, tzdata | configuration, HTTP, time zones |

Fonts installed in CI (`fonts-dejavu-core`, `fonts-noto-core`,
`fonts-lohit-taml`) are distributed under their respective open font licences
(DejaVu, SIL OFL, Lohit). The bundled `NotoSansTamil-Bold.ttf` is covered by
the SIL OFL 1.1 section above.
