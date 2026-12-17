"""Shared test helpers: temp project roots, fake LLM, synthetic media."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES = Path(__file__).resolve().parent / "fixtures"

from shorts_auto.transcript import Segment, Transcript, Word, distribute_words  # noqa: E402

UTC = timezone.utc

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def make_project(tmp: str | Path, channels: dict[str, str] | None = None, mutate_root: Callable[[str], str] | None = None) -> Path:
    """Create a throwaway project root with the real config.yaml + channel files."""
    root = Path(tmp)
    root.mkdir(parents=True, exist_ok=True)
    cfg = (ROOT / "config.yaml").read_text(encoding="utf-8")
    if mutate_root:
        cfg = mutate_root(cfg)
    (root / "config.yaml").write_text(cfg, encoding="utf-8")
    ch_dir = root / "channels"
    ch_dir.mkdir(exist_ok=True)
    if channels is None:
        for path in (ROOT / "channels").glob("*.yaml"):
            shutil.copyfile(path, ch_dir / path.name)
    else:
        for name, text in channels.items():
            (ch_dir / name).write_text(text, encoding="utf-8")
    return root


def minimal_channel_yaml(
    name: str = "testchan",
    source_id: str = "UCtestsource0000000000000",
    quota_project: str | None = None,
    slots: str = '["12:00", "19:00"]',
    layout: str = "blur_frame",
    language: str = "en",
    extra: str = "",
    max_per_day: int = 2,
    max_clips_per_run: int = 2,
) -> str:
    return f"""
name: {name}
display_name: "Test Channel"
enabled: true
language: {language}
source:
  channel_id: {source_id}
  handle: "@test"
  url: https://www.youtube.com/channel/{source_id}
destination:
  channel_id: ""
  refresh_token_secret: YT_REFRESH_TOKEN_TEST
  client_id_secret: YT_CLIENT_ID
  client_secret_secret: YT_CLIENT_SECRET
  quota_project: {quota_project or name}
  category_id: "17"
schedule:
  timezone: Asia/Kolkata
  slots: {slots}
  publish_lead_minutes: 15
limits:
  max_shorts_per_day: {max_per_day}
  max_duration_sec: 60
  max_clips_per_run: {max_clips_per_run}
reframe:
  layout: {layout}
captions:
  languages: ["en"]
  prefer: auto
metadata:
  search_phrase_hints: ["IND vs SL"]
  credit: "Credit: @test"
  channel_handle: "@test"
  hashtags_base: ["#shorts", "#cricket"]
prompts:
  extra_instructions: "Never invent stats."
  voice_profile: "Punchy."
