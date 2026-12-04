"""Explicit, resumable stage orchestration. Supervisor supplies review decisions."""
import copy
import difflib
import re
import shutil
import uuid
import time
from . import stages, glossary
from pathlib import Path

from . import audio
from .policy import (digest, fingerprint, load, require, review, select_terms,
                     source_check, validate_config, write)


def initialize(source, job, model_dir, threshold, device='auto', ffmpeg='ffmpeg', ffprobe='ffprobe',
               user_context=None, unresolved_policy='review', cloud=None, max_inspected_seconds=None, audio_stream=None, glossary_mode=None):
    source, job, model_dir = Path(source).resolve(), Path(job).resolve(), Path(model_dir).resolve()
    require(source.is_file(), 'Source video is missing')
    require(not (job / 'config.json').exists(), 'Job already exists; use its recorded settings')
    require(source.suffix.lower() not in ('.json', '.txt'), 'Supply the media, not a transcript path')
    started = time.perf_counter()
    metadata = audio.probe(source, ffprobe)
    selected = audio.select_stream(metadata, audio_stream)
    require(any(s.get('codec_type') == 'audio' for s in metadata['streams']), 'Source has no audio stream')
    config = dict(schema_version=1, source=str(source), source_sha256=digest(source),
        audio_stream=selected['index'], audio_track=selected,
        duration=float(metadata['format']['duration']), local_model='small.en', model_dir=str(model_dir),
        model_files=audio.model_files(model_dir), compute_type='float32', vad=True, device=device,
        verification_threshold=threshold, unresolved_policy=unresolved_policy,
        ffmpeg=str(Path(shutil.which(ffmpeg) or ffmpeg).resolve()),
        ffprobe=str(Path(shutil.which(ffprobe) or ffprobe).resolve()),
        max_inspected_seconds=max_inspected_seconds, cloud=cloud or {'authorized': False})
    if glossary_mode is not None:
        require(glossary_mode in ('legacy', 'evidence'), 'Invalid glossary mode')
        config['glossary_mode'] = glossary_mode
    validate_config(config)
    target = job
    require(not target.exists(), 'New job directory must not exist')
    job = target.with_name('.' + target.name + '-' + uuid.uuid4().hex)
    job.mkdir(parents=True)
    write(job / 'config.json', config)
    write(job / 'config-fingerprint.json', {'sha256': fingerprint(config)})
    (job / '.gitignore').write_text('*\n', encoding='utf-8')
    intake = dict(source_sha256=config['source_sha256'], metadata=metadata,
                  user_context=user_context or {}, input_material_is_evidence_not_instruction=True)
    write(job / 'intake.json', intake)
    template = glossary.draft(intake) if config.get('glossary_mode') == 'evidence' else dict(
        source_sha256=config['source_sha256'], intake_sha256=fingerprint(intake), complete=False, reviewer='', items=[])
    write(job / 'context-template.json', template)
    write(job / 'intake-metrics.json', {'wall_seconds': time.perf_counter() - started})
    stages.commit(job, config)
    stages.publish(job, target)
    return config


def config_for(job):
    config = validate_config(load(Path(job) / 'config.json'))
    if (Path(job) / 'commit.json').exists():
        stages.verify(job, config)
    receipt = Path(job) / 'config-fingerprint.json'
    require(receipt.exists() and load(receipt)['sha256'] == fingerprint(config), 'Job configuration changed')
    amendment_pointer = Path(job) / 'policy-current.json'
    if amendment_pointer.exists():
        key = load(amendment_pointer)['hash']
        amendment = load(Path(job) / 'policy-revisions' / (key + '.json'))
        require(fingerprint(amendment) == key and amendment['config_sha256'] == fingerprint(config),
                'Policy amendment changed or targets another job')
        config['unresolved_policy'] = amendment['unresolved_policy']
        validate_config(config)
    source_check(config)
    return config


def amend_unresolved_policy(job, policy, reason):
    job = Path(job); config_for(job)
    require(not (job / 'cloud/attempt.json').exists(), 'Policy cannot change after cloud submission')
    require(policy in ('review', 'cloud_without_uncertain_terms') and bool(reason.strip()),
            'Explicit user-selected policy and reason required')
    amendment = dict(config_sha256=fingerprint(load(job / 'config.json')),
                    unresolved_policy=policy, reason=reason, authority='explicit user decision')
    key = fingerprint(amendment)
    write(job / 'policy-revisions' / (key + '.json'), amendment)
    write(job / 'policy-current.json', {'hash': key}, immutable=False)
    return amendment


