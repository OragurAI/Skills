#!/usr/bin/env python3
"""Exercise reviewed caption rendering on synthetic labels and tone, never ASR accuracy."""
import argparse
from pathlib import Path
import subprocess
import sys

SKILL=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(SKILL/'scripts'))
import captioning as cap
import caption_qa


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--source',required=True)
    ap.add_argument('--out',required=True);args=ap.parse_args()
    source=Path(args.source).resolve();out=Path(args.out).resolve();job=out/'job'
    source_hash=cap.digest(source)
    words=[dict(id='a',w='I,',start=1,end=1.002),dict(id='b',w='very',start=1.002,end=1.3),
           dict(id='c',w='very',start=1.3,end=1.6),dict(id='d',w='understanding',start=1.6,end=2.4)]
    transcript=dict(source_sha256=source_hash,duration=10,words=words,
                    verification_report=dict(unresolved_material_ids=[],verification_threshold=.8))
    style=dict(text_overlays=True,uppercase=True,hook=False)
    clip=dict(id='01',start=1,end=9,exact_range=True,reframe='fit')
    p=cap.prepare(clip,transcript,[],source_hash,'30/1',style)
    timing=dict(configuration=dict(input_sha256=cap.fingerprint(p)),words=p['words'])
    review=cap.review_template(p,timing)
    review.update(reviewer='synthetic fixture',confidence=1,text_accepted=True,timing_accepted=True,
                  basis='Synthetic tone/labels test rendering only; no spoken wording or alignment claim')
    bundle=cap.approve(p,timing,review)
    cap.write(job/'01/bundle.json',bundle)
    cap.write(job/'transcript.json',transcript)
    cap.write(job/'cloud/review-current.json',dict(hash='synthetic-fixture'))
    cap.write(job/'index.json',dict(schema=cap.SCHEMA,source=str(source),source_sha256=source_hash,
        transcript=str(job/'transcript.json'),transcript_sha256=cap.digest(job/'transcript.json'),
        workflow_job=str(job),workflow_review='synthetic-fixture',clips={'01':str(job/'01/bundle.json')}))
    cap.write(job/'clips.json',dict(video=str(source),style=style,clips=[clip]))
    subprocess.run([sys.executable,str(SKILL/'scripts/make_shorts.py'),str(job/'clips.json'),
                    '--caption-job',str(job),'--out',str(out/'shorts')],check=True)
    report=caption_qa.check(job,out/'shorts')
    cap.require(report['clips'][0]['token_count']==4,'Synthetic captions lost a token')
    print('Caption fixture passed: repeated/short/oversized words, safe bounds, final encode and decoded overlay QA.')


if __name__=='__main__': main()
