#!/usr/bin/env python3
"""Import reference SRT/VTT with estimated word times; never run ASR or upload.

For production transcription use verified_workflow.py and its review stages.
This explicit importer is also used by the self-contained rendering fixture.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

def need_ffmpeg():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        sys.exit("ffmpeg is not installed. Mac: brew install ffmpeg. Windows: winget install ffmpeg. "
                 "Linux: sudo apt install ffmpeg (or your distro's package).")


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                          "default=nw=1:nk=1", path], capture_output=True, text=True).stdout.strip()
    try:
        return float(out)
    except ValueError:
        sys.exit(f"Could not read {path}; is it a video or audio file?")


def from_subtitles(path):
    """Parse SRT or VTT. Word times are spread evenly over each cue (no word timing in these files)."""
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        text = handle.read()
    stamp = r"(\d+:)?(\d{1,2}):(\d{2})[.,](\d{3})"
    cue = re.compile(stamp + r"\s*-->\s*" + stamp + r"[^\n]*\n(.*?)(?:\n\s*\n|\Z)", re.S)

    def secs(h, m, s, ms):
        return int((h or "0:")[:-1] or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000

    words = []
    for m in cue.finditer(text):
        a, b = secs(*m.group(1, 2, 3, 4)), secs(*m.group(5, 6, 7, 8))
        body = re.sub(r"<[^>]+>", "", m.group(9)).replace("\n", " ").strip()
        toks = body.split()
        if not toks or b <= a:
            continue
        step = (b - a) / len(toks)
        for i, t in enumerate(toks):
            words.append({"w": t, "start": round(a + i * step, 3), "end": round(a + (i + 1) * step, 3)})
    if not words:
        sys.exit(f"No captions found in {path}")
    return words, "subtitles (word times estimated)"


def merge_fragments(words):
    """Whisper sometimes splits "pre-launch" into "pre" + "-launch" or "we" + "'ve"; join them."""
    out = []
    for w in words:
        if out and w["w"][:1] in ("-", "'", "’") and len(w["w"]) > 1:
            out[-1] = {"w": out[-1]["w"] + w["w"], "start": out[-1]["start"], "end": w["end"]}
        else:
            out.append(w)
    return out


def sentences(words, max_gap=0.8, max_len=45):
    """One line per sentence (or a pause over 0.8 s), so every line starts where a clip can."""
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end_punct = w["w"][-1:] in ".?!"
        pause = nxt is not None and nxt["start"] - w["end"] > max_gap
        if nxt is None or end_punct or pause or len(cur) >= max_len:
            out.append({"start": cur[0]["start"], "end": cur[-1]["end"],
                        "text": " ".join(x["w"] for x in cur)})
            cur = []
    return out


def stamp(t):
    m, s = divmod(t, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:04.1f}" if h else f"{m:02d}:{s:04.1f}"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("video")
    ap.add_argument("--out", default="work")
    ap.add_argument("--from", dest="subs", required=True, help="reference .srt or .vtt; estimated word times")
    a = ap.parse_args()
    need_ffmpeg()
    os.makedirs(a.out, exist_ok=True)
    words, source = from_subtitles(a.subs)
    words = merge_fragments(words)
    sents = sentences(words)
    data = {"source": source, "video": os.path.abspath(a.video), "duration": duration(a.video),
            "words": words, "sentences": sents, "timing_basis": "cue_interpolation",
            "verification_status": "unverified_reference"}
    with open(os.path.join(a.out, "transcript.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    with open(os.path.join(a.out, "transcript.txt"), "w", encoding="utf-8") as fh:
        for s in sents:
            fh.write(f"[{stamp(s['start'])}-{stamp(s['end'])}] {s['text']}\n")
    print(f"{len(words)} words, {len(sents)} lines via {source} -> {a.out}/transcript.json, transcript.txt")


if __name__ == "__main__":
    main()
