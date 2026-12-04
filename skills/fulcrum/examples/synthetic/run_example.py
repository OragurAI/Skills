#!/usr/bin/env python3
"""Generate and validate a self-contained Fulcrum rendering fixture.

The video is an ffmpeg test pattern and its audio is a tone, not speech.
Caption labels are synthetic; this tests import/rendering, not ASR accuracy.
No source video or external download is needed. All outputs go under --out.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
SKILL = HERE.parents[1]


def run(*args):
    result = subprocess.run([str(a) for a in args], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stdout + result.stderr[-3000:])
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', default='work/synthetic-example')
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    source = out / 'source.mp4'
    run('ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i',
        'testsrc2=size=1280x720:rate=30', '-f', 'lavfi', '-i',
        'sine=frequency=300', '-t', '10', '-c:v', 'libx264',
        '-pix_fmt', 'yuv420p', '-c:a', 'aac', source)
    for name in ('clips.json', 'captions.srt'):
        shutil.copyfile(HERE / name, out / name)
    run(sys.executable, SKILL / 'scripts/transcribe.py', source,
        '--from', out / 'captions.srt', '--out', out / 'work')
    command = [sys.executable, SKILL / 'scripts/make_shorts.py',
               out / 'clips.json', '--transcript', out / 'work/transcript.json',
               '--out', out / 'shorts']
    run(*command, '--preview')
    run(*command)
    manifest = json.loads((out / 'shorts/manifest.json').read_text(encoding='utf-8'))
    if len(manifest['clips']) != 3:
        raise RuntimeError('Expected crop, fit and exact-range exports')
    checks = []
    for clip in manifest['clips']:
        metadata = json.loads(run('ffprobe', '-v', 'error', '-show_streams',
                                  '-show_format', '-of', 'json', clip['path']))
        video = next(s for s in metadata['streams'] if s['codec_type'] == 'video')
        if (video['width'], video['height']) != (1080, 1920):
            raise RuntimeError('Incorrect output dimensions')
        if not (out / f"shorts/preview-{clip['id']}.jpg").is_file():
            raise RuntimeError('Missing framing preview')
        run('ffmpeg', '-v', 'error', '-i', clip['path'], '-f', 'null', '-')
        if clip['id'] == '03':
            if clip['selection_mode'] != 'exact_range' or clip['source_spans'] != [[1., 9.]]:
                raise RuntimeError('Exact source interval changed')
            if abs(float(metadata['format']['duration']) - 8.) > 1 / 30:
                raise RuntimeError('Exact output duration differs by more than one frame')
        checks.append({'id': clip['id'], 'framing': clip['framing'],
                       'duration': float(metadata['format']['duration']), 'decode_pass': True})
    result = {'fixture': 'synthetic test pattern and tone; captions are test labels',
              'checks': checks}
    (out / 'verification.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