policy:
  disclose_synthetic_voice: true
{extra}
"""


def make_transcript(start: float = 0.0, end: float = 30.0, words_per_seg: int = 8) -> Transcript:
    """Deterministic transcript with word timings, spoken over [start, end]."""
    sentences = [
        "India squared the series with a brilliant chase in the second ODI.",
        "But there is a big problem hiding behind this win for the team.",
        "They played an extra bowler and left the batting depth far too thin.",
        "When exactly are you all going to learn from this same mistake?",
        "Washington Sundar was given two overs and then batted in the top order.",
        "The balance of the side is drifting away while everyone loves the idea.",
        "If all six bowlers must play then someone has to bat at number eight.",
        "That is exactly what I am saying and I will say it again tonight.",
        "The selectors need to decide what kind of team they actually want.",
        "Fans will come here late at night and laugh about it too you know.",
    ]
    words: list[str] = []
    for s in sentences:
        words.extend(s.split())
    total = max(1.0, end - start)
    # group words into segments with roughly `words_per_seg` words
    segments: list[Segment] = []
    per_word = total / len(words)
    idx = 0
    seg_no = 0
    while idx < len(words):
        chunk = words[idx : idx + words_per_seg]
        s0 = start + idx * per_word
        s1 = start + (idx + len(chunk)) * per_word
        text = " ".join(chunk)
        ws = distribute_words(text, s0, s1)
        segments.append(Segment(round(s0, 3), round(s1, 3), text, ws))
        idx += len(chunk)
        seg_no += 1
    return Transcript(segments=segments, language="en", source="captions", video_id="vidTEST00001")


def sample_moment_dict(start: float = 0.0, end: float = 14.0, quote: str | None = None) -> dict[str, Any]:
    quote = quote or (
        "They played an extra bowler and left the batting depth far too thin. "
        "When exactly are you all going to learn from this same mistake?"
    )
    return {
        "start": start,
        "end": end,
        "duration": end - start,
        "quote": quote,
        "first_line": "They played an extra bowler and left the batting depth far too thin.",
        "hook": "India won, but is this team balance a big mistake?",
        "on_screen_hook": "Series squared. Big problem?",
        "hook_alt": "Why are you all not learning from this mistake?",
        "on_screen_hook_alt": "2 overs for Sundar?",
        "why": "A bold claim about team balance that pays off with a question.",
        "category": "opinion",
        "conflict": True,
        "dedupe_key": "team balance mistake",
        "payoff_start": None,
        "scores": {"hook": 3, "emotion": 2, "curiosity": 3, "story": 2, "value": 3, "relatable": 2},
        "rubric_total": 15,
        "hook_ok": True,
        "hook_verdict": 70,
        "hook_formula": "Direct Question",
        "score": 18.5,
    }


class FakeLLM:
    """Scripted LLM: `handler(messages)` returns a dict, or pop from `responses`."""

    def __init__(self, handler: Callable[[list[dict[str, str]]], Any] | None = None, responses: list[Any] | None = None):
        self.handler = handler
        self.responses = list(responses or [])
        self.calls: list[list[dict[str, str]]] = []

    def chat_json(self, messages: list[dict[str, str]], **_kw: Any) -> Any:
        self.calls.append(messages)
        if self.handler:
            return self.handler(messages)
        if not self.responses:
            raise AssertionError("FakeLLM ran out of scripted responses")
        return self.responses.pop(0)

    def chat(self, messages: list[dict[str, str]], **_kw: Any) -> str:
        return json.dumps(self.chat_json(messages))


def default_pipeline_llm(moment_start: float = 44.0, moment_end: float = 58.0) -> FakeLLM:
    """Fake LLM answering the three prompts (moments, hook pack, metadata)."""

    def handler(messages: list[dict[str, str]]) -> dict[str, Any]:
        system = messages[0]["content"]
        if "candidate moments" in system:
            return {
                "moments": [
                    {
                        "start": moment_start,
                        "end": moment_end,
                        "first_line": "There has to be a batsman at number eight",
                        "quote": (
                            "There has to be a batsman at number eight, and there also has to be depth. "
                            "If all six bowlers also need depth, then there is a big chance the match itself will "
                            "drift away while chasing that balance, but everyone seems to love that idea. "
                            "I am saying this because you will come here late at night and laugh about it too, "
                            "but when exactly are you all going to learn?"
                        ),
                        "hook": "Six bowlers and no depth? When will you all learn?",
                        "on_screen_hook": "Six bowlers. Zero depth?",
                        "hook_alt": "Is six bowlers the big mistake?",
                        "on_screen_hook_alt": "6 bowlers = no depth",
                        "why": "Bold claim, conflict and a question payoff.",
                        "category": "opinion",
                        "conflict": True,
                        "dedupe_key": "six bowlers no depth",
                        "payoff_start": None,
                        "scores": {"hook": 3, "emotion": 2, "curiosity": 3, "story": 2, "value": 3, "relatable": 2},
                    },
                    {
                        # near-duplicate of the first: must be filtered out
                        "start": moment_start + 1,
                        "end": moment_end - 1,
                        "quote": (
                            "There has to be a batsman at number eight, and there also has to be depth. "
                            "If all six bowlers also need depth, then there is a big chance the match itself will "
                            "drift away while chasing that balance, but everyone seems to love that idea. "
                            "I am saying this because you will come here late at night and laugh about it too, "
                            "but when exactly are you all going to learn?"
                        ),
                        "hook": "Six bowlers and no depth? When will you all learn?",
                        "on_screen_hook": "Six bowlers. Zero depth?",
                        "dedupe_key": "six bowlers no depth",
                        "scores": {"hook": 3, "emotion": 2, "curiosity": 3, "story": 2, "value": 3, "relatable": 2},
                    },
                    {
                        # invented number in the hook -> numbers_grounded should reject it in the hook pack
                        "start": moment_start + 15,
                        "end": moment_end + 15,
                        "quote": "When exactly are you all going to learn?",
                        "hook": "99 percent of fans missed this rule change",
                        "on_screen_hook": "99% missed this",
                        "dedupe_key": "fans missed rule",
                        "scores": {"hook": 2, "emotion": 1, "curiosity": 1, "story": 1, "value": 1, "relatable": 1},
                    },
                ]
            }
        if "spoken_hooks" in system:
            return {
                "spoken_hooks": [
                    "Six bowlers and still no depth? When will you all learn?",
                    "You picked six bowlers, but where is the batting depth?",
                ],
                "on_screen_hooks": ["Six bowlers. Zero depth?", "When will you all learn?", "No. 8 batsman missing"],
                "stat_line": "6 bowlers and no batting depth",  # no digit -> falls back to quote sentence
                "question_hook": "When will you all learn?",
                "commentary": "India picked six bowlers and lost their batting depth. Here is why that balance is a problem.",
                "comment_bait": "Would you play six bowlers or seven batters?",
            }
        if "SEARCH PHRASE" in system:
            return {
                "search_phrase": "IND vs SL 2nd ODI review",
                "title_options": [
                    "IND vs SL review: six bowlers and no depth",
                    "Six bowlers, zero depth? | IND vs SL 2nd ODI review",
                    "IND vs SL 2nd ODI review: the big balance mistake",
                ],
                "description_hook": [
                    "IND vs SL 2nd ODI review: India squared the series, but the team balance is a real problem.",
                    "Six bowlers and no batting depth at number eight is a mistake waiting to repeat.",
                ],
                "summary": "India won the second ODI and squared the series. The panel explains why playing six bowlers leaves the batting depth too thin.",
                "tags": [
                    "IND vs SL 2nd ODI review", "India cricket", "IND vs SL", "Pdoggspeaks", "Washington Sundar",
                    "India team balance", "six bowlers", "cricket analysis", "ODI series", "Sri Lanka cricket",
                    "cricket shorts", "IND vs SL highlights",
                ],
                "hashtags": ["#shorts", "#INDvsSL", "#cricket", "#TeamIndia"],
                "comment_bait": "Would you play six bowlers or seven batters?",
            }
        raise AssertionError(f"Unexpected prompt: {system[:80]}")

    return FakeLLM(handler=handler)


def make_synthetic_video(path: Path, duration: float = 20.0, width: int = 1280, height: int = 720, with_audio: bool = True) -> Path:
    """Create a synthetic 16:9 test video with a moving pattern and a sine tone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-hide_banner", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=25:duration={duration}",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if with_audio:
        cmd += ["-c:a", "aac", "-b:a", "128k", "-ac", "2", "-shortest"]
    cmd += [str(path)]
    subprocess.run(cmd, check=True, capture_output=True)
    return path


def make_synthetic_voice(path: Path, duration: float = 1.6, freq: int = 220) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-hide_banner", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration={duration}",
        "-c:a", "libmp3lame", "-b:a", "64k", str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return path


class TempDirMixin:
    """unittest mixin giving each test a fresh temporary directory."""

    def setUp(self) -> None:  # noqa: D401
        super().setUp()  # type: ignore[misc]
        self._tmp = tempfile.TemporaryDirectory(prefix="shorts_test_")
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()
        super().tearDown()  # type: ignore[misc]
