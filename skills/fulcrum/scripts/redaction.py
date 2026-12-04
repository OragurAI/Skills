"""Source-bound audio/text redaction and manually selected source-frame masks."""

import copy
import unicodedata
from pathlib import Path

from verified.policy import fingerprint, load, number, require

SCHEMA = "fulcrum.redactions.v1"
POLICY = Path(__file__).resolve().parents[1] / "references/censorship-policy.json"


def policy():
    return load(POLICY)


def token(text):
    # Keep explicit masked spellings literal; never substring/fuzzy-match.
    return (
        unicodedata.normalize("NFKC", text)
        .casefold()
        .strip(".,!?;:\"'\u201c\u201d\u2018\u2019()[]{}")
    )


def scan(words, profile=None):
    profile = profile or policy()
    stream = [token(w["w"]) for w in words]
    candidates = []
    for entry in profile["entries"]:
        if not entry.get("enabled") or entry["action"] == "ignore":
            continue
        for form in entry["forms"]:
            target = [token(w) for w in form.split()]
            for i in range(len(stream) - len(target) + 1):
                if stream[i : i + len(target)] == target:
                    group = words[i : i + len(target)]
                    candidates.append(
                        dict(
                            entry_id=entry["id"],
                            action=entry["action"],
                            first=i,
                            count=len(target),
                            word_ids=[
                                w.get("id", "w%06d" % (i + j))
                                for j, w in enumerate(group)
                            ],
                            text=" ".join(w["w"] for w in group),
                            source_start=group[0].get("start"),
                            source_end=group[-1].get("end"),
                            context=" ".join(
                                w["w"]
                                for w in words[max(0, i - 8) : i + len(target) + 8]
                            ),
                        )
                    )
    # Longest phrase wins; overlapping signals still retained in the final scan separately by entry.
    selected, occupied = [], set()
    for hit in sorted(
        candidates, key=lambda h: (-h["count"], h["first"], h["entry_id"])
    ):
        indices = set(range(hit["first"], hit["first"] + hit["count"]))
        if indices & occupied:
            continue
        hit["id"] = fingerprint(dict(entry=hit["entry_id"], ids=hit["word_ids"]))[:24]
        selected.append(hit)
        occupied.update(indices)
    return sorted(selected, key=lambda h: h["first"])


def transcript_scan(transcript, profile=None):
    profile = profile or policy()
    return dict(
        schema=SCHEMA,
        source_sha256=transcript["source_sha256"],
        transcript_sha256=fingerprint(transcript),
        policy_sha256=fingerprint(profile),
        occurrences=scan(transcript["words"], profile),
        semantic_scan=False,
        next_action="Review selected candidate meaning/context even with zero lexical hits; align original words before editing.",
    )


def binding(bundle):
    original = {k: v for k, v in bundle.items() if k != "redactions"}
    return fingerprint(original)


def mapped(a, b, spans):
    offset = 0.0
    result = []
    for s, e in spans:
        if a < e and b > s:
            result.append([offset + max(a, s) - s, offset + min(b, e) - s])
        offset += e - s
    return result


