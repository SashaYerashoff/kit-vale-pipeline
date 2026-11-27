#!/usr/bin/env python3
"""Render a Kit Vale timeline with FFmpeg and generate its ASS/SRT captions."""
import argparse
import csv
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile

FPS = 24
WIDTH = 1920
HEIGHT = 1080
STILLS = {".png", ".jpg", ".jpeg", ".webp"}
STYLES = {"verse": "Verse", "hook": "Hook", "spoken": "Spoken"}
ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Verse,Open Sans Extrabold,53,&H00DFF0F8,&H004D71F4,&H0016140E,&H68000000,0,0,0,0,100,100,0,0,1,2.2,1,1,58,64,52,1
Style: Hook,Open Sans Condensed,86,&H00DFF0F8,&H004D71F4,&H0016140E,&H68000000,-1,0,0,0,100,100,.4,0,1,2.7,1,1,58,64,47,1
Style: Spoken,Open Sans Condensed,65,&H00DFF0F8,&H004D71F4,&H0016140E,&H68000000,-1,0,0,0,100,100,.25,0,1,1.8,0,1,58,64,52,1
Style: Mono,DejaVu Sans Mono,15,&H00E2D7AF,&H004D71F4,&H0016140E,&H00000000,0,0,0,0,100,100,1,0,1,.25,0,7,58,58,55,1
Style: Vector,DejaVu Sans Mono,20,&H00E2D7AF,&H004D71F4,&H0016140E,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""


def run(*args, capture=False):
    result = subprocess.run(args, check=True, capture_output=capture, text=True)
    return result.stdout.strip() if capture else None


def media_duration(path, stream):
    value = run(
        "ffprobe", "-v", "error", "-select_streams", stream,
        "-show_entries", "stream=duration", "-of", "csv=p=0", str(path),
        capture=True,
    )
    if not value or value == "N/A":
        raise ValueError(f"No duration for {stream} in {path}")
    return float(value)


def timestamp(seconds, *, srt=False):
    scale = 1000 if srt else 100
    hours, remainder = divmod(round(seconds * scale), 3600 * scale)
    minutes, remainder = divmod(remainder, 60 * scale)
    seconds, fraction = divmod(remainder, scale)
    if srt:
        return f"{hours:02}:{minutes:02}:{seconds:02},{fraction:03}"
    return f"{hours}:{minutes:02}:{seconds:02}.{fraction:02}"


def plain(value):
    return value.replace("{", "｛").replace("}", "｝").replace("\\", "＼")


def dialogue(layer, start, end, style, content):
    return f"Dialogue: {layer},{timestamp(start)},{timestamp(end)},{style},,0,0,0,,{content}\n"


def captions(project, manifest, duration, output):
    with (project / manifest["lyrics"]).open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))

    ass = [ASS_HEADER]
    srt = []
    for index, cue in enumerate(rows):
        start, end = float(cue["start"]), float(cue["end"])
        following = float(rows[index + 1]["start"]) if index + 1 < len(rows) else duration
        style = STYLES[cue["style"]]
        if not 0 <= start < end <= following <= duration + 0.03:
            raise ValueError(f"Overlapping or out-of-range lyric cue: {cue}")
        line = plain(cue["text"])
        visible_from = max(0, start - 2 / FPS)
        visible_to = min(duration, end + 0.12, following - 2 / FPS)
        visible_to = max(end - 1 / FPS, visible_to)
        on_screen = line.upper() if style == "Hook" else line
        accent = cue.get("accent", "")
        if accent:
            matches = list(re.finditer(r"(?<!\w)" + re.escape(accent) + r"(?!\w)", on_screen, re.I))
            hit = matches[-1] if matches else None
            if hit is None:
                raise ValueError(f"Accent {accent!r} missing from {line!r}")
            onset = float(cue["accent_at"])
            if not start <= onset < end:
                raise ValueError(f"Accent outside lyric cue: {cue}")
            delay = round((onset - visible_from) * 1000)
            color = rf"{{\t({delay},{delay + 62},\1c&H4D71F4&)}}"
            on_screen = on_screen[:hit.start()] + color + hit.group() + r"{\1c&HDFF0F8&}" + on_screen[hit.end():]
        ass.append(dialogue(3, visible_from, visible_to, style, r"{\fad(44,55)}" + on_screen))
        srt.append(f"{index + 1}\n{timestamp(start, srt=True)} --> {timestamp(end, srt=True)}\n{line}\n")

    if card := manifest.get("title_card"):
        start, end = float(card["from"]), float(card["to"])
        if not 0 <= start < end <= duration:
            raise ValueError(f"Out-of-range title card: {card}")
        artist = r"{\an5\pos(640,295)\fs17\fsp4\1c&HE2D7AF&\fad(100,80)}" + plain(card["artist"])
        title = r"{\an5\pos(640,354)\fs65\fsp1\fad(100,80)}" + plain(manifest["title"].upper())
        ass.extend((dialogue(4, start, end, "Mono", artist), dialogue(4, start, end, "Hook", title)))

    for panel in manifest.get("panels", []):
        start = float(panel["from"])
        end = float(panel["to"])
        if not 0 <= start < end <= duration + 0.03:
            raise ValueError(f"Out-of-range panel: {panel}")
        x, y = panel.get("x", 59), panel.get("y", 50)
        back = rf"{{\an7\pos({x},{y})\1c&H16140E&\1a&H21&\p1}}m 0 0 l 246 0 246 57 0 57"
        rule = rf"{{\an7\pos({x},{y})\1c&H4D71F4&\p1}}m 0 0 l 27 0 27 2 0 2"
        label = rf"{{\an7\pos({x + 12},{y + 10})\fs13}}{plain(panel['label'])}"
        status = rf"{{\an7\pos({x + 12},{y + 30})\fs19\1c&HDFF0F8&}}{plain(panel['state'])}"
        ass.extend((dialogue(0, start, end, "Vector", back), dialogue(1, start, end, "Vector", rule),
                    dialogue(2, start, end, "Mono", label), dialogue(2, start, end, "Mono", status)))
    output.with_suffix(".ass").write_text("".join(ass), encoding="utf-8")
    output.with_suffix(".srt").write_text("\n".join(srt), encoding="utf-8")