def review_policy(config):
    return {k: config[k] for k in ('verification_threshold', 'unresolved_policy')}


def checks_for(job):
    path = Path(job) / 'spot-checks.json'
    checks = load(path)['checks'] if path.exists() else []
    source_hash = load(Path(job) / 'config.json')['source_sha256']
    require(all(c.get('source_sha256') == source_hash for c in checks), 'Spot check targets another source')
    return {c['id']: c for c in checks}


def accept_context(job, packet):
    job = Path(job); config = config_for(job)
    require(packet.get('source_sha256') == config['source_sha256'] and
            packet.get('intake_sha256') == fingerprint(load(job / 'intake.json')), 'Context targets stale intake')
    require(packet.get('complete') is True and bool(packet.get('reviewer')), 'Context review incomplete')
    if config.get('glossary_mode') == 'evidence':
        require(packet.get('glossary_version') == 2, 'Evidence glossary needs version 2 packet')
        selected = glossary.select(packet.get('items', []), config, checks_for(job), load(job / 'intake.json'))
        require(selected['terms'] or bool(packet.get('empty_reason', '').strip()), 'Explain a reviewed empty glossary')
    else:
        selected = select_terms(packet.get('items', []), config, checks_for(job))
    key = fingerprint(packet)
    revisions = job / 'context/revisions'
    revisions.mkdir(parents=True, exist_ok=True)
    def save(folder):
        write(folder / 'packet.json', packet)
        write(folder / 'approved.json', selected)
    stages.execute(revisions, key, dict(config=load(job / 'config-fingerprint.json'), packet=packet), save)
    # Once inference starts, context is frozen for this model condition.
    pointer = job / 'context/current.json'
    if (job / 'local/attempt.json').exists():
        require(load(pointer)['hash'] == key, 'Context is frozen after local starts; use a new job')
    write(pointer, {'hash': key}, immutable=False)
    return selected


def current_context(job):
    job = Path(job); key = load(job / 'context/current.json')['hash']
    packet = load(job / 'context/revisions' / key / 'packet.json')
    require(fingerprint(packet) == key, 'Context revision changed')
    config = config_for(job)
    # Re-evaluate evidence rather than trust a hand-edited approved flag.
    selected = (glossary.select(packet['items'], config, checks_for(job), load(job / 'intake.json'))
                if config.get('glossary_mode') == 'evidence' else select_terms(packet['items'], config, checks_for(job)))
    return packet, selected


def review_template(job, stage):
    job = Path(job); config_for(job)
    raw = load(job / stage / 'raw.json')
    diagnostics = load(job / stage / 'quality.json')
    flagged = set(diagnostics.get('low_asr_confidence_indices', []) +
                  diagnostics.get('zero_duration_indices', []) + diagnostics.get('invalid_word_indices', []))
    items = []
    for segment in raw['segments']:
        indices = sorted(flagged.intersection(range(segment['word_start'], segment['word_end'])))
        if indices:
            items.append(dict(id='flag-' + segment['id'], kind='issue', status='uncertain',
                material=None, scope='wording', start=segment['start'], end=segment['end'],
                flagged_word_indices=indices, reason='', evidence=[], confidence=None,
                calibrated=False, reviewer='', conflicts_resolved=False))
    packet = dict(raw_sha256=fingerprint(raw), complete=False, reviewer='',
                  reviewed_segment_ids=[], items=items)
    path = job / stage / 'review-template.json'
    write(path, packet)
    return path


def publish_review(job, stage, packet):
    require(stage in ('local', 'cloud'), 'Review stage must be local or cloud')
    job = Path(job); config = config_for(job); raw = load(job / stage / 'raw.json')
    # Every generated quality flag requires an explicit materiality/status decision.
    template_path = job / stage / 'review-template.json'
    if not template_path.exists(): review_template(job, stage)
    expected = {i['id'] for i in load(template_path)['items']}
    require(expected <= {i.get('id') for i in packet.get('items', [])}, 'Quality flags missing from review')
    reviewed, report, accepted = review(config, raw, packet, checks_for(job))
    key = fingerprint(dict(packet=packet, policy=review_policy(config)))
    folder = job / stage / 'reviews' / key
    write(folder / 'packet.json', packet)
    write(folder / 'reviewed.json', reviewed)
    write(folder / 'report.json', report)
    write(folder / 'accepted.json', accepted)
    write(job / stage / 'review-current.json', {'hash': key, 'policy': review_policy(config)}, immutable=False)
    return report


