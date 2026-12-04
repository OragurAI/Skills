#!/usr/bin/env python3
"""Check decoded captioned outputs against source-bound plans before human review."""
import argparse
from fractions import Fraction
import io
import json
from pathlib import Path
import subprocess
import tempfile

import captioning as cap


def run(args):
    return subprocess.check_output([str(x) for x in args],stderr=subprocess.PIPE)


def check(job, out, ffmpeg='ffmpeg', ffprobe='ffprobe'):
    import numpy as np
    from PIL import Image
    job,out=Path(job),Path(out); index=cap.load(job/'index.json'); manifest=cap.load(out/'manifest.json')
    source_hash=cap.digest(index['source']); results=[]
    for item in manifest['clips']:
        bundle=cap.load(index['clips'][item['id']])
        if item.get('redactions'):
            import redaction
            original=bundle; bundle=cap.load(item['redactions']['bundle_path'])
            redaction.validate(bundle['redactions'],original,source_hash)
            cap.require(item['redactions']['manifest_sha256']==cap.fingerprint(bundle['redactions']),'Redaction revision changed')
        p=bundle['input']
        cap.validate_bundle(bundle,source_hash,p['clip'],p['style'],p['fps'])
        cap.require(item['source_spans']==p['spans'],'Rendered source spans changed')
        cap.require(item.get('captions',{}).get('bundle_sha256')==cap.fingerprint(bundle),'Rendered caption revision changed')
        plan=cap.layout(bundle); expected=cap.output_words(bundle)
        scheduled=[w['id'] for g in plan['groups'] for w in g['words']]
        cap.require(scheduled==[w['id'] for w in expected],'Caption token coverage mismatch')
        path=Path(item['path']); meta=json.loads(run([ffprobe,'-v','error','-show_streams','-show_format','-of','json',path]))
        video=next(s for s in meta['streams'] if s['codec_type']=='video'); fps=float(Fraction(video['avg_frame_rate']))
        duration=float(meta['format']['duration'])
        cap.require((video['width'],video['height'])==(1080,1920),'Wrong video dimensions')
        cap.require(abs(duration-p['duration'])<=1/fps+.002,'Output duration changed')
        run([ffmpeg,'-v','error','-i',path,'-f','null','-'])
        # Compare actual decoded overlay pixels at representative scheduled frames.
        # This verifies burn-in/timeline transport, not acoustic correctness or OCR.
        events=[e for e in plan['events'] if e['state'][0] is not None and e['state'][1]]
        chosen=sorted({0,len(events)//4,len(events)//2,3*len(events)//4,len(events)-1}) if events else []
        samples=[]
        with tempfile.TemporaryDirectory() as folder:
            cap.overlays(plan,p['style'],folder,item['id'])
            for i in chosen:
                event=events[i]; frame=(event['start_frame']+event['end_frame']-1)//2
                png=run([ffmpeg,'-v','error','-i',path,'-vf','select=eq(n\\,%d)'%frame,
                         '-fps_mode','vfr','-frames:v','1','-f','image2pipe','-vcodec','png','-'])
                actual=np.array(Image.open(io.BytesIO(png)).convert('RGB')).astype(float)
                key=cap.fingerprint(event['state'])
                overlay=np.array(Image.open(Path(folder)/('cap-%s-%s.png'%(item['id'],key[:16]))).convert('RGBA'))
                mask=overlay[:,:,3]==255
                cap.require(int(mask.sum())>0,'No painted text pixels in planned frame')
                delta=np.abs(actual[mask]-overlay[:,:,:3][mask]).mean(axis=1)
                close=float(np.mean(delta<35)); mae=float(delta.mean())
                cap.require(close>.80 and mae<25,'Decoded caption frame differs from planned overlay')
                samples.append(dict(frame=frame,output_time=frame/fps,painted_pixel_mae=mae,
                                    painted_pixel_match_fraction=close))
        results.append(dict(id=item['id'],decode_pass=True,token_count=len(expected),duration=duration,
            duration_error=duration-p['duration'],safe_bounds_pass=True,overlay_samples=samples,
            unhighlighted_subframe_ids=plan['unhighlighted_subframe_ids'],human_verification='pending',
            acoustic_accuracy_measured=False))
    report=dict(schema=cap.SCHEMA,source_sha256=source_hash,clips=results,
                scope='decoded format/duration, planned token/bounds coverage and sampled burned overlay timing; no gold word boundaries')
    cap.write(out/'caption-qa-revisions'/ (cap.fingerprint(report)+'.json'),report)
    cap.write(out/'caption-qa.json',report,immutable=False)
    return report


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--job',required=True);ap.add_argument('--out',required=True)
    ap.add_argument('--ffmpeg',default='ffmpeg');ap.add_argument('--ffprobe',default='ffprobe');args=ap.parse_args()
    result=check(args.job,args.out,args.ffmpeg,args.ffprobe)
    print(json.dumps(dict(clips=len(result['clips']),all_checked=True,human_verification='pending')))
