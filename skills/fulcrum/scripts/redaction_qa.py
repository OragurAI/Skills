#!/usr/bin/env python3
"""Check encoded mute intervals and sampled source-frame masks; human review still required."""

import argparse
import io
from pathlib import Path
import subprocess
import tempfile

import captioning as cap
import make_shorts as render
import redaction as red
from verified.policy import digest, fingerprint, load, require, write


def run(args):
    return subprocess.check_output([str(x) for x in args], stderr=subprocess.PIPE)


def check(job, out, ffmpeg="ffmpeg"):
    import numpy as np
    from PIL import Image

    job, out = Path(job), Path(out)
    index = load(job / "index.json")
    exports = load(out / "manifest.json")
    source = index["source"]
    source_hash = digest(source)
    results = []

    def pcm(path, a, b, stream="a:0"):
        return np.frombuffer(
            run(
                [
                    ffmpeg,
                    "-v",
                    "error",
                    "-ss",
                    str(a),
                    "-i",
                    path,
                    "-t",
                    str(b - a),
                    "-map",
                    "0:" + str(stream),
                    "-vn",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-f",
                    "f32le",
                    "-",
                ]
            ),
            dtype=np.float32,
        ).reshape(-1, 2)

    def frame(path, t, graph=None):
        args = [ffmpeg, "-v", "error", "-ss", str(t), "-i", path]
        if graph:
            args += ["-filter_complex", graph, "-map", "[qa_out]"]
        return np.array(
            Image.open(
                io.BytesIO(
                    run(
                        args
                        + ["-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"]
                    )
                )
            ).convert("RGB")
        ).astype(float)

    for item in exports["clips"]:
        if not item.get("redactions"):
            continue
        original = load(index["clips"][item["id"]])
        bundle = load(item["redactions"]["bundle_path"])
        m = bundle["redactions"]
        red.validate(m, original, source_hash)
        require(
            fingerprint(bundle) == item["captions"]["bundle_sha256"],
            "Rendered caption/censorship binding changed",
        )
        require(
            fingerprint(m) == item["redactions"]["manifest_sha256"],
            "Rendered censorship manifest changed",
        )
        plan = cap.layout(bundle)
        require(
            not set(m["omitted_word_ids"]) & set(plan["word_ids"]),
            "Omitted token leaked into burned-caption plan",
        )
        with tempfile.TemporaryDirectory() as temp:
            red.sidecars(plan, temp, item["id"])
            for ext in ["srt", "vtt"]:
                name = "clip-%s.%s" % (item["id"], ext)
                require(
                    (out / name).read_bytes() == (Path(temp) / name).read_bytes(),
                    "Exported caption sidecar differs from redacted plan",
                )
        audio = []
        for target in m["targets"]:
            for a, b in red.mapped(*target["source"], m["spans"]):
                values = pcm(item["path"], a, b)
                require(values.size > 0, "No decoded samples in censored word interval")
                peak = float(np.abs(values).max())
                rms = float(np.sqrt(np.mean(values**2)))
                require(
                    peak < 0.001 and rms < 0.0003,
                    "Encoded audio leaks into censored aligned word interval",
                )
                audio.append(
                    dict(
                        word_ids=target["word_ids"],
                        output_interval=[a, b],
                        peak=peak,
                        rms=rms,
                    )
                )
        anchors = []
        length = bundle["input"]["duration"]
        for fraction in [0.15, 0.55, 0.85]:
            a = length * fraction
            b = min(a + 0.4, length)
            if any(a < e + 0.1 and b > s - 0.1 for s, e in m["audio_intervals"]):
                continue
            offset = 0
            for s, e in m["spans"]:
                if offset <= a and b <= offset + e - s:
                    actual = pcm(item["path"], a, b)
                    reference = pcm(
                        source,
                        s + a - offset,
                        s + b - offset,
                        bundle["input"].get(
                            "audio_stream",
                            bundle["input"]["style"].get("audio_stream", "a:0"),
                        ),
                    )
                    count = min(len(actual), len(reference))
                    actual = actual[:count].mean(axis=1)
                    reference = reference[:count].mean(axis=1)
                    best = 0.0
                    for shift in range(-1600, 1601, 8):
                        x = actual[
                            max(shift, 0) : min(len(actual), len(actual) + shift)
                        ]
                        y = reference[
                            max(-shift, 0) : min(len(reference), len(reference) - shift)
                        ]
                        if len(x) > 200 and np.std(x) > 1e-6 and np.std(y) > 1e-6:
                            best = max(best, float(np.corrcoef(x, y)[0, 1]))
                    require(
                        best > 0.85, "Uncensored source audio correspondence failed"
                    )
                    anchors.append(dict(output_time=a, best_correlation=best))
                    break
                offset += e - s
        masks = []
        p = bundle["input"]
        clip = p["clip"]
        width, height = m["dimensions"]
        kind, focus = render.choose_frame(clip, width, height, source)
        zoom = float(clip.get("zoom", 1.1 if kind == "crop" else 1.0))
        for mask in m["visual_masks"]:
            for a, b in mask["output"]:
                for t in [
                    a + min(0.15, (b - a) / 4),
                    (a + b) / 2,
                    b - min(0.15, (b - a) / 4),
                ]:
                    offset = 0
                    for i, (s, e) in enumerate(m["spans"]):
                        if offset <= t < offset + e - s:
                            source_t = s + t - offset
                            break
                        offset += e - s
                    z = zoom * (1.12 if kind == "crop" and i % 2 else 1.0)
                    prefix = "[0:v]setpts=PTS-STARTPTS[src];"
                    filters, label = red.video_filters(
                        "src", m, source_t, source_t + 1.0, "qa"
                    )
                    tail = (
                        render.frame_filter(kind, focus, width, height, z, "qa")
                        + ",format=yuv420p[qa_out]"
                    )
                    expected_frame = frame(
                        source,
                        source_t,
                        prefix
                        + ";".join(filters)
                        + (";" if filters else "")
                        + "["
                        + label
                        + "]"
                        + tail,
                    )
                    unmasked = frame(source, source_t, prefix + "[src]" + tail)
                    actual = frame(item["path"], t)
                    changed = np.mean(np.abs(expected_frame - unmasked), axis=2) > 10
                    for group in plan["groups"]:
                        x0, y0, x1, y1 = map(int, group["bounds"])
                        changed[y0:y1, x0:x1] = False
                    if plan["hook"]:
                        x0, y0, x1, y1 = map(int, plan["hook"]["bounds"])
                        changed[y0:y1, x0:x1] = False
                    require(
                        int(changed.sum()) > 100,
                        "Mask effect too small to verify automatically",
                    )
                    error = float(
                        np.abs(actual[changed] - expected_frame[changed]).mean()
                    )
                    original_error = float(
                        np.abs(actual[changed] - unmasked[changed]).mean()
                    )
                    require(
                        error < 20 and error < original_error * 0.8,
                        "Decoded mask differs from source-bound mask plan",
                    )
                    masks.append(
                        dict(
                            mask_id=mask["id"],
                            output_time=t,
                            masked_pixel_count=int(changed.sum()),
                            expected_mask_mae=error,
                            unmasked_source_mae=original_error,
                        )
                    )
        results.append(
            dict(
                id=item["id"],
                file_sha256=digest(item["path"]),
                audio=audio,
                unmuted_source_anchors=anchors,
                visual_samples=masks,
                omitted_word_ids=m["omitted_word_ids"],
                sidecars_match=True,
                background_preserved=m["background_preserved"],
                human_verification="pending",
            )
        )
    require(results, "No censorship exports found")
    report = dict(
        schema=red.SCHEMA,
        clips=results,
        semantic_visual_scan=False,
        scope="Encoded aligned mute intervals, unchanged audio anchors, derived caption sidecars and sampled mask transport; no speech-boundary or platform-compliance guarantee",
    )
    write(out / "censorship-qa.json", report, immutable=False)
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--job", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    args = ap.parse_args()
    result = check(args.job, args.out, args.ffmpeg)
    import json

    print(
        json.dumps(
            dict(
                clips=len(result["clips"]),
                checks_passed=True,
                human_verification="pending",
            )
        )
    )