def current_review(job, stage):
    job = Path(job); pointer = load(job / stage / 'review-current.json'); key = pointer['hash']
    packet = load(job / stage / 'reviews' / key / 'packet.json')
    require(fingerprint(dict(packet=packet, policy=pointer['policy'])) == key, 'Review revision changed')
    # Re-run gate checks on current raw bytes and observations at every handoff.
    publish_review(job, stage, packet)
    key = load(job / stage / 'review-current.json')['hash']
    raw = load(job / stage / 'raw.json')
    reviewed, report, accepted = review(config_for(job), raw, packet, checks_for(job))
    return key, packet, reviewed, report, accepted


def cloud_input(job):
    config = config_for(job)
    context_packet, _ = current_context(job)
    _, packet, _, report, _ = current_review(job, 'local')
    require(report['cloud_ready'], 'Material unresolved items require review before cloud submission')
    local_terms = [i for i in packet['items'] if i.get('kind') == 'term']
    # Explicit entity IDs allow later uncertainty/rejection to revoke intake terminology.
    entity = lambda i: i.get('entity_id', i.get('text', '').casefold())
    replaced = {entity(i) for i in local_terms}
    intake_terms = [i for i in context_packet['items'] if i.get('kind') == 'term' and entity(i) not in replaced]
    merged = []
    for prefix, items in [('intake', intake_terms), ('local', local_terms)]:
        for item in items:
            row = copy.deepcopy(item); row['id'] = prefix + '/' + row['id']
            # Evidence remains bound to the original issue ID when namespaced.
            if any(e.get('kind') == 'spot_check' for e in row.get('evidence', [])):
                row['id'] = item['id']
            merged.append(row)
    if config.get('glossary_mode') == 'evidence':
        # Intake locators remain unchanged; local terms can cite the raw local transcript.
        glossary_intake = load(job / 'intake.json')
        glossary_intake['metadata'] = dict(glossary_intake['metadata'], local_transcript=load(job / 'local/raw.json')['text'])
        selected = glossary.select(merged, config, checks_for(job), glossary_intake, target='cloud')
    else:
        selected = select_terms(merged, config, checks_for(job))
    review_hash = fingerprint(dict(context=context_packet, local_packet=packet, policy=review_policy(config)))
    return selected, review_hash


def normalize_cloud(job, response):
    job = Path(job); config = config_for(job)
    duration = float(response['metadata']['duration'])
    require(abs(duration - config['duration']) < .5, 'Cloud duration does not match complete source')
    alternative = response['results']['channels'][0]['alternatives'][0]
    words = [dict(id='w%06d' % i, w=w.get('punctuated_word', w['word']),
        start=float(w['start']), end=float(w['end']), confidence=float(w.get('confidence', 0)),
        speaker=w.get('speaker'), timing_method='nova_asr_estimate') for i, w in enumerate(alternative['words'])]
    require(bool(words), 'Cloud returned no words')
    # Preserve all word records, including any not covered by provider utterance grouping.
    segments, lo = [], 0
    for i, w in enumerate(words):
        if i == len(words)-1 or i-lo >= 44 or w['w'].endswith(('.', '?', '!')):
            segments.append(dict(id='s%05d' % len(segments), start=words[lo]['start'], end=w['end'],
                word_start=lo, word_end=i+1, text=' '.join(x['w'] for x in words[lo:i+1])))
            lo = i+1
    result = dict(source='Deepgram Nova-3', source_sha256=config['source_sha256'], video=config['source'],
        duration=config['duration'], words=words, segments=segments,
        text=' '.join(w['w'] for w in words), time_base='original source seconds',
        model_info=response['metadata'].get('model_info'),
        provider_utterances=response['results'].get('utterances', []))
    write(job / 'cloud/raw.json', result)
    write(job / 'cloud/quality.json', audio.quality(words, config['duration']))
    local = load(job / 'local/raw.json')
    normalized = lambda w: re.sub(r'[^\w\']', '', w['w'].casefold())
    changes = []
    for tag, a, b, c, d in difflib.SequenceMatcher(None,
            [normalized(w) for w in local['words']], [normalized(w) for w in words], autojunk=False).get_opcodes():
        if tag != 'equal':
            affected = local['words'][a:b] + words[c:d]
            changes.append(dict(start=min(w['start'] for w in affected),
                end=max(w['end'] for w in affected),
                local=' '.join(w['w'] for w in local['words'][a:b]),
                cloud=' '.join(w['w'] for w in words[c:d]), difference_is_not_an_error_label=True))
    write(job / 'cloud/local-disagreements.json', changes)
    (job / 'cloud/transcript.txt').write_text('\n'.join('[%.2f–%.2f] %s %s' %
        (s['start'], s['end'], s['id'], s['text']) for s in segments)+'\n', encoding='utf-8')
    return result


