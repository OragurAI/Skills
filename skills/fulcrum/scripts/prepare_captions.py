#!/usr/bin/env python3
"""Prepare source-bound, clip-scoped caption candidates before the final encode."""
import argparse
import copy
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import captioning as cap
from verified.policy import PolicyError, digest, fingerprint, load, require, write


def initialize(spec_path, workflow_job, out, ffprobe):
    job = Path(workflow_job).resolve(); out = Path(out).resolve()
    spec_path = Path(spec_path).resolve(); spec = load(spec_path)
    source = (spec_path.parent / spec['video']).resolve()
    final = load(job / 'final/transcript.json'); handoff = load(job / 'final/research-handoff.json')
    pointer = load(job / 'cloud/review-current.json')
    require(pointer['hash'] == handoff['cloud_review'], 'Final transcript review is stale')
    packet = load(job / 'cloud/reviews' / pointer['hash'] / 'packet.json')
    require(fingerprint(dict(packet=packet, policy=pointer['policy'])) == pointer['hash'], 'Source review changed')
    source_hash = digest(source)
    require(source_hash == handoff['source_sha256'], 'Wrong source for caption workflow')
    probe = json.loads(subprocess.check_output([ffprobe,'-v','error','-show_streams','-of','json',str(source)]))
    video = next(s for s in probe['streams'] if s['codec_type']=='video')
    from fractions import Fraction
    fps = video['r_frame_rate'] if 23.5<=float(Fraction(video['r_frame_rate']))<=60.5 else '30'
    audio_stream = load(job / 'config.json').get('audio_stream')
    spec.setdefault('style', {})['text_overlays'] = True
    if audio_stream is not None:
        spec['style']['audio_stream'] = audio_stream
    spec['video'] = str(source)
    for clip in spec['clips']: clip['id']=str(clip['id']).zfill(2)
    write(out/'clips.json', spec)
    index = dict(schema=cap.SCHEMA, source=str(source), source_sha256=source_hash,
                 transcript=str(job/'final/transcript.json'), transcript_sha256=digest(job/'final/transcript.json'),
                 workflow_job=str(job),workflow_review=pointer['hash'], clips={})
    for clip in spec['clips']:
        p=cap.prepare(clip,final,packet['items'],source_hash,fps,spec['style'])
        p['censorship_required'] = True
        import redaction
        write(out/clip['id']/'censorship-scan.json',dict(
            policy_sha256=fingerprint(redaction.policy()),occurrences=redaction.scan(p['words']),
            semantic_review_required=True))
        if audio_stream is not None:
            p['audio_stream'] = audio_stream
        write(out/clip['id']/'input.json',p)
        index['clips'][clip['id']]=str(out/clip['id']/'bundle.json')
    write(out/'index.json', index)
    (out/'.gitignore').write_text('*\n',encoding='utf-8')
    return dict(clips=list(index['clips']), next_stage='align each clip, then explicit review')