def compile_manifest(bundle, decisions, dimensions, profile=None):
    profile = profile or policy()
    require(
        bundle.get("caption_ready") is True,
        "Review/alignment required before censorship",
    )
    require("redactions" not in bundle, "Prepare from the original unredacted bundle")
    p = bundle["input"]
    words = bundle["timing"]["words"]
    spans = p["spans"]
    review = decisions.get("context_review", {})
    require(
        review.get("accepted") is True
        and review.get("reviewer")
        and review.get("basis", "").strip(),
        "Candidate context review required even when dictionary has no hits",
    )
    number(
        review.get("confidence"),
        "context review confidence",
        p.get("threshold", 0.8),
        1,
    )
    require(
        review.get("calibrated", False) is False,
        "Context review is not measured accuracy",
    )
    required_rules = {r["id"] for r in profile.get("contextual_rules", [])}
    require(
        set(review.get("rule_ids", [])) == required_rules,
        "Review all contextual policy rules",
    )
    width, height = dimensions
    require(
        all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in dimensions
        ),
        "Invalid source dimensions",
    )
    hits = scan(words, profile)
    resolutions = decisions.get("occurrences", [])
    by_hit = {h["id"]: h for h in resolutions}
    require(
        len(by_hit) == len(resolutions) and set(by_hit) <= {h["id"] for h in hits},
        "Unknown/duplicate occurrence decision",
    )
    selections = copy.deepcopy(decisions.get("selections", []))
    for hit in hits:
        decision = by_hit.get(hit["id"])
        if decision:
            require(
                decision.get("reason", "").strip()
                and decision.get("action") in ("keep", "mute_and_omit"),
                "Occurrence decision requires keep/mute action and reason; reject unsuitable clips before export",
            )
            action = decision["action"]
        else:
            require(
                hit["action"] != "review_context",
                "Unresolved contextual occurrence: " + hit["id"],
            )
            action = hit["action"]
        if action == "mute_and_omit":
            selections.append(
                dict(
                    word_ids=hit["word_ids"],
                    reason=(decision or {}).get(
                        "reason", "Approved editorial profile: " + hit["entry_id"]
                    ),
                )
            )
    # Output metadata is not silently rewritten; explicitly resolve any lexical signal.
    metadata = " ".join(
        str(p["clip"].get(k, "")) for k in ("title", "caption", "hook", "hashtags")
    )
    metadata_hits = scan(
        [dict(w=w, id="m%d" % i) for i, w in enumerate(metadata.split())], profile
    )
    if metadata_hits:
        require(
            decisions.get("metadata_review", {}).get("keep") is True
            and decisions["metadata_review"].get("reason", "").strip(),
            "Resolve output metadata signals or revise/reapprove the clip metadata",
        )
    ids = {w["id"]: i for i, w in enumerate(words)}
    require(len(ids) == len(words), "Duplicate aligned word IDs")
    omitted, intervals, targets = set(), [], []
    pad = number(decisions.get("padding_seconds", 0.02), "mute padding", 0, 0.1)
    fade = number(decisions.get("fade_seconds", 0.008), "mute fade", 0, 0.05)
    for selection in selections:
        keys = selection["word_ids"]
        require(
            keys
            and selection.get("reason", "").strip()
            and all(k in ids for k in keys),
            "Invalid censor selection",
        )
        indices = [ids[k] for k in keys]
        require(
            indices == list(range(indices[0], indices[0] + len(keys))),
            "Censor phrase must use consecutive original words",
        )
        group = [words[i] for i in indices]
        for w in group:
            a = number(w.get("start"), "censor word start")
            b = number(w.get("end"), "censor word end")
            require(
                a < b and mapped(a, b, spans),
                "Censor token needs positive aligned timing inside clip",
            )
        a = min(w["start"] for w in group)
        b = max(w["end"] for w in group)
        neighbors = [
            w for w in words if w["id"] not in keys and w["start"] < b and w["end"] > a
        ]
        require(
            not neighbors or selection.get("allow_overlapping_speech") is True,
            "Censor interval overlaps untargeted speech; review or use explicit overlap acceptance",
        )
        # Spend padding only in available gaps; never consume an adjacent aligned word.
        previous = max(
            (w["end"] for w in words if w["id"] not in keys and w["end"] <= a),
            default=0,
        )
        following = min(
            (w["start"] for w in words if w["id"] not in keys and w["start"] >= b),
            default=p["source_duration"],
        )
        left = max(a - pad, (previous + a) / 2)
        right = min(b + pad, (following + b) / 2)
        output = mapped(left, right, spans)
        intervals.extend(output)
        omitted.update(keys)
        targets.append(
            dict(
                word_ids=keys,
                text=" ".join(w["w"] for w in group),
                source=[a, b],
                padded_source=[left, right],
                output=output,
                reason=selection["reason"],
            )
        )
    merged = []
    for a, b in sorted(intervals):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(b, merged[-1][1])
        else:
            merged.append([a, b])
    masks = []
    for i, m in enumerate(decisions.get("visual_masks", [])):
        a = number(m.get("source_start"), "mask start")
        b = number(m.get("source_end"), "mask end")
        require(
            a < b and a >= spans[0][0] and b <= spans[-1][1] and mapped(a, b, spans),
            "Mask outside clip spans",
        )
        box = m.get("box", [])
        require(
            len(box) == 4
            and all(isinstance(v, int) and not isinstance(v, bool) for v in box),
            "Mask box must contain integer x,y,width,height",
        )
        x, y, w, h = box
        require(
            x >= 0
            and y >= 0
            and w > 0
            and h > 0
            and x + w <= width
            and y + h <= height,
            "Mask box exceeds oriented source frame",
        )
        require(
            m.get("method") in ("blur", "opaque") and m.get("reason", "").strip(),
            "Mask method/reason required",
        )
        masks.append(
            dict(
                id="mask%d" % i,
                source=[a, b],
                output=mapped(a, b, spans),
                box=box,
                method=m["method"],
                reason=m["reason"],
            )
        )
    return dict(
        schema=SCHEMA,
        bundle_sha256=binding(bundle),
        source_sha256=p["source_sha256"],
        transcript_sha256=p["transcript_sha256"],
        spans=spans,
        dimensions=list(dimensions),
        policy_sha256=fingerprint(profile),
        policy=profile,
        decisions_sha256=fingerprint(decisions),
        decisions=decisions,
        omitted_word_ids=[w["id"] for w in words if w["id"] in omitted],
        targets=targets,
        audio_intervals=merged,
        fade_seconds=fade,
        visual_masks=masks,
        audio_method="whole_mix_mute",
        background_preserved=False,
        semantic_visual_scan=False,
        human_verification="pending",
        metadata_hits=metadata_hits,
    )


