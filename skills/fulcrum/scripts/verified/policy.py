"""Evidence gates and versioned artifacts; standard library only."""
import copy
import hashlib
import json
import math
import os
from pathlib import Path


class PolicyError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise PolicyError(message)


def number(value, label, minimum=0, maximum=None):
    require(isinstance(value, (float, int)) and not isinstance(value, bool)
            and math.isfinite(value), label + ' must be finite')
    require(value >= minimum and (maximum is None or value <= maximum),
            label + ' is out of range')
    return float(value)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True,
                       allow_nan=False) + '\n').encode('utf-8')


def fingerprint(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def write(path, value, immutable=True):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = encoded(value)
    if immutable:
        try:
            with path.open('xb') as stream:
                stream.write(data)
        except FileExistsError:
            require(path.read_bytes() == data, 'Artifact already exists: ' + str(path))
    else:
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_bytes(data)
        os.replace(str(temporary), str(path))
    return value


def validate_config(config):
    require(config.get('schema_version') == 1, 'Unsupported job schema')
    number(config.get('verification_threshold'), 'verification_threshold', 0, 1)
    require(config.get('unresolved_policy') in ('review', 'cloud_without_uncertain_terms'),
            'Choose review or cloud_without_uncertain_terms')
    require(config.get('local_model') == 'small.en', 'This profile requires supplied small.en')
    require(config.get('compute_type') == 'float32' and config.get('vad') is True,
            'Verified profile requires float32 and VAD')
    require(config.get('device') in ('auto', 'cuda', 'cpu'), 'Invalid local device')
    number(config.get('duration'), 'duration', 0.001)
    cloud = config.get('cloud', {})
    require(isinstance(cloud.get('authorized', False), bool), 'Invalid cloud authorization')
    number(cloud.get('prior_spend_usd', 0), 'prior_spend_usd')
    number(cloud.get('reserve_usd_per_minute', .1), 'reserve_usd_per_minute', .001)
    if cloud.get('wallet_baseline_usd') is not None:
        number(cloud['wallet_baseline_usd'], 'wallet_baseline_usd')
    if cloud.get('authorized'):
        number(cloud.get('budget_usd'), 'budget_usd', .001)
        require(bool(cloud.get('authorization_note', '').strip()), 'Cloud authorization note required')
    cap = config.get('max_inspected_seconds')
    if cap is not None:
        number(cap, 'max_inspected_seconds', 0.001)
    return config


def source_check(config):
    require(digest(config['source']) == config['source_sha256'],
            'Source changed since job initialization')


def interval(item, duration):
    a = number(item.get('start'), 'start')
    b = number(item.get('end'), 'end')
    require(a < b <= duration + .001, 'Source interval is invalid')
    return a, b


def evidence_ok(item, checks, threshold=0):
    scope = item.get('scope')
    require(scope in ('canonical', 'wording', 'timing'), 'Invalid verification scope')
    evidence = item.get('evidence', [])
    require(isinstance(evidence, list), 'Evidence must be a list')
    for entry in evidence:
        if not entry.get('note', '').strip() or entry.get('supports') != scope:
            continue
        if entry.get('kind') == 'human' and entry.get('reviewer'):
            return True
        if scope == 'canonical' and entry.get('kind') == 'reference' and entry.get('uri'):
            return True
        if entry.get('kind') == 'spot_check':
            check = checks.get(entry.get('check_id'), {})
            if check.get('issue_id') != item.get('id'):
                continue
            if scope in ('wording', 'timing'):
                if item.get('start') is None or item.get('end') is None:
                    continue
                if not check.get('start', float('inf')) <= item['start'] < item['end'] <= check.get('end', -1):
                    continue
            observed = check.get('observation') or {}
            if not observed:
                continue
            if number(observed.get('confidence'), 'observation confidence', 0, 1) < threshold:
                continue
            if not observed.get('observed_evidence', '').strip():
                continue
            modalities = observed.get('modalities', [])
            if scope == 'canonical' and 'visual' in modalities:
                return True
            if scope == 'wording' and 'audio' in modalities:
                return True
            if scope == 'timing' and 'audio' in modalities and observed.get('boundary_reviewed') is True:
                return True
    return False


def approved(item, config, checks):
    if item.get('status') not in ('approved', 'human_confirmed'):
        return False
    number(item.get('confidence'), 'verification confidence', 0, 1)
    require(item.get('confidence') >= config['verification_threshold'],
            'Accepted item below user threshold: ' + str(item.get('id')))
    require(item.get('calibrated') is False, 'Verification scores are not calibrated')
    require(bool(item.get('reason', '').strip()) and bool(item.get('reviewer', '').strip()),
            'Accepted item needs reason and reviewer')
    require(item.get('conflicts_resolved') is True, 'Unresolved evidence conflict')
    require(evidence_ok(item, checks, config['verification_threshold']),
            'Evidence does not support scope for ' + str(item.get('id')))
    if item.get('status') == 'human_confirmed':
        require(any(e.get('kind') == 'human' for e in item.get('evidence', [])),
                'human_confirmed needs explicit human evidence')
    return True


def validate_items(items):
    require(isinstance(items, list), 'Review items must be a list')
    ids = [i.get('id') for i in items]
    require(all(isinstance(i, str) and i.strip() for i in ids) and len(set(ids)) == len(ids),
            'Review item IDs must be unique and nonempty')
    for item in items:
        require(item.get('status') in ('approved', 'human_confirmed', 'unchanged', 'uncertain', 'rejected'),
                'Invalid review status')
        require(isinstance(item.get('material'), bool), 'Every review item needs material true/false')


def review(config, raw, packet, checks=None):
    """Validate supervisor decisions; never infer AI verification from ASR output."""
    validate_config(config)
    checks = checks or {}
    require(packet.get('raw_sha256') == fingerprint(raw), 'Review targets stale/wrong raw transcript')
    require(packet.get('complete') is True and bool(packet.get('reviewer')), 'Review is incomplete')
    ids = [s['id'] for s in raw.get('segments', [])]
    coverage = packet.get('reviewed_segment_ids', [])
    require(len(coverage) == len(set(coverage)) and set(coverage) == set(ids),
            'Review must cover all transcript segments (unchanged is not verified)')
    items = packet.get('items', [])
    validate_items(items)
    result = copy.deepcopy(raw)
    result['source'] = raw.get('source', '') + ' / supervisor review'
    accepted, unresolved, replacements = [], [], []
    for item in items:
        if not approved(item, config, checks):
            if item['material'] and item['status'] in ('uncertain', 'unchanged'):
                unresolved.append(item['id'])
            continue
        accepted.append(item)
        if item.get('kind') == 'correction':
            require(item.get('scope') == 'wording', 'Text corrections require spoken-wording evidence')
            a, b = interval(item, config['duration'])
            lo, hi = item.get('word_start'), item.get('word_end')
            require(isinstance(lo, int) and not isinstance(lo, bool) and isinstance(hi, int)
                    and not isinstance(hi, bool) and 0 <= lo < hi <= len(raw['words']),
                    'Correction word indices invalid')
            selected = raw['words'][lo:hi]
            old = ' '.join(w['w'] for w in selected)
            require(old == item.get('original'), 'Correction original text does not match raw words')
            span_start = min(w.get('source_start', w['start']) for w in selected)
            span_end = max(w.get('source_end', w['end']) for w in selected)
            require(a <= span_start + .05 and b >= span_end - .05, 'Correction interval misses its words')
            text = item.get('replacement', '').strip()
            require(bool(text), 'Do not delete speech through a verification correction')
            replacements.append((lo, hi, [{'w': t, 'start': None, 'end': None,
                'source_start': a, 'source_end': b, 'timing_method': 'unresolved_after_correction',
                'correction_id': item['id']} for t in text.split()]))
        else:
            require(item.get('kind') in ('term', 'issue', 'timing'), 'Unknown review item kind')
    replacements.sort()
    require(all(y[0] >= x[1] for x, y in zip(replacements, replacements[1:])),
            'Overlapping corrections')
    for lo, hi, new_words in reversed(replacements):
        result['words'][lo:hi] = new_words
    timed = set()
    for item in accepted:
        if item.get('kind') != 'timing':
            continue
        require(item.get('scope') == 'timing', 'Boundary changes need timing evidence')
        index = item.get('word_index')
        require(isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(result['words'])
                and index not in timed, 'Invalid or repeated post-correction timing index')
        word = result['words'][index]
        require(word['w'] == item.get('word'), 'Timing target does not match post-correction word')
        a, b = interval(item, config['duration'])
        source_a, source_b = word.get('source_start', word['start']), word.get('source_end', word['end'])
        require(source_a is not None and source_b is not None and source_a-.5 <= a < b <= source_b+.5,
                'Verified boundary escapes its original source neighborhood')
        word.update(start=a, end=b, source_start=a, source_end=b, timing_method='verified_boundary',
                    timing_review_id=item['id'])
        timed.add(index)
    if replacements:
        # Original segments remain an audit view, not corrected text/timing.
        result['raw_segments'] = result.pop('segments', [])
        result['segments'] = []
    result['text'] = ' '.join(w['w'] for w in result['words'])
    report = {'verification_threshold': config['verification_threshold'], 'calibrated': False,
        'reviewer': packet['reviewer'], 'reviewed_segments': len(coverage),
        'accepted_item_ids': [i['id'] for i in accepted], 'unresolved_material_ids': unresolved,
        'unchanged_does_not_mean_verified': True,
        'cloud_ready': not unresolved or config['unresolved_policy'] == 'cloud_without_uncertain_terms'}
    return result, report, accepted


def select_terms(items, config, checks=None):
    """Conservative UTF-8 byte bound is stricter than a 500-token limit."""
    validate_items(items)
    candidates = []
    for item in items:
        if item.get('kind') == 'term' and approved(item, config, checks or {}):
            text = item.get('text', '').strip()
            require(bool(text) and not any(c in text for c in '\r\n'), 'Invalid terminology text')
            number(item.get('priority', 0), 'term priority')
            candidates.append(item)
    candidates.sort(key=lambda i: -i.get('priority', 0))
    terms, omitted, seen, used = [], [], set(), 0
    for item in candidates:
        text = item['text'].strip()
        if text.casefold() in seen:
            continue
        seen.add(text.casefold())
        cost = len(text.encode('utf-8')) + 4
        if used + cost > 500:
            omitted.append({'id': item['id'], 'reason': 'conservative_500_byte_token_bound'})
            continue
        used += cost
        terms.append(text)
    return {'terms': terms, 'omitted': omitted, 'conservative_token_upper_bound': used,
            'counter': 'utf8_bytes_plus_4_per_term; conservative, not provider tokenizer'}
