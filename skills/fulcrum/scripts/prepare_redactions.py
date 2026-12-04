#!/usr/bin/env python3
"""Scan final wording or atomically prepare a source-bound censorship revision."""

import argparse
import json
from pathlib import Path
import subprocess

import captioning as cap
import redaction as red
from verified import stages
from verified.policy import digest, fingerprint, load, write


def prepare(bundle_path, decisions_path, source, out, ffprobe="ffprobe"):
    bundle = load(bundle_path)
    decisions = load(decisions_path)
    source_hash = digest(source)
    p = bundle["input"]
    cap.validate_bundle(bundle, source_hash, p["clip"], p["style"], p["fps"])
    meta = json.loads(
        subprocess.check_output(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_streams",
                "-of",
                "json",
                str(source),
            ]
        )
    )["streams"][0]
    rotation = int(meta.get("tags", {}).get("rotate", 0))
    for side in meta.get("side_data_list", []):
        rotation = int(side.get("rotation", rotation))
    dimensions = [meta["width"], meta["height"]]
    if rotation % 180:
        dimensions.reverse()
    manifest = red.compile_manifest(bundle, decisions, dimensions)
    inputs = dict(
        bundle_sha256=red.binding(bundle),
        decisions_sha256=fingerprint(decisions),
        policy_sha256=manifest["policy_sha256"],
        source_sha256=source_hash,
        renderer_schema=red.SCHEMA,
        manifest_sha256=fingerprint(manifest),
    )
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    name = "revision-" + fingerprint(inputs)

    def action(work):
        write(work / "manifest.json", manifest)

    folder = stages.execute(out, name, inputs, action)
    write(
        out / "current.json",
        dict(path=str((folder / "manifest.json").resolve()), inputs=inputs),
        immutable=False,
    )
    return folder / "manifest.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    template = sub.add_parser("template")
    template.add_argument("--bundle", required=True)
    template.add_argument("--out", required=True)
    scan = sub.add_parser("scan")
    scan.add_argument("--transcript", required=True)
    scan.add_argument("--out", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--bundle", required=True)
    p.add_argument("--decisions", required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--ffprobe", default="ffprobe")
    args = parser.parse_args()
    if args.command == "template":
        bundle = load(args.bundle)
        result = dict(
            context_review=dict(
                accepted=False,
                reviewer="",
                confidence=None,
                calibrated=False,
                basis="",
                rule_ids=[r["id"] for r in red.policy()["contextual_rules"]],
            ),
            occurrences=[
                dict(id=h["id"], action=None, reason="")
                for h in red.scan(bundle["timing"]["words"])
                if h["action"] == "review_context"
            ],
            selections=[],
            visual_masks=[],
            padding_seconds=0.02,
            fade_seconds=0.008,
        )
        write(args.out, result)
        print(args.out)
    elif args.command == "scan":
        result = red.transcript_scan(load(args.transcript))
        write(args.out, result)
        print(
            json.dumps(
                dict(occurrences=len(result["occurrences"]), semantic_scan=False)
            )
        )
    else:
        print(prepare(args.bundle, args.decisions, args.source, args.out, args.ffprobe))


if __name__ == "__main__":
    main()