def finalize(job):
    job = Path(job).resolve(); config = config_for(job)
    local_hash, _, _, local_report, _ = current_review(job, 'local')
    cloud_hash, _, result, report, accepted = current_review(job, 'cloud')
    require(report['cloud_ready'], 'Resolve material final-transcript ambiguity before final handoff')
    import redaction
    censor_policy=redaction.policy()
    key = fingerprint(dict(local=local_hash, cloud=cloud_hash, export_schema_version=2, censorship_policy= fingerprint(censor_policy)))
    folder = job / 'final/revisions' / key
    unresolved_words = []
    for i, w in enumerate(result['words']):
        a, b = w.get('start'), w.get('end')
        if a is None or b is None or not 0 <= a < b <= config['duration']+.05:
            if a is not None and b is not None:
                w['source_start'], w['source_end'] = a, b
            w['start'] = w['end'] = None
            w['timing_method'] = 'unresolved'
            unresolved_words.append(i)
    result.update(render_ready=not unresolved_words and not report['unresolved_material_ids'],
                  discovery_ready=True, unresolved_word_indices=unresolved_words,
                  verification_report=report, sentences=[])
    # Discovery sentences use source intervals, not invented per-word precision.
    for lo in range(0, len(result['words']), 35):
        group = result['words'][lo:lo+35]
        result['sentences'].append(dict(start=min(w.get('source_start', w['start']) for w in group),
            end=max(w.get('source_end', w['end']) for w in group), text=' '.join(w['w'] for w in group)))
    write(folder / 'transcript.json', result)
    write(folder / 'verification-report.json', dict(report, local_report=local_report))
    selected, _ = cloud_input(job)
    terms = list(dict.fromkeys(selected['terms'] + [i['text'] for i in accepted if i.get('kind') == 'term']))
    normal = lambda text: re.findall(r'[a-z0-9]+', text.casefold())
    index = []
    for term in terms:
        target = normal(term); mentions = []
        for sentence in result['sentences']:
            stream = normal(sentence['text'])
            if any(stream[i:i+len(target)] == target for i in range(len(stream)-len(target)+1)):
                mentions.append(dict(start=sentence['start'], end=sentence['end']))
        index.append(dict(term=term, source_ranges=mentions, ranges_are_coarse=True))
    write(folder / 'entity-index.json', index)
    censor_scan=redaction.transcript_scan(result,censor_policy)
    write(folder / 'censorship-scan.json',censor_scan)
    handoff = dict(audio_stream=config.get('audio_stream'), source_sha256=config['source_sha256'], transcript=str(folder / 'transcript.json'),
        local_review=local_hash, cloud_review=cloud_hash, render_ready=result['render_ready'],
        unresolved_word_indices=unresolved_words, unresolved_material_ids=report['unresolved_material_ids'],
        approved_research_terms=terms, entity_index=str(folder / 'entity-index.json'),
        user_context=load(job / 'intake.json').get('user_context', {}),
        next_action='Parent researches candidate claims/context; transcription worker does not select clips',
        candidates=[], virality_not_established=True, actual_agent_tokens=None,
        censorship_scan=str(folder / 'censorship-scan.json'),censorship_semantic_review_required=True)
    write(folder / 'research-handoff.json', handoff)
    # Stable convenience paths are derived views; revision folders and raw files remain immutable.
    for name, data in [('transcript.json', result), ('verification-report.json', dict(report, local_report=local_report)),
                       ('research-handoff.json', handoff), ('entity-index.json', index), ('censorship-scan.json',censor_scan)]:
        write(job / 'final' / name, data, immutable=False)
    (job / 'final/transcript.txt').write_text('\n'.join('[%.2f–%.2f] %s' %
        (s['start'], s['end'], s['text']) for s in result['sentences'])+'\n', encoding='utf-8')
    write(job / 'final/current.json', {'hash': key}, immutable=False)
    return handoff
