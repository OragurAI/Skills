#!/usr/bin/env python3
"""Check what this machine can do before making shorts, and say how to fix what's missing.

    python3 scripts/check_setup.py

Required for rendering: ffmpeg and Pillow. The transcription workflow uses supplied
small.en weights, faster-whisper and Deepgram Nova-3. OpenCV is optional.
"""
import argparse, importlib.util, os, platform, shutil, subprocess, sys
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--verified', action='store_true', help='also require the local transcription runtime and supplied weights')
parser.add_argument('--model-dir', default=os.environ.get('FULCRUM_LOCAL_MODEL_DIR'))
args = parser.parse_args()

system = platform.system()
INSTALL_FFMPEG = {"Darwin": "brew install ffmpeg", "Windows": "winget install ffmpeg",
                  "Linux": "sudo apt install ffmpeg   (or your distro's package manager)"}.get(system, "install ffmpeg")
ok = True


def line(status, name, detail):
    print(f"[{status}] {name}: {detail}")


if sys.version_info < (3, 8):
    ok = False
    line("missing", "Python", f"{platform.python_version()}; needs 3.8 or newer")
else:
    line("ok", "Python", platform.python_version())

if shutil.which("ffmpeg") and shutil.which("ffprobe"):
    v = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.split("\n")[0]
    line("ok", "ffmpeg", v.replace("ffmpeg version ", "")[:60])
else:
    ok = False
    line("missing", "ffmpeg", INSTALL_FFMPEG)

if importlib.util.find_spec("PIL"):
    line("ok", "Pillow", "captions")
else:
    ok = False
    line("missing", "Pillow", "pip install pillow")

if importlib.util.find_spec("faster_whisper"):
    line("available", "Local transcription", "faster-whisper; use --verified --model-dir to validate supplied weights")
else:
    line("info", "Local transcription", "install faster-whisper for the staged transcription workflow")
line('info', 'Cloud transcription', 'Nova-3; credential and explicit budget authorization checked at cloud stage')

try:
    import cv2
    cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    line("ok", "OpenCV", "face framing on")
except Exception:
    line("optional", "OpenCV", "pip install opencv-python-headless  (keeps the speaker centred; without it clips use a centre or full-frame layout)")

py = "py" if system == "Windows" else "python3"
if args.verified:
    if sys.version_info < (3, 9) or not importlib.util.find_spec('faster_whisper'):
        ok = False
        line('missing', 'Verified local runtime', 'Python 3.9+ and faster-whisper required')
    missing = [n for n in ('model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt')
               if not args.model_dir or not (Path(args.model_dir) / n).is_file()]
    if missing:
        ok = False
        line('missing', 'Supplied small.en', 'pass --model-dir with all four runtime files')
    else:
        line('ok', 'Supplied model files', 'present; local stage verifies hashes and runs without downloads')
    try:
        import ctranslate2
        kinds = sorted(ctranslate2.get_supported_compute_types('cuda'))
        line('reported', 'CUDA types', ', '.join(kinds) + '; local stage checks actual initialization')
    except Exception:
        line('fallback', 'CUDA', 'CPU float32; no driver/configuration changes needed')
    line('info', 'Verified workflow', 'explicit threshold and review packets required; no inference/upload during setup')
    line('info', 'Deepgram credential', 'environment or hidden prompt at cloud stage; never printed')
print(f"\nReady. Run the scripts with: {py} scripts/verified_workflow.py init --help" if ok else "\nInstall the missing items above, then run this again.")
sys.exit(0 if ok else 1)
