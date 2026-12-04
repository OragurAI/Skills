"""Source-clock audio, supplied local model and short supervisor excerpts."""
import importlib.metadata
import json
import os
import subprocess
import time
from pathlib import Path

from .policy import digest, fingerprint, load, number, require, source_check, write


def run(args):
    result = subprocess.run([str(x) for x in args], capture_output=True)
    require(result.returncode == 0, 'ffmpeg/ffprobe failed: ' + result.stderr.decode(errors='replace')[-1500:])
    return result.stdout


def probe(source, ffprobe='ffprobe'):
    return json.loads(run([ffprobe, '-v', 'error', '-show_streams', '-show_format', '-of', 'json', source]))


def pcm(source, ffmpeg='ffmpeg', start=None, length=None, stream='0:a:0'):
    import numpy as np
    args = [ffmpeg, '-v', 'error']
    if start is not None:
        args += ['-ss', start]
    args += ['-i', source]
    if length is not None:
        args += ['-t', length]
    return np.frombuffer(run(args + ['-map', stream, '-vn', '-ar', '16000', '-ac', '1',
                                    '-f', 'f32le', '-']), dtype=np.float32).copy()


def model_files(directory):
    directory = Path(directory)
    result = {}
    for name in ('model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt'):
        require((directory / name).is_file(), 'Missing supplied local model file: ' + name)
        result[name] = digest(directory / name)
    return result


def quality(words, duration):
    invalid, zero, low = [], [], []
    for i, word in enumerate(words):
        a, b = word.get('start'), word.get('end')
        if a is None or b is None:
            invalid.append(i)
        elif not (0 <= a <= b <= duration + .05):
            invalid.append(i)
        elif a == b:
            zero.append(i)
        if word.get('probability', word.get('confidence', 1)) < .6:
            low.append(i)
    gaps = []
    for left, right in zip(words, words[1:]):
        if left.get('end') is not None and right.get('start') is not None and right['start'] - left['end'] > 3:
            gaps.append([left['end'], right['start']])
    return dict(words=len(words), invalid_word_indices=invalid, zero_duration_indices=zero,
                low_asr_confidence_indices=low, gaps_over_3_seconds=gaps,
                native_confidence_is_not_verification=True, timing_is_estimated=True)



def stream_map(config):
    return '0:' + str(config['audio_stream']) if 'audio_stream' in config else '0:a:0'


def select_stream(metadata, index=None):
    tracks = [dict(s, index=s.get('index', i)) for i, s in enumerate(metadata['streams'])
              if s.get('codec_type') == 'audio']
    require(bool(tracks), 'Source has no audio stream')
    if index is None:
        candidates = [s for s in tracks if s.get('tags', {}).get('language') in ('en', 'eng')
                      and not s.get('disposition', {}).get('comment')]
        if len(tracks) == 1:
            candidates = tracks
        require(len(candidates) == 1, 'Select --audio-stream explicitly from audio tracks: ' + str(tracks))
        track = candidates[0]
    else:
        track = next((s for s in tracks if s['index'] == index), None)
        require(track is not None, 'Selected audio stream is missing')
    require(track.get('tags', {}).get('language', 'und') in ('en', 'eng', 'und'),
            'Supplied small.en requires English audio')
    # Keep source seconds aligned across local/cloud/render consumers.
    offset = float(track.get('start_time', 0)) - float(metadata['format'].get('start_time', 0))
    require(abs(offset) < .05, 'Delayed audio track requires source-clock normalization before intake')
    return track


def run_local(job, config, context):
    from . import stages
    job = Path(job)
    if 'audio_stream' not in config:
        return _run_local(job, config, context)
    inputs = dict(config=config, context=context)
    def transcribe(folder):
        # Existing worker owns a local/ namespace; stage it away from published output.
        _run_local(folder, config, context)
        for path in (folder / 'local').iterdir():
            path.rename(folder / path.name)
        (folder / 'local').rmdir()
    source_check(config)
    require(model_files(config['model_dir']) == config['model_files'], 'Supplied model changed')
    folder = stages.execute(job, 'local', inputs, transcribe)
    return load(folder / 'raw.json')

