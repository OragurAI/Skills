"""Nova-3 complete-audio adapter. One paid submission per job; no POST retries."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .audio import probe, run
from .policy import digest, encoded, fingerprint, load, number, require, source_check, write


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Deepgram credential forwarding via redirect is disabled')


class Client:
    def __init__(self, key):
        require(bool(key.strip()), 'Deepgram credential required')
        self.key = key.strip()
        self.opener = urllib.request.build_opener(NoRedirect)

    def request(self, route, data=None, mime=None):
        require(route.startswith('/v1/'), 'Unexpected Deepgram endpoint')
        headers = {'Authorization': 'Token ' + self.key}
        if mime:
            headers['Content-Type'] = mime
        request = urllib.request.Request('https://api.deepgram.com' + route, data=data, headers=headers,
                                         method='POST' if data is not None else 'GET')
        try:
            with self.opener.open(request, timeout=1200 if data is not None else 60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            # Do not persist provider-reflected glossary or credential-bearing URLs.
            error.read()
            raise ValueError('Deepgram HTTP %d; inspect saved attempt before retrying' % error.code) from None
        except urllib.error.URLError:
            raise ValueError('Deepgram transport failure; submission outcome may be ambiguous') from None

    def account(self, project=None):
        if not project:
            projects = self.request('/v1/projects').get('projects', [])
            require(len(projects) == 1, 'Configure project_id for a credential with multiple projects')
            project = projects[0]['project_id']
        balances = self.request('/v1/projects/%s/balances' % urllib.parse.quote(project, safe=''))
        dollars = sum(float(b['amount']) for b in balances.get('balances', [])
                      if str(b.get('units', '')).lower() in ('usd', 'dollar', 'dollars'))
        return project, dollars

    def transcribe(self, params, payload, mime):
        return self.request('/v1/listen?' + urllib.parse.urlencode(params), payload, mime)

    def cost(self, project, request_id):
        details = self.request('/v1/projects/%s/requests/%s' %
            (urllib.parse.quote(project, safe=''), urllib.parse.quote(request_id, safe='')))
        record = details.get('request', details)
        return record.get('response', {}).get('details', {}).get('usd')


def audio_hash(path, config):
    return run([config['ffmpeg'], '-v', 'error', '-i', path, '-map', '0:a:0', '-vn',
                '-c:a', 'pcm_f32le', '-f', 'hash', '-hash', 'sha256', '-']).decode().strip()


def prepare_payload(job, config):
    job = Path(job); source_check(config)
    manifest_path = job / 'cloud/audio-manifest.json'
    if manifest_path.exists():
        manifest = load(manifest_path)
        require(digest(manifest['path']) == manifest['sha256'], 'Prepared cloud audio changed')
        return manifest
    metadata = probe(config['source'], config['ffprobe'])
    source_audio = next(s for i, s in enumerate(metadata['streams']) if s['codec_type'] == 'audio' and ('audio_stream' not in config or s.get('index', i) == config['audio_stream']))
    folder = job / 'cloud'; folder.mkdir(exist_ok=True)
    if source_audio['codec_name'] == 'aac':
        path, mime = folder / 'audio.m4a', 'audio/mp4'
        codec = ['-c:a', 'copy', '-movflags', '+faststart']
    else:
        path, mime = folder / 'audio.wav', 'audio/wav'
        codec = ['-c:a', 'pcm_f32le']
    require(not path.exists(), 'Partial cloud audio exists; inspect it before using a new job')
    run([config['ffmpeg'], '-n', '-v', 'error', '-i', config['source'], '-map', ('0:' + str(config['audio_stream']) if 'audio_stream' in config else '0:a:0'), '-vn'] + codec + [path])
    extracted = probe(path, config['ffprobe'])
    target_audio = next(s for s in extracted['streams'] if s['codec_type'] == 'audio')
    require(source_audio.get('sample_rate') == target_audio.get('sample_rate')
            and source_audio.get('channels') == target_audio.get('channels'), 'Cloud audio format changed')
    duration = float(extracted['format']['duration'])
    require(abs(duration - config['duration']) < .15, 'Cloud payload duration changed')
    original_hash, copied_hash = audio_hash(config['source'], config), audio_hash(path, config)
    require(original_hash == copied_hash, 'Cloud audio decoded PCM does not match source')
    manifest = dict(path=str(path.resolve()), mime=mime, sha256=digest(path), bytes=path.stat().st_size,
        duration=duration, decoded_pcm_sha256=copied_hash, decoded_pcm_identical=True,
        source_sha256=config['source_sha256'])
    write(manifest_path, manifest)
    return manifest


def submit(job, config, approved_terms, review_hash, client, payload=None):
    job = Path(job)
    source_check(config)
    cloud = config['cloud']
    require(cloud.get('authorized') is True, 'Cloud upload is not authorized for this job')
    number(cloud.get('budget_usd'), 'cloud budget', .001)
    terms = approved_terms['terms']
    require(sum(len(t.encode('utf-8')) + 4 for t in terms) <= 500,
            'Approved terms exceed conservative keyterm token bound')
    attempt_path = job / 'cloud/attempt.json'
    if attempt_path.exists():
        attempt = load(attempt_path)
        if attempt.get('status') == 'response_saved':
            require(attempt['review_hash'] == review_hash and attempt['terms_hash'] == fingerprint(approved_terms),
                    'Completed cloud input differs; use a new job for a new condition')
            return load(job / 'cloud/raw-response.json')
        require(False, 'Paid attempt already exists; investigate it, never automatically resubmit')
    payload = payload or prepare_payload(job, config)
    require(payload['source_sha256'] == config['source_sha256'] and payload['decoded_pcm_identical'],
            'Unverified audio payload')
    require(digest(payload['path']) == payload['sha256'], 'Cloud payload hash mismatch')
    project, balance = client.account(cloud.get('project_id'))
    reserve = config['duration'] / 60 * cloud.get('reserve_usd_per_minute', .1)
    prior = cloud.get('prior_spend_usd', 0)
    observed_spend = max(prior, cloud.get('wallet_baseline_usd', balance) - balance)
    require(observed_spend + reserve <= cloud['budget_usd'] and balance >= reserve,
            'Conservative reservation exceeds authorized budget or visible wallet')
    params = [('model', 'nova-3'), ('language', 'en'), ('punctuate', 'true'),
        ('smart_format', 'true'), ('diarize_model', 'latest'), ('utterances', 'true'),
        ('filler_words', 'true'), ('mip_opt_out', 'true'), ('redact_usage', 'true'),
        ('tag', 'fulcrum-verified-context')]
    params.extend(('keyterm', t) for t in terms)
    attempt = dict(status='submitting', review_hash=review_hash, terms_hash=fingerprint(approved_terms),
        parameters=params, payload_sha256=payload['sha256'], reserved_usd=reserve,
        prior_spend_usd=prior, observed_spend_usd=observed_spend,
        budget_usd=cloud['budget_usd'], balance_before_usd=balance,
        project_id=project, credential_saved=False)
    # Exclusive creation reserves the single submission even across competing processes.
    attempt_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with attempt_path.open('xb') as stream:
            stream.write(encoded(attempt))
    except FileExistsError:
        require(False, 'Another process already reserved this paid attempt')
    started = time.perf_counter()
    try:
        response = client.transcribe(params, Path(payload['path']).read_bytes(), payload['mime'])
        write(job / 'cloud/raw-response.json', response)
        attempt.update(status='response_saved', elapsed_seconds=time.perf_counter() - started,
                       request_id=response.get('metadata', {}).get('request_id'))
    except Exception:
        attempt.update(status='failed_or_ambiguous', elapsed_seconds=time.perf_counter() - started)
        write(attempt_path, attempt, immutable=False)
        raise ValueError('Cloud attempt failed or is ambiguous; inspect its ledger before any new submission') from None
    write(attempt_path, attempt, immutable=False)
    try:
        attempt['balance_after_usd'] = client.account(project)[1]
        cost = client.cost(project, attempt['request_id'])
        if cost is not None:
            attempt['reported_cost_usd'] = number(float(cost), 'reported provider charge')
    except Exception:
        attempt['billing_status'] = 'pending; retain full reservation'
    write(attempt_path, attempt, immutable=False)
    return response


def reconcile(job, client):
    """Read-only billing/status recovery, never a transcription retry."""
    job = Path(job); attempt_path = job / 'cloud/attempt.json'; attempt = load(attempt_path)
    project = attempt['project_id']
    attempt['balance_current_usd'] = client.account(project)[1]
    if attempt.get('request_id'):
        cost = client.cost(project, attempt['request_id'])
        if cost is not None:
            attempt['reported_cost_usd'] = number(float(cost), 'reported provider charge')
            attempt['billing_status'] = 'reported'
    write(attempt_path, attempt, immutable=False)
    return attempt