def validate(manifest, bundle, source_hash=None, dimensions=None):
    require(manifest.get("schema") == SCHEMA, "Unsupported censorship manifest")
    require(
        manifest["bundle_sha256"] == binding(bundle),
        "Censorship caption/source revision changed",
    )
    if source_hash is not None:
        require(manifest["source_sha256"] == source_hash, "Censorship source changed")
    if dimensions is not None:
        require(
            manifest["dimensions"] == list(dimensions),
            "Censorship source dimensions changed",
        )
    original = {k: v for k, v in bundle.items() if k != "redactions"}
    derived = compile_manifest(
        original, manifest["decisions"], manifest["dimensions"], manifest["policy"]
    )
    require(
        fingerprint(derived) == fingerprint(manifest),
        "Censorship manifest/settings changed; prepare a new revision",
    )
    return manifest


def require_for_render(bundle):
    require(
        not bundle["input"].get("censorship_required") or bundle.get("redactions"),
        "Candidate censorship check required: prepare_redactions.py prepare and render with --redactions",
    )
    if bundle.get("redactions"):
        validate(bundle["redactions"], bundle)


def apply(bundle, manifest):
    validate(manifest, bundle)
    result = copy.deepcopy(bundle)
    result["redactions"] = manifest
    return result


def video_filters(label, manifest, s, e, tag):
    """Mask oriented source frames before fit/crop duplicates their pixels."""
    parts = []
    for i, m in enumerate(manifest["visual_masks"]):
        a, b = m["source"]
        lo, hi = max(s, a) - s, min(e, b) - s
        if lo >= hi:
            continue
        x, y, w, h = m["box"]
        out = "red%s_%d" % (tag, i)
        enable = "gte(t,%.9f)*lt(t,%.9f)" % (lo, hi)
        if m["method"] == "opaque":
            parts.append(
                "[%s]drawbox=x=%d:y=%d:w=%d:h=%d:color=black:t=fill:enable='%s'[%s]"
                % (label, x, y, w, h, enable, out)
            )
        else:
            parts.append(
                "[%s]split=2[%s_base][%s_roi];[%s_roi]crop=%d:%d:%d:%d,gblur=sigma=35:steps=3[%s_blur];[%s_base][%s_blur]overlay=%d:%d:enable='%s':shortest=1[%s]"
                % (label, out, out, out, w, h, x, y, out, out, out, x, y, enable, out)
            )
        label = out
    return parts, label


def audio_filter(manifest):
    # Per-sample gain after normalization avoids filter ringing or frame-sized leaks.
    # Ramps fit entirely inside padding, outside every target's acoustic interval.
    gains = []
    for a, b in manifest["audio_intervals"]:
        cores = [
            r
            for target in manifest["targets"]
            for r in mapped(*target["source"], manifest["spans"])
            if r[0] >= a and r[1] <= b
        ]
        guards = [max(0, gap) for s, e in cores for gap in (s - a, b - e)]
        ramp = min([manifest["fade_seconds"]] + guards) if cores else 0
        if ramp > 0:
            gain = (
                "if(lt(t,%.9f),clip((%.9f-t)/%.9f,0,1),"
                "if(lt(t,%.9f),0,clip((t-%.9f)/%.9f,0,1)))"
                % (a + ramp, a + ramp, ramp, b - ramp, b - ramp, ramp)
            )
        else:
            gain = "if(between(t,%.9f,%.9f),0,1)" % (a, b)
        gains.append("(" + gain + ")")
    return "aeval=exprs='val(ch)*%s':c=same" % "*".join(gains) if gains else "anull"


def sidecars(plan, folder, clip_id):
    folder = Path(folder)

    def stamp(t, comma):
        ms = round(t * 1000)
        seconds, ms = divmod(ms, 1000)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        return "%02d:%02d:%02d%s%03d" % (
            hours,
            minutes,
            seconds,
            "," if comma else ".",
            ms,
        )

    for ext, comma in [("srt", True), ("vtt", False)]:
        text = "" if comma else "WEBVTT\n\n"
        for i, g in enumerate(plan["groups"]):
            text += "%s%s --> %s\n%s\n\n" % (
                str(i + 1) + "\n" if comma else "",
                stamp(g["start"], comma),
                stamp(g["end"], comma),
                " ".join(" ".join(line) for line in g["lines"]),
            )
        (folder / ("clip-%s.%s" % (clip_id, ext))).write_text(text, encoding="utf-8")