def _run_local(job, config, context):
    from faster_whisper import WhisperModel
    from faster_whisper.vad import VadOptions
    import dataclasses
    import numpy as np
    job = Path(job)
    source_check(config)
    hashes = model_files(config['model_dir'])
    require(hashes == config['model_files'], 'Supplied model changed')
    if (job / 'local/raw.json').exists():
        require(load(job / 'local/run-manifest.json')['context_sha256'] == fingerprint(context),
                'Context changed; use a new job rather than overwrite the baseline')
        return load(job / 'local/raw.json')
    require(not (job / 'local/attempt.json').exists(), 'Local attempt exists; inspect partial output before starting a new job')
    os.environ['HF_HUB_OFFLINE'] = '1'
    handles = []
    cuda_bin = Path(os.environ.get('CUDA_PATH', '')) / 'bin'
    if os.name == 'nt' and cuda_bin.is_dir():
        os.environ['PATH'] = str(cuda_bin) + os.pathsep + os.environ.get('PATH', '')
        handles.append(os.add_dll_directory(str(cuda_bin)))
    write(job / 'local/attempt.json', {'status': 'started', 'context_sha256': fingerprint(context)})

    device = 'cuda' if config['device'] == 'auto' else config['device']
    fallback = None
    started = time.perf_counter()
    try:
        model = WhisperModel(config['model_dir'], device=device, compute_type='float32',
                             cpu_threads=8, num_workers=1, local_files_only=True)
        list(model.transcribe(np.zeros(16000, dtype=np.float32), language='en',
                              temperature=0, beam_size=1, vad_filter=False)[0])
    except Exception as error:
        require(config['device'] == 'auto', 'Explicit local device unavailable: ' + str(error))
        fallback = str(error)
        device = 'cpu'
        print('CUDA initialization failed; using CPU float32.', flush=True)
        model = WhisperModel(config['model_dir'], device=device, compute_type='float32',
                             cpu_threads=8, num_workers=1, local_files_only=True)
    audio = pcm(config['source'], config['ffmpeg'], stream=stream_map(config))
    # faster-whisper truncates prompts at half its model context; trim explicitly.
    budget = model.max_length // 2 - 1
    from .glossary import fit_local
    fitted = fit_local(context['terms'], model.hf_tokenizer, budget)
    chosen = fitted['terms']
    omitted = [row['text'] for row in fitted['omitted']]
    settings = dict(language='en', task='transcribe', beam_size=5, best_of=5, patience=1.,
        temperature=[0., .2, .4, .6, .8, 1.], condition_on_previous_text=True,
        word_timestamps=True, vad_filter=True, hotwords=', '.join(chosen) or None,
        initial_prompt=None)
    vad = dataclasses.asdict(VadOptions()); vad['max_speech_duration_s'] = 'unbounded'
    manifest = dict(model='small.en', model_files=hashes, device=device, compute_type='float32',
        settings=settings, vad_parameters=vad, context_sha256=fingerprint(context),
        local_context_budget=budget, local_context_tokens=len(model.hf_tokenizer.encode(', '.join(chosen)).ids),
        context_terms_omitted=omitted, cuda_fallback=fallback,
        initialization_seconds=time.perf_counter() - started,
        versions={p: importlib.metadata.version(p) for p in ('faster-whisper', 'ctranslate2')})
    write(job / 'local/run-manifest.json', manifest)
    started = time.perf_counter()
    segments, info = model.transcribe(audio, **settings)
    words, rows = [], []
    last = -1
    path = job / 'local/segments.jsonl'
    with path.open('x', encoding='utf-8') as stream:
        for segment in segments:
            lo = len(words)
            for w in segment.words or []:
                words.append(dict(id='w%06d' % len(words), w=w.word.strip(), start=float(w.start),
                    end=float(w.end), probability=float(w.probability), timing_method='local_asr_estimate'))
            row = dict(id='s%05d' % len(rows), start=float(segment.start), end=float(segment.end),
                text=segment.text.strip(), word_start=lo, word_end=len(words),
                temperature=float(segment.temperature), avg_logprob=float(segment.avg_logprob),
                no_speech_prob=float(segment.no_speech_prob))
            rows.append(row); stream.write(json.dumps(row, ensure_ascii=False) + '\n'); stream.flush()
            if int(segment.end // 120) > last:
                print('Local source progress: %.1f / %.1f seconds' % (segment.end, config['duration']), flush=True)
                last = int(segment.end // 120)
    require(bool(words), 'No speech decoded; inspect source and VAD before proceeding')
    result = dict(source='small.en + VAD float32', video=config['source'],
        source_sha256=config['source_sha256'], duration=config['duration'], time_base='original source seconds',
        words=words, segments=rows, text=' '.join(w['w'] for w in words))
    write(job / 'local/raw.json', result)
    write(job / 'local/quality.json', dict(quality(words, config['duration']),
        inference_seconds=time.perf_counter() - started, duration_after_vad=float(info.duration_after_vad)))
    (job / 'local/transcript.txt').write_text('\n'.join('[%0.2f–%0.2f] %s %s' %
        (s['start'], s['end'], s['id'], s['text']) for s in rows) + '\n', encoding='utf-8')
    return result


def excerpt_interval(center, length, duration):
    number(center, 'center', 0, duration)
    number(length, 'excerpt length', 5, 7)
    a = max(0., min(center - length / 2, duration - length))
    return a, min(duration, a + length)


def unique_seconds(checks):
    spans = sorted((c['start'], c['end']) for c in checks)
    total, end = 0., 0.
    for a, b in spans:
        total += max(0., b - max(a, end)); end = max(end, b)
    return total


def extract_check(job, config, issue_id, question, center, length=6., modality='both', recheck_of=None):
    job = Path(job); source_check(config)
    require(bool(issue_id.strip()) and bool(question.strip()), 'Spot check needs issue ID and question')
    require(modality in ('audio', 'visual', 'both'), 'Invalid inspection modality')
    a, b = excerpt_interval(center, length, config['duration'])
    ledger = load(job / 'spot-checks.json') if (job / 'spot-checks.json').exists() else {'checks': []}
    key = fingerprint(dict(source=config['source_sha256'], issue=issue_id, a=a, b=b, modality=modality))[:20]
    for entry in ledger['checks']:
        if entry['id'] == key:
            return entry
    same = [c for c in ledger['checks'] if c['issue_id'] == issue_id]
    if same:
        require(len(same) == 1 and recheck_of == same[0]['id'], 'Only one explicit shifted recheck per issue')
        require(abs(a - same[0]['start']) <= 7, 'Recheck must be adjacent to the original excerpt')
    else:
        require(recheck_of is None, 'Unknown first check for recheck')
    entry = dict(id=key, source_sha256=config['source_sha256'], issue_id=issue_id,
        question=question, start=a, end=b, requested_modality=modality,
        recheck_of=recheck_of, observation=None)
    coverage = unique_seconds(ledger['checks'] + [entry])
    if config.get('max_inspected_seconds') is not None:
        require(coverage <= config['max_inspected_seconds'], 'Configured inspection coverage limit reached')
    folder = job / 'spot-media'; folder.mkdir(exist_ok=True)
    base = folder / key
    args = [config['ffmpeg'], '-n', '-v', 'error', '-ss', a, '-i', config['source'], '-t', b - a]
    if modality in ('audio', 'both'):
        run(args + ['-map', stream_map(config), '-vn', '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', str(base) + '.wav'])
        entry['audio_path'] = str(base) + '.wav'
    if modality in ('visual', 'both'):
        run(args + ['-an', '-c:v', 'libx264', '-preset', 'fast', '-crf', '23', str(base) + '.mp4'])
        run([config['ffmpeg'], '-n', '-v', 'error', '-ss', (a + b) / 2, '-i', config['source'],
             '-frames:v', '1', str(base) + '.jpg'])
        entry['video_path'] = str(base) + '.mp4'; entry['frame_path'] = str(base) + '.jpg'
    ledger['checks'].append(entry)
    ledger.update(unique_source_seconds=coverage,
        total_extracted_seconds=sum(c['end'] - c['start'] for c in ledger['checks']),
        inspection_count=sum(c.get('observation') is not None for c in ledger['checks']),
        full_watch_and_tiling_prohibited=True)
    write(job / 'spot-checks.json', ledger, immutable=False)
    return entry


def observe_check(job, check_id, observation):
    job = Path(job); ledger = load(job / 'spot-checks.json')
    matches = [c for c in ledger['checks'] if c['id'] == check_id]
    require(len(matches) == 1, 'Unknown spot check')
    check = matches[0]
    require(check['observation'] is None, 'Observation is immutable; use an explicit recheck')
    modalities = observation.get('modalities', [])
    require(bool(modalities) and set(modalities) <= {'audio', 'visual'}, 'Declare actually inspected modalities')
    requested = check['requested_modality']
    require(requested == 'both' or set(modalities) <= {requested}, 'Observation uses unextracted modality')
    for field in ('observed_evidence', 'conclusion', 'observer'):
        require(bool(observation.get(field, '').strip()), 'Observation needs ' + field)
    number(observation.get('confidence'), 'observation confidence', 0, 1)
    check['observation'] = observation
    ledger['inspection_count'] = sum(c.get('observation') is not None for c in ledger['checks'])
    ledger['observed_source_window_coverage_seconds'] = unique_seconds([c for c in ledger['checks'] if c.get('observation')])
    ledger['coverage_is_not_playback_duration'] = True
    write(job / 'spot-checks.json', ledger, immutable=False)
    return check
