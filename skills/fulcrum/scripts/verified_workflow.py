#!/usr/bin/env python3
"""Fulcrum staged transcription pipeline. See references/verified-transcription.md."""
import argparse
import getpass
import json
import os
from pathlib import Path
import sys

from verified import audio, deepgram, workflow, glossary, stages
from verified.policy import PolicyError, load, fingerprint, require, write


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest='command', required=True)
    init = commands.add_parser('init', aliases=['intake'], help='Create an immutable job, without inference or upload')
    init.add_argument('source'); init.add_argument('--job', required=True)
    init.add_argument('--model-dir', default=os.environ.get('FULCRUM_MODEL_DIR', str(Path(__file__).resolve().parents[3] / '.local/models/faster-whisper-small.en'))); init.add_argument('--threshold', type=float, required=True)
    init.add_argument('--audio-stream', type=int)
    init.add_argument('--glossary-mode', choices=['legacy', 'evidence'], default='legacy')
    init.add_argument('--device', choices=['auto', 'cuda', 'cpu'], default='auto')
    init.add_argument('--ffmpeg', default='ffmpeg'); init.add_argument('--ffprobe', default='ffprobe')
    init.add_argument('--context', help='User-supplied metadata/brief JSON; not verified automatically')
    init.add_argument('--unresolved-policy', choices=['review', 'cloud_without_uncertain_terms'], default='review')
    init.add_argument('--max-inspected-seconds', type=float)
    init.add_argument('--cloud-authorized', action='store_true')
    init.add_argument('--authorization-note', default=''); init.add_argument('--budget-usd', type=float)
    init.add_argument('--prior-spend-usd', type=float, default=0)
    init.add_argument('--wallet-baseline-usd', type=float)
    init.add_argument('--project-id')
    for name in ('context', 'local', 'review-template', 'review', 'spot-check', 'observe', 'cloud', 'amend-policy',
                 'billing-status', 'finalize', 'status', 'resume', 'glossary-draft', 'glossary-preview'):
        command = commands.add_parser(name)
        command.add_argument('--job', required=True)
        if name in ('context', 'review', 'observe'):
            command.add_argument('--packet', required=True)
        if name in ('review-template', 'review'):
            command.add_argument('--stage', choices=['local', 'cloud'], required=True)
        if name == 'spot-check':
            command.add_argument('--issue', required=True); command.add_argument('--question', required=True)
            command.add_argument('--center', type=float, required=True)
            command.add_argument('--length', type=float, default=6)
            command.add_argument('--modality', choices=['audio', 'visual', 'both'], default='both')
            command.add_argument('--recheck-of')
        if name == 'observe': command.add_argument('--check-id', required=True)
        if name == 'amend-policy':
            command.add_argument('--unresolved-policy', choices=['review', 'cloud_without_uncertain_terms'], required=True)
            command.add_argument('--reason', required=True)
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == 'intake' and (Path(args.job) / 'config.json').exists():
        existing = workflow.config_for(args.job)
        if (str(Path(args.source).resolve()) != existing['source'] or
                str(Path(args.model_dir).resolve()) != existing['model_dir'] or
                args.threshold != existing['verification_threshold'] or
                args.device != existing['device'] or
                args.glossary_mode != existing.get('glossary_mode', 'legacy') or
                (args.audio_stream is not None and args.audio_stream != existing.get('audio_stream'))):
            raise ValueError('Intake arguments conflict with recorded job; use resume with recorded settings')
        return main(['resume', '--job', args.job])
    if args.command in ('init', 'intake'):
        cloud = dict(authorized=args.cloud_authorized, authorization_note=args.authorization_note,
            budget_usd=args.budget_usd, prior_spend_usd=args.prior_spend_usd,
            reserve_usd_per_minute=.1, project_id=args.project_id)
        if args.wallet_baseline_usd is not None:
            cloud['wallet_baseline_usd'] = args.wallet_baseline_usd
        workflow.initialize(args.source, args.job, args.model_dir, args.threshold, args.device,
            args.ffmpeg, args.ffprobe, load(args.context) if args.context else None,
            args.unresolved_policy, cloud, args.max_inspected_seconds, args.audio_stream, args.glossary_mode)
        print('Job initialized; review context-template.json before local inference. Resume with resume --job JOB.')
        return
    job = Path(args.job).resolve()
    config = workflow.config_for(job)
    if args.command == 'glossary-draft':
        result = glossary.draft(load(job / 'intake.json'))
    elif args.command == 'glossary-preview':
        packet, context = workflow.current_context(job)
        from tokenizers import Tokenizer
        tokenizer = Tokenizer.from_file(str(Path(config['model_dir']) / 'tokenizer.json'))
        require(audio.model_files(config['model_dir']) == config['model_files'], 'Supplied model changed')
        # faster-whisper small.en has a 448-token decoder context.
        budget = 448 // 2 - 1
        result = dict(local=glossary.fit_local(context['terms'], tokenizer, budget), exclusions=context['omitted'],
                      source_sha256=config['source_sha256'], device=config['device'], audio_stream=config.get('audio_stream'))
        if config.get('glossary_mode') == 'evidence':
            result['cloud_intake'] = glossary.select(packet['items'], config, workflow.checks_for(job), load(job / 'intake.json'), target='cloud')
        inputs = dict(config=config, context=context)
        revisions = job / 'glossary-previews'
        revisions.mkdir(exist_ok=True)
        stages.execute(revisions, fingerprint(inputs), inputs, lambda folder: write(folder / 'preview.json', result))
    elif args.command == 'amend-policy':
        result = workflow.amend_unresolved_policy(job, args.unresolved_policy, args.reason)
    elif args.command == 'context':
        result = workflow.accept_context(job, load(args.packet))
    elif args.command == 'resume' and not (job / 'context/current.json').exists():
        result = dict(next_action='Review context-template.json and submit with context --packet')
    elif args.command in ('local', 'resume'):
        _, context = workflow.current_context(job)
        raw = audio.run_local(job, config, context)
        workflow.review_template(job, 'local')
        result = dict(words=len(raw['words']), review_template=str(job / 'local/review-template.json'))
    elif args.command == 'review-template':
        result = str(workflow.review_template(job, args.stage))
    elif args.command == 'review':
        report = workflow.publish_review(job, args.stage, load(args.packet))
        revision = load(job / args.stage / 'review-current.json')['hash']
        result = dict(cloud_ready=report['cloud_ready'], reviewed_segments=report['reviewed_segments'],
            accepted_items=len(report['accepted_item_ids']),
            unresolved_material_regions=len(report['unresolved_material_ids']),
            report=str(job / args.stage / 'reviews' / revision / 'report.json'))
    elif args.command == 'spot-check':
        result = audio.extract_check(job, config, args.issue, args.question, args.center,
                                     args.length, args.modality, args.recheck_of)
    elif args.command == 'observe':
        result = audio.observe_check(job, args.check_id, load(args.packet))
    elif args.command in ('cloud', 'billing-status'):
        # Validate all workflow gates before requesting a credential or doing paid work.
        if args.command == 'cloud': terms, review_hash = workflow.cloud_input(job)
        key = os.environ.get('DEEPGRAM_API_KEY') or getpass.getpass('Deepgram credential (hidden): ')
        client = deepgram.Client(key)
        if args.command == 'billing-status':
            ledger = deepgram.reconcile(job, client)
            result = {k: ledger.get(k) for k in ('status', 'request_id', 'reported_cost_usd', 'billing_status')}
        else:
            response = deepgram.submit(job, config, terms, review_hash, client)
            raw = workflow.normalize_cloud(job, response)
            workflow.review_template(job, 'cloud')
            result = dict(words=len(raw['words']), review_template=str(job / 'cloud/review-template.json'))
    elif args.command == 'finalize':
        handoff = workflow.finalize(job)
        result = dict(render_ready=handoff['render_ready'],
            unresolved_material_regions=len(handoff['unresolved_material_ids']),
            transcript=str(job / 'final/transcript.json'),
            research_handoff=str(job / 'final/research-handoff.json'))
    else:
        result = dict(threshold=config['verification_threshold'], source_sha256=config['source_sha256'],
            stages={name: (job / path).exists() for name, path in [
                ('context', 'context/current.json'), ('local', 'local/raw.json'),
                ('local_review', 'local/review-current.json'), ('cloud', 'cloud/raw.json'),
                ('cloud_review', 'cloud/review-current.json'), ('final', 'final/current.json')]})
    print(json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False))


if __name__ == '__main__':
    try:
        main()
    except (PolicyError, ValueError, FileNotFoundError, KeyError, StopIteration) as error:
        # Credentials never enter command args, manifests, provider errors or output.
        print('Workflow stopped: ' + str(error), file=sys.stderr)
        sys.exit(1)
