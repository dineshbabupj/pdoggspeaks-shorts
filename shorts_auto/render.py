"""FFmpeg Short renderer: vertical reframe, punch-in zooms every 3-5s, hook /
stat / question cards or AI commentary intro, word-by-word karaoke captions,
AI voice mixing with ducking and -14 LUFS loudness normalisation.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

from . import ass as assmod
from . import poster as poster_mod
from . import styles as styles_mod
from .probe import CommandError, check_short, format_check_report, probe_media, run_cmd
from .transcript import Word

log = logging.getLogger("shorts_auto.render")

ZOOM_PATTERN = list(styles_mod.DEFAULT_ZOOM_PATTERN)
SHOT_LENGTHS = list(styles_mod.DEFAULT_SHOT_LENGTHS)


def _copy_if_needed(src: str | Path, dst: str | Path) -> None:
    """Copy src to dst unless they are already the same file (the pipeline puts TTS audio in work_dir)."""
    try:
        if Path(src).resolve() == Path(dst).resolve():
            return
    except OSError:
        pass
    shutil.copyfile(src, dst)


class RenderError(Exception):
    pass


def plan_shots(clip_duration: float, style: str | None = None) -> list[dict[str, float]]:
    """Split the clip into shots with punch-in zoom values for an edit style.

    The default ``news_clean`` style keeps the original 3-5 s shot plan.
    """
    return styles_mod.plan_shots_for_style(clip_duration, style)


def _hex6(color: Any) -> str:
    s = str(color or "FFC107").strip().lstrip("#")
    if s.lower().startswith("0x"):
        s = s[2:]
    return s if len(s) == 6 else "FFC107"


def _transition_suffix(style: str | None, shot: dict[str, float], is_first: bool, is_last: bool) -> str:
    """Short fade in/out at shot cuts for dip-to-black / white-flash styles."""
    trans = styles_mod.get_style(style).get("transition") or {}
    kind = str(trans.get("type") or "cut")
    if kind not in ("dip_black", "flash_white"):
        return ""
    colour = "black" if kind == "dip_black" else "white"
    dur = max(0.04, float(trans.get("duration") or 0.12) / 2.0)
    suffix = ""
    if not is_first:
        suffix += f",fade=t=in:st=0:d={dur:.3f}:color={colour}"
    if not is_last:
        start = max(0.0, float(shot["end"]) - float(shot["start"]) - dur)
        suffix += f",fade=t=out:st={start:.3f}:d={dur:.3f}:color={colour}"
    return suffix


def _video_chain(
    shot: dict[str, float],
    idx: int,
    layout: str,
    render_cfg: Any,
    style: str | None = None,
    is_first: bool = True,
    is_last: bool = True,
    poster_h: int | None = None,
) -> str:
    """Filter chain for one shot, from split outputs [vi] to [vci] + label names."""
    s, e, z = shot["start"], shot["end"], float(shot["zoom"])
    w = int(render_cfg.get_path("width", 1080))
    h = int(render_cfg.get_path("height", 1920))
    fps = int(render_cfg.get_path("fps", 30))
    fade = _transition_suffix(style, shot, is_first, is_last)
    if layout == "cover":
        chain = f"trim=start={s}:end={e},setpts=PTS-STARTPTS,scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
        if abs(z - 1.0) > 1e-3:
            zw, zh = int(round(w * z / 2) * 2), int(round(h * z / 2) * 2)
            chain += f",scale={zw}:{zh}:flags=bicubic,crop={w}:{h}:(iw-{w})/2:(ih-{h})*0.32"
        chain += f",fps={fps},setsar=1,format=yuv420p{fade}"
        return f"[v{idx}]{chain}[vc{idx}]"
    if layout == "poster_panel":
        # Static poster occupies the top poster_h px; the source video is
        # cover-cropped (zoomed) into the remaining lower panel.
        ph = int(poster_h or poster_mod.poster_height(styles_mod.get_style(style).get("poster") or {}, h))
        vh = max(2, h - ph)
        chain = f"trim=start={s}:end={e},setpts=PTS-STARTPTS,scale={w}:{vh}:force_original_aspect_ratio=increase,crop={w}:{vh}"
        if abs(z - 1.0) > 1e-3:
            zw, zh = int(round(w * z / 2) * 2), int(round(vh * z / 2) * 2)
            chain += f",scale={zw}:{zh}:flags=bicubic,crop={w}:{vh}:(iw-{w})/2:(ih-{vh})*0.32"
        chain += f",fps={fps},setsar=1,format=yuv420p{fade}"
        return f"[v{idx}]{chain}[vc{idx}]"
    # blur_frame: original picture in a centred 16:9 panel over a blurred, darkened backdrop
    ph = int(render_cfg.get_path("panel_height", 608))
    py = int(render_cfg.get_path("panel_y", 596))
    bg = (
        f"[v{idx}]trim=start={s}:end={e},setpts=PTS-STARTPTS,split=2[bgs{idx}][fgs{idx}];"
        f"[bgs{idx}]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=12:2,"
        f"scale={w}:{h}:flags=bicubic,eq=brightness=-0.20:saturation=0.9[bg{idx}];"
    )
    fg = f"[fgs{idx}]scale={w}:{ph}:force_original_aspect_ratio=increase,crop={w}:{ph}"
    if abs(z - 1.0) > 1e-3:
        zw, zh = int(round(w * z / 2) * 2), int(round(ph * z / 2) * 2)
        fg += f",scale={zw}:{zh}:flags=bicubic,crop={w}:{ph}:(iw-{w})/2:(ih-{ph})*0.32"
    fg += f"[fg{idx}];"
    ov = (
        f"[bg{idx}][fg{idx}]overlay=x=0:y={py}:shortest=1,"
        f"fps={fps},setsar=1,format=yuv420p{fade}[vc{idx}]"
    )
    return bg + fg + ov


def _frame_boxes(layout: str, render_cfg: Any, accent_hex: str, style: str | None) -> list[str]:
    """Drawbox filters for panel accent lines and style framing bars."""
    boxes: list[str] = []
    spec = styles_mod.get_style(style)
    if layout == "poster_panel":
        # The poster carries its own seam/rules; no blur-panel accent lines.
        return boxes
    if layout != "cover":
        ph = int(render_cfg.get_path("panel_height", 608))
        py = int(render_cfg.get_path("panel_y", 596))
        boxes += [
            f"drawbox=x=0:y={py - 5}:w=iw:h=5:color={accent_hex}:t=fill",
            f"drawbox=x=0:y={py + ph}:w=iw:h=5:color={accent_hex}:t=fill",
        ]
    bars = spec.get("framing_bars") or {}
    top = int(bars.get("top") or 0)
    bottom = int(bars.get("bottom") or 0)
    colour = str(bars.get("colour") or "0x000000").strip()
    if not colour.lower().startswith("0x"):
        colour = "0x" + colour.lstrip("#")
    if top > 0:
        boxes.append(f"drawbox=x=0:y=0:w=iw:h={top}:color={colour}:t=fill")
    if bottom > 0:
        boxes.append(f"drawbox=x=0:y=ih-{bottom}:w=iw:h={bottom}:color={colour}:t=fill")
    if bars.get("accent_lines"):
        line_h = int(bars.get("accent_line_height") or 0)
        if line_h > 0:
            if top > 0:
                boxes.append(f"drawbox=x=0:y={top}:w=iw:h={line_h}:color={accent_hex}:t=fill")
            if bottom > 0:
                boxes.append(f"drawbox=x=0:y=ih-{bottom}-{line_h}:w=iw:h={line_h}:color={accent_hex}:t=fill")
    return boxes


def build_render_command(
    work_dir: Path,
    source_name: str,
    source_offset: float,
    clip_dur: float,
    format_name: str,
    accent: Any,
    layout: str,
    render_cfg: Any,
    voice_name: str | None,
    intro_voice_name: str | None,
    intro_dur: float,
    total_dur: float,
    out_name: str = "out.mp4",
    overlay_file: str | None = "overlay.ass",
    captions_file: str = "captions.ass",
    intro_file: str | None = "intro.ass",
    style: str | None = None,
    extras_file: str | None = None,
    fonts_dir: str | None = None,
    poster_file: str | None = None,
) -> list[str]:
    fps = int(render_cfg.get_path("fps", 30))
    crf = int(render_cfg.get_path("crf", 20))
    preset = str(render_cfg.get_path("preset", "veryfast"))
    abr = str(render_cfg.get_path("audio_bitrate", "160k"))
    spec = styles_mod.get_style(style)
    is_default_style = str(style or styles_mod.DEFAULT_STYLE).strip() == styles_mod.DEFAULT_STYLE
    lufs = float(render_cfg.get_path("loudness_lufs", -14))
    tp = float(render_cfg.get_path("true_peak_db", -1.5))
    lra = 11
    if not is_default_style:
        aud = spec.get("audio") or {}
        lufs = float(aud.get("lufs", lufs))
        tp = float(aud.get("true_peak_db", tp))
        lra = int(aud.get("lra", lra))
    accent_hex = "0x" + _hex6(accent)

    def ass_filter(name: str) -> str:
        return f"ass=filename={name}" + (f":fontsdir={fonts_dir}" if fonts_dir else "")

    w = int(render_cfg.get_path("width", 1080))
    h = int(render_cfg.get_path("height", 1920))
    shots = plan_shots(clip_dur, style)
    n = len(shots)
    inputs: list[str] = ["-ss", f"{source_offset:.3f}", "-t", f"{clip_dur:.3f}", "-i", source_name]
    input_count = 1
    if format_name == "commentary_intro":
        inputs += ["-i", intro_voice_name or "intro_voice.mp3"]
        input_count += 1
    elif format_name == "hook_card" and voice_name:
        inputs += ["-i", voice_name]
        input_count += 1
    poster_idx: int | None = None
    if layout == "poster_panel" and poster_file:
        poster_idx = input_count
        inputs += ["-loop", "1", "-framerate", str(fps), "-i", poster_file]
        input_count += 1
    poster_h = poster_mod.poster_height(spec.get("poster") or {}, h) if layout == "poster_panel" else 0

    parts: list[str] = []
    parts.append(f"[0:v]split={n}" + "".join(f"[v{i}]" for i in range(n)))
    parts.append(f"[0:a]asplit={n}" + "".join(f"[a{i}]" for i in range(n)))
    vc_names: list[str] = []
    for i, shot in enumerate(shots):
        parts.append(_video_chain(
            shot, i, layout, render_cfg, style=style, is_first=(i == 0), is_last=(i == n - 1),
            poster_h=poster_h or None,
        ))
        boxes = _frame_boxes(layout, render_cfg, accent_hex, style)
        if boxes:
            parts.append(f"[vc{i}]" + ",".join(boxes) + f"[vcx{i}]")
            vc_name = f"vcx{i}"
        else:
            vc_name = f"vc{i}"
        vc_names.append(vc_name)
        s, e = shot["start"], shot["end"]
        parts.append(f"[a{i}]atrim=start={s}:end={e},asetpts=PTS-STARTPTS[ac{i}]")
    # concat inputs in order
    concat_in = "".join(f"[{vc_names[i]}][ac{i}]" for i in range(n))
    parts.append(f"{concat_in}concat=n={n}:v=1:a=1[basev][basea]")

    base_label = "[basev]"
    if layout == "poster_panel" and format_name != "commentary_intro":
        # Compose the static top poster + cover-cropped source video below it.
        if poster_idx is not None:
            parts.append(
                f"[{poster_idx}:v]trim=duration={total_dur:.3f}:start=0,setpts=PTS-STARTPTS,"
                f"fps={fps},scale={w}:{poster_h}:flags=lanczos,format=yuv420p[pimg]"
            )
        else:
            parts.append(f"color=c=0x7A0B18:s={w}x{poster_h}:r={fps}:d={total_dur:.3f},format=yuv420p[pimg]")
        parts.append(f"color=c=black:s={w}x{h}:r={fps}:d={total_dur:.3f}[pcanvas]")
        parts.append(f"[pcanvas][basev]overlay=x=0:y={poster_h}:shortest=1[vpan]")
        parts.append(f"[vpan][pimg]overlay=x=0:y=0:shortest=1,format=yuv420p[pbase]")
        base_label = "[pbase]"

    if format_name == "commentary_intro":
        ass_chain = []
        if overlay_file:
            ass_chain.append(ass_filter(overlay_file))
        if captions_file:
            ass_chain.append(ass_filter(captions_file))
        if extras_file:
            ass_chain.append(ass_filter(extras_file))
        main_tail = f"[basev]{','.join(ass_chain) if ass_chain else 'null'}[vmain]"
        parts.append(main_tail)
        c0, c1 = "0x101A3A", "0x2A1B5E"
        dur = max(0.6, intro_dur)
        intro_v = (
            f"gradients=s=1080x1920:c0={c0}:c1={c1}:x0=0:y0=0:x1=1080:y1=1920:d={dur:.3f}:r={fps}"
            + (f",{ass_filter(intro_file)}" if intro_file else "")
            + ",format=yuv420p,setsar=1[introv]"
        )
        parts.append(intro_v)
        parts.append(
            f"[1:a]aresample=48000,aformat=channel_layouts=stereo,apad,atrim=0:{dur:.3f},asetpts=PTS-STARTPTS[ia]"
        )
        parts.append("[introv][ia][vmain][basea]concat=n=2:v=1:a=1[vout][acat]")
        parts.append(
            f"[acat]loudnorm=I={lufs}:TP={tp}:LRA={lra},aresample=48000,aformat=channel_layouts=stereo[aout]"
        )
    else:
        labels: list[tuple[str, str]] = []
        if overlay_file:
            labels.append(("ov", overlay_file))
        if captions_file:
            labels.append(("cap", captions_file))
        if extras_file:
            labels.append(("ext", extras_file))
        cur = base_label
        if not labels:
            parts.append(f"{base_label}null[vout]")
        for k, (lab, fname) in enumerate(labels):
            out_label = "[vout]" if k == len(labels) - 1 else f"[{lab}]"
            parts.append(f"{cur}{ass_filter(fname)}{out_label}")
            cur = out_label
        if format_name == "hook_card" and voice_name:
            duck = max(2.8, probe_media(work_dir / voice_name).get("duration", 2.5) + 0.25)
            parts.append(
                "[1:a]aresample=48000,aformat=channel_layouts=stereo,volume=1.15,adelay=120|120[hv];"
                f"[basea]aresample=48000,aformat=channel_layouts=stereo,volume='if(lt(t,{duck:.2f}),0.22,1)':eval=frame[duck];"
                "[duck][hv]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[mixed]"
            )
            parts.append(
                f"[mixed]loudnorm=I={lufs}:TP={tp}:LRA={lra},aresample=48000,aformat=channel_layouts=stereo[aout]"
            )
        else:
            parts.append(
                f"[basea]aresample=48000,aformat=channel_layouts=stereo,loudnorm=I={lufs}:TP={tp}:LRA={lra},"
                "aresample=48000,aformat=channel_layouts=stereo[aout]"
            )

    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-y", *inputs, "-filter_complex", ";".join(parts),
           "-map", "[vout]", "-map", "[aout]",
           "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", str(fps),
           "-c:a", "aac", "-b:a", abr, "-ar", "48000", "-ac", "2",
           "-movflags", "+faststart", "-t", f"{total_dur:.3f}", out_name]
    return cmd


def render_short(
    source_path: str | Path,
    source_offset: float,
    duration: float,
    words: list[Word],
    format_name: str,
    overlay: dict[str, Any],
    output_path: str | Path,
    work_dir: str | Path,
    language: str = "en",
    accent: Any = "0xFFC107",
    layout: str = "blur_frame",
    voice_path: str | Path | None = None,
    intro_voice_path: str | Path | None = None,
    brand: str = "@Pdoggspeaks",
    render_cfg: Any = None,
    verify: bool = True,
    style: str | None = None,
) -> dict[str, Any]:
    """Render one Short. Returns {path, duration, format, style, layout, qc, shots}."""
    style_name = str(style or styles_mod.DEFAULT_STYLE).strip()
    spec = styles_mod.get_style(style_name)
    is_default_style = style_name == styles_mod.DEFAULT_STYLE
    if render_cfg is None:
        from .config import AttrDict

        render_cfg = AttrDict({
            "width": 1080, "height": 1920, "fps": 30, "crf": 20, "preset": "veryfast",
            "audio_bitrate": "160k", "max_duration_sec": 60, "min_duration_sec": 10,
            "loudness_lufs": -14, "true_peak_db": -1.5, "panel_height": 608, "panel_y": 596,
            "caption_margin_v": 430, "caption_font_latin": "DejaVu Sans", "caption_font_tamil": "Noto Sans Tamil",
        })
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    layout = styles_mod.resolve_layout(style_name, layout)
    poster_cfg = spec.get("poster") or {}
    is_poster_layout = layout == "poster_panel"
    fonts_ready = styles_mod.prepare_fonts(style_name, work)
    fonts_dir = "fonts" if fonts_ready else None

    max_dur = float(render_cfg.get_path("max_duration_sec", 60))
    min_dur = float(render_cfg.get_path("min_duration_sec", 10))
    if duration > max_dur + 0.01:
        duration = max_dur

    intro_dur = 0.0
    intro_file: str | None = None
    voice_name: str | None = None
    intro_voice_name: str | None = None
    overlay_file: str | None = None
    effective_format = format_name

    if format_name == "commentary_intro" and intro_voice_path and Path(intro_voice_path).exists() and not is_poster_layout:
        intro_voice_name = "intro_voice" + (Path(intro_voice_path).suffix or ".mp3")
        _copy_if_needed(intro_voice_path, work / intro_voice_name)
        intro_dur = round(probe_media(work / intro_voice_name).get("duration", 4.0) + 0.55, 2)
        if intro_dur > max_dur - min_dur:
            raise RenderError(f"commentary intro is too long ({intro_dur:.1f}s) for a {max_dur:.0f}s Short")
        clip_dur = min(duration, max_dur - intro_dur)
        total_dur = intro_dur + clip_dur
        intro_text = str(overlay.get("commentary") or overlay.get("spoken_hook") or overlay.get("on_screen_hook") or "")
        assmod.write_ass(
            str(work / "intro.ass"),
            assmod.build_intro_ass(intro_text, "FULL CLIP BELOW", brand, accent, intro_dur, language, render_cfg, style=style_name),
        )
        intro_file = "intro.ass"
    else:
        # non-intro formats (also the fallback when commentary TTS is unavailable)
        clip_dur = duration
        total_dur = duration
        if effective_format == "commentary_intro":
            effective_format = "hook_card"
        if effective_format not in ("hook_card", "stat_card", "question_hook"):
            effective_format = "hook_card"
        card_dur = 3.0 if effective_format == "stat_card" else 2.8
        # Styles with a pull-quote overlay replace the top hook card with the quote card;
        # the poster style replaces the hook card entirely with the static poster panel.
        if not bool((spec.get("overlays") or {}).get("pull_quote")) and not is_poster_layout:
            assmod.write_ass(
                str(work / "overlay.ass"),
                assmod.build_hook_overlay_ass(
                    effective_format, overlay, accent, language, layout, card_dur, render_cfg, style=style_name
                ),
            )
            overlay_file = "overlay.ass"
        if effective_format == "hook_card" and voice_path and Path(voice_path).exists():
            voice_name = "hook_voice" + (Path(voice_path).suffix or ".mp3")
            _copy_if_needed(voice_path, work / voice_name)

    clip_dur = max(1.0, round(clip_dur, 3))
    total_dur = round(intro_dur + clip_dur, 3)
    shift = intro_dur
    local_words = [
        Word(w.start + shift, w.end + shift, w.text)
        for w in words
        if 0 <= w.start < clip_dur - 0.05
    ]
    # shift times when clip is shorter than the original moment window
    cap = spec.get("caption") or {}
    caption_enabled = bool(cap.get("enabled", True))
    captions_file: str | None = None
    if caption_enabled:
        if is_default_style:
            margin_v = int(render_cfg.get_path("caption_margin_v", 430)) if layout == "cover" else 235
            font_size = int(render_cfg.get_path("caption_font_size", 78)) if layout == "cover" else int(render_cfg.get_path("caption_font_size_panel", 70))
        elif layout == "cover":
            mv = cap.get("margin_v_cover")
            margin_v = int(mv if mv is not None else cap.get("margin_v_panel", 235))
            font_size = int(cap.get("font_size_cover") or 78)
        else:
            margin_v = int(cap.get("margin_v_panel") or 235)
            font_size = int(cap.get("font_size_panel") or 70)
        assmod.write_ass(
            str(work / "captions.ass"),
            assmod.build_captions_ass(local_words, language, accent, margin_v, font_size, render_cfg, style=style_name),
        )
        captions_file = "captions.ass"
    shots = plan_shots(clip_dur, style_name)
    extras_file: str | None = None
    if styles_mod.style_has_overlays(style_name):
        extras_text = assmod.build_extras_ass(
            style_name, overlay, accent, language, render_cfg, clip_dur, layout, shots
        )
        if extras_text:
            assmod.write_ass(str(work / "extras.ass"), extras_text)
            extras_file = "extras.ass"

    # --- free procedural poster + own-brand watermark (arasiyal_poster style)
    poster_file: str | None = None
    poster_info: dict[str, Any] = {}
    if is_poster_layout:
        if bool(poster_cfg.get("watermark", True)):
            assmod.write_ass(
                str(work / "brand.ass"),
                poster_mod.build_brand_ass(
                    brand=str(poster_cfg.get("brand") or "சவுக்கு வகையறா"),
                    handle=str(poster_cfg.get("handle") or "@SavukkuVagayara"),
                    duration=total_dur,
                ),
            )
            extras_file = "brand.ass"
        try:
            poster_info = poster_mod.render_poster(
                work,
                source_path=source_path,
                source_offset=source_offset,
                clip_dur=clip_dur,
                overlay=overlay,
                style_name=style_name,
                render_cfg=render_cfg,
                fonts_dir=fonts_dir,
            )
            if poster_info.get("path"):
                poster_file = "poster.png"
        except Exception as exc:
            log.warning(
                "Poster render failed for %s (%s); falling back to blur_frame layout",
                out_path.name, str(exc)[:220],
            )
            layout = "blur_frame"
            is_poster_layout = False
            poster_file = None

    source_abs = str(Path(source_path).resolve())
    # ffmpeg runs in work_dir; an absolute Windows path cannot go inside a filter,
    # so copy/point to the source as a plain relative-free input argument (inputs are
    # passed as argv, not through the filter graph, so absolute paths are fine).
    cmd = build_render_command(
        work_dir=work,
        source_name=source_abs,
        source_offset=source_offset,
        clip_dur=clip_dur,
        format_name=effective_format if intro_file is None else "commentary_intro",
        accent=accent,
        layout=layout,
        render_cfg=render_cfg,
        voice_name=voice_name,
        intro_voice_name=intro_voice_name,
        intro_dur=intro_dur,
        total_dur=total_dur,
        out_name="out.mp4",
        overlay_file=overlay_file,
        captions_file=captions_file,
        intro_file=intro_file,
        style=style_name,
        extras_file=extras_file,
        fonts_dir=fonts_dir,
        poster_file=poster_file,
    )
    log.info("Rendering %s (%s, style=%s, %.1fs -> %s)", out_path.name, effective_format, style_name, total_dur, layout)
    try:
        run_cmd(cmd, cwd=str(work), timeout=900)
    except CommandError as exc:
        raise RenderError(f"FFmpeg failed for {out_path.name}: {exc}") from exc
    rendered = work / "out.mp4"
    if not rendered.exists() or rendered.stat().st_size < 10_000:
        raise RenderError(f"FFmpeg produced no usable output for {out_path.name}")
    shutil.move(str(rendered), str(out_path))

    qc = None
    if verify:
        qc = check_short(out_path, max_duration=max_dur, min_duration=min(8.0, min_dur), loudness_target=float(render_cfg.get_path("loudness_lufs", -14)), check_loudness=False)
        if not qc["passed"]:
            raise RenderError(f"QC failed for {out_path.name}:\n{format_check_report(qc)}")
    return {
        "path": str(out_path),
        "duration": total_dur,
        "clip_duration": clip_dur,
        "intro_duration": intro_dur,
        "format": effective_format,
        "style": style_name,
        "layout": layout,
        "poster": poster_info or None,
        "qc": qc,
        "shots": shots,
    }