def filters(shot, source, frames):
    target = f"{WIDTH}x{HEIGHT}"
    scale = f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,crop={WIDTH}:{HEIGHT},setsar=1"
    if source and source.suffix.lower() in STILLS:
        t = f"on/{max(1, frames - 1)}"
        zoom = "1"
        x = "iw/2-iw/zoom/2"
        if shot.get("motion") == "push":
            zoom = f"1.02+0.14*{t}"
        if shot.get("motion") == "pull":
            zoom = f"1.14-0.12*{t}"
        if shot.get("motion") == "sweep":
            zoom = "1.14"
            x = f"(iw-iw/zoom)*({t})"
        if shot.get("motion") == "sweep_back":
            zoom = "1.14"
            x = f"(iw-iw/zoom)*(1-{t})"
        # Oversampling keeps slow moves smooth when zoompan uses integer positions.
        base = (f"{scale},scale={WIDTH * 2}:{HEIGHT * 2},"
                f"zoompan=z='{zoom}':x='{x}':y='ih/2-ih/zoom/2':d={frames}:s={target}:fps={FPS}")
    else:
        speed = float(shot.get("speed", 1))
        base = f"setpts=(PTS-STARTPTS)/{speed:.6f},{scale},fps={FPS}"
    if effect := shot.get("look"):
        if effect == "archive":
            base += (",eq=saturation=0.52:brightness=-0.039:contrast=1.1"
                     ",scale=1640:922,pad=1920:1080:140:78:color=0x080f14")
        elif effect == "mono":
            base += ",hue=s=0,eq=brightness=-0.03:contrast=1.11"
        elif effect == "screen":
            base += ",eq=saturation=0.68:brightness=-0.13:contrast=1.03"
        else:
            raise ValueError(f"Unknown look: {effect}")
    return base + ",setsar=1,format=yuv420p"


def render(project_file, output):
    project = project_file.resolve().parent
    manifest = json.loads(project_file.read_text(encoding="utf-8"))
    master = (project / manifest["audio"]).resolve()
    cuts = json.loads((project / manifest["cuts"]).read_text(encoding="utf-8"))
    sources = {key: (project / filename).resolve() for key, filename in manifest["sources"].items()}
    for path in [master, *sources.values()]:
        if not path.is_file():
            raise FileNotFoundError(path)
    audio_duration = media_duration(master, "a:0")
    at = [round(float(shot["at"]) * FPS) for shot in cuts]
    at.append(math.ceil(audio_duration * FPS))
    if len(at) < 2 or at[0] != 0 or any(start >= end for start, end in zip(at, at[1:])):
        raise ValueError("Cuts must start at 0 and increase until the end of the master.")
    output.parent.mkdir(parents=True, exist_ok=True)
    captions(project, manifest, audio_duration, output)

    with tempfile.TemporaryDirectory(prefix="kit-render-") as directory:
        temp = Path(directory)
        parts = []
        for index, (shot, start_frame, end_frame) in enumerate(zip(cuts, at, at[1:])):
            frames = end_frame - start_frame
            part = temp / f"{index:03d}.mp4"
            source = sources[shot["src"]] if shot["src"] != "black" else None
            args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-filter_threads", "2"]
            if source is None:
                args += ["-f", "lavfi", "-i", f"color=0x080c10:s={WIDTH}x{HEIGHT}:r={FPS}"]
            elif source.suffix.lower() in STILLS:
                args += ["-i", str(source)]
            else:
                offset = float(shot.get("in", 0))
                speed = float(shot.get("speed", 1))
                if offset < 0 or speed <= 0:
                    raise ValueError(f"Invalid video offset or speed: {shot}")
                if offset + (frames / FPS) * speed > media_duration(source, "v:0") + 0.05:
                    raise ValueError(f"Cut exceeds source video: {shot}")
                args += ["-ss", f"{offset:.6f}", "-i", str(source)]
            args += ["-map", "0:v:0", "-vf", filters(shot, source, frames),
                     "-frames:v", str(frames), "-an", "-c:v", "libx264", "-threads", "4",
                     "-preset", "veryfast", "-crf", "16", str(part)]
            run(*args)
            parts.append(f"file '{part.name}'\nduration {frames / FPS:.9f}")
        concat = temp / "cuts.ffconcat"
        concat.write_text("ffconcat version 1.0\n" + "\n".join(parts) + "\n", encoding="utf-8")
        # Fixed path inside temp protects FFmpeg's filter syntax from project filenames.
        overlay = temp / "lyrics.ass"
        overlay.write_bytes(output.with_suffix(".ass").read_bytes())
        run(
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-filter_threads", "2",
            "-f", "concat", "-safe", "1", "-i", str(concat), "-i", str(master),
            "-map", "0:v:0", "-map", "1:a:0", "-vf", f"ass={overlay}",
            "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-threads", "4",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            str(output),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    render(args.project, args.output)