def align(folder, source, model_dir, ffmpeg):
    folder=Path(folder); p=load(folder/'input.json'); model_dir=Path(model_dir).resolve()
    require(digest(source)==p['source_sha256'],'Source changed before alignment')
    files=('model.safetensors','config.json','preprocessor_config.json','tokenizer_config.json','vocab.json')
    require(all((model_dir/n).is_file() for n in files),'Incomplete local English alignment model')
    hashes={n:digest(model_dir/n) for n in files}
    config=dict(input_sha256=fingerprint(p),model_files=hashes,backend='whisperx-3.3.4',device='cpu',
                compute_type='float32',interpolation='ignore',threads=8)
    target=folder/'timing.json'
    if target.exists():
        prior=load(target); require(prior['configuration']==config,'Alignment configuration changed; use a new job')
        return dict(cached=True,words=len(prior['words']))
    os.environ['HF_HUB_OFFLINE']='1'; os.environ['TRANSFORMERS_OFFLINE']='1'
    import numpy as np
    import torch
    import whisperx
    torch.set_num_threads(8)
    start=time.monotonic()
    model, metadata=whisperx.load_align_model('en','cpu',model_name=str(model_dir))
    model.eval()
    # Decode one bounded source window; no re-encoding and no timestamp reset ambiguity.
    a=max(0,min(w['estimate_start'] for w in p['words'])-1)
    b=max(w['estimate_end'] for w in p['words'])+1
    audio=np.frombuffer(subprocess.check_output([ffmpeg,'-v','error','-ss',str(a),'-i',str(source),
        '-t',str(b-a),'-map',('0:' + str(p['audio_stream']) if 'audio_stream' in p else '0:a:0'),'-vn','-ar','16000','-ac','1','-f','f32le','-']),dtype=np.float32).copy()
    segments=[]; current=[]
    for i,w in enumerate(p['words']):
        current.append(w)
        if len(current)>=20 or w['w'][-1:] in '.?!' or i==len(p['words'])-1:
            segments.append(dict(start=max(0,current[0]['estimate_start']-a-.10),
                end=min(len(audio)/16000,current[-1]['estimate_end']-a+.10),
                text=' '.join(x['w'] for x in current)))
            current=[]
    result=whisperx.align(segments,model,metadata,audio,'cpu',interpolate_method='ignore',
                         return_char_alignments=False,print_progress=False)
    aligned=[w for segment in result['segments'] for w in segment['words']]
    require(len(aligned)==len(p['words']),'Alignment lost tokens; keep unresolved rather than guessing mappings')
    rows=[]
    for original,w in zip(p['words'],aligned):
        require(w['word']==original['w'],'Alignment changed token identity')
        row=copy.deepcopy(original)
        row.update(start=a+w['start'] if w.get('start') is not None else None,
                   end=a+w['end'] if w.get('end') is not None else None,
                   alignment_score=w.get('score'),timing_method='forced_aligned_estimate')
        rows.append(row)
    versions={n:importlib.metadata.version(n) for n in ('torch','torchaudio','transformers','whisperx')}
    write(target,dict(configuration=config,versions=versions,seconds=time.monotonic()-start,
                      words=rows,source_window=[a,b],scores_are_calibrated=False))
    write(folder/'review-template.json',cap.review_template(p,load(target)))
    return dict(words=len(rows),unresolved=sum(w['start'] is None or w['end'] is None for w in rows),
                seconds=round(time.monotonic()-start,2))


def approve(folder, packet_path):
    folder=Path(folder); p=load(folder/'input.json'); timing=load(folder/'timing.json')
    bundle=cap.approve(p,timing,load(packet_path)); plan=cap.layout(bundle)
    write(folder/'bundle.json',bundle); write(folder/'layout.json',plan)
    # Sidecars are cue-level derivations, not replacements for word timing JSON.
    def stamp(t,comma=False):
        ms=round(t*1000); seconds,ms=divmod(ms,1000); minutes,seconds=divmod(seconds,60); hours,minutes=divmod(minutes,60)
        return '%02d:%02d:%02d%s%03d'%(hours,minutes,seconds,',' if comma else '.',ms)
    for extension,comma in [('srt',True),('vtt',False)]:
        text='' if comma else 'WEBVTT\n\n'
        for i,g in enumerate(plan['groups']):
            text+='%s%s --> %s\n%s\n\n'%(str(i+1)+'\n' if comma else '',stamp(g['start'],comma),
                stamp(g['end'],comma),'\n'.join(' '.join(line) for line in g['lines']))
        (folder/('captions.'+extension)).write_text(text,encoding='utf-8')
    return dict(caption_ready=True,human_verification='pending',font_size=plan['size'],groups=len(plan['groups']))


def correct(folder, packet_path, out):
    """Version an explicit, source-ASR-supported text correction before realignment."""
    p=load(Path(folder)/'input.json'); changes=load(packet_path); revised=copy.deepcopy(p)
    require(changes['input_sha256']==fingerprint(p),'Stale text correction')
    require(changes.get('reviewer') and changes.get('reason'),'Text correction provenance missing')
    require(changes.get('calibrated') is False and p['threshold']<=changes.get('confidence',-1)<=1,
            'Text correction below user evidence cutoff')
    evidence=changes['evidence']; artifact=Path(evidence['artifact'])
    require(evidence['kind']=='source_asr' and digest(artifact)==evidence['sha256'],'Correction evidence changed')
    raw=load(artifact)
    require(raw['source_sha256']==p['source_sha256'],'Correction evidence is for another source')
    excerpt=' '.join(w['w'] for w in raw['words'] if w['start']<evidence['end'] and w['end']>evidence['start'])
    require(excerpt==evidence['text'],'Correction evidence quote changed')
    original=p['words']; rows=copy.deepcopy(original); previous=len(original)+1
    for edit in sorted(changes['edits'],key=lambda e:e['start_index'],reverse=True):
        i,j=edit['start_index'],edit['end_index']
        require(0<=i<=j<=len(original) and j<previous,'Invalid/overlapping correction range')
        require(' '.join(w['w'] for w in original[i:j])==edit['original'],'Correction original text mismatch')
        require(edit['replacement'] in excerpt,'Replacement is not supported by the quoted source ASR')
        tokens=edit['replacement'].split(); a,b=edit['context_start'],edit['context_end']
        require(evidence['start']<=a<b<=evidence['end'],'Correction context outside evidence window')
        new=[dict(id='corr-'+fingerprint(edit)[:12]+'-'+str(k),w=word,start=None,end=None,
                  estimate_start=a+(b-a)*k/len(tokens),estimate_end=a+(b-a)*(k+1)/len(tokens),
                  estimate_basis='alignment_context_only',timing_method='unresolved') for k,word in enumerate(tokens)]
        rows[i:j]=new; previous=i
    revised.update(words=rows,correction=changes,supersedes_input_sha256=fingerprint(p))
    write(Path(out)/'input.json',revised)
    return dict(words=len(rows),next_stage='realign and review corrected input; old input/timing retained')


def restyle(folder, style_path, out):
    p=load(Path(folder)/'input.json'); timing=load(Path(folder)/'timing.json')
    prior=copy.deepcopy(p); p['style']=load(style_path)
    require(cap.alignment_key(p)==cap.alignment_key(prior),'Style edit changed acoustic input')
    require(timing['configuration'].get('input_sha256')==fingerprint(prior) or
            timing['configuration'].get('alignment_input_sha256')==cap.alignment_key(prior),'Stale timing')
    timing=copy.deepcopy(timing)
    timing['derived_from_timing_sha256']=fingerprint(load(Path(folder)/'timing.json'))
    timing['configuration']['alignment_input_sha256']=cap.alignment_key(p)
    write(Path(out)/'input.json',p);write(Path(out)/'timing.json',timing)
    write(Path(out)/'review-template.json',cap.review_template(p,timing))
    return dict(reused_alignment=True,next_stage='review the changed layout; no ASR/alignment rerun')


def main():
    parser=argparse.ArgumentParser(description=__doc__); sub=parser.add_subparsers(dest='command',required=True)
    init=sub.add_parser('init'); init.add_argument('clips'); init.add_argument('--workflow-job',required=True)
    init.add_argument('--out',required=True); init.add_argument('--ffprobe',default='ffprobe')
    local=sub.add_parser('align'); local.add_argument('--folder',required=True); local.add_argument('--source',required=True)
    local.add_argument('--model-dir',required=True); local.add_argument('--ffmpeg',default='ffmpeg')
    review=sub.add_parser('review'); review.add_argument('--folder',required=True); review.add_argument('--packet',required=True)
    correction=sub.add_parser('correct'); correction.add_argument('--folder',required=True)
    correction.add_argument('--packet',required=True); correction.add_argument('--out',required=True)
    style=sub.add_parser('restyle');style.add_argument('--folder',required=True)
    style.add_argument('--style',required=True);style.add_argument('--out',required=True)
    args=parser.parse_args()
    if args.command=='init': result=initialize(args.clips,args.workflow_job,args.out,args.ffprobe)
    elif args.command=='align': result=align(args.folder,args.source,args.model_dir,args.ffmpeg)
    elif args.command=='review': result=approve(args.folder,args.packet)
    elif args.command=='correct': result=correct(args.folder,args.packet,args.out)
    else: result=restyle(args.folder,args.style,args.out)
    print(json.dumps(result,indent=2,allow_nan=False))


if __name__=='__main__':
    try: main()
    except (PolicyError,KeyError,FileNotFoundError) as error:
        print('Caption stage stopped: '+str(error),file=sys.stderr); sys.exit(1)
