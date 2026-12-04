"""Source-bound caption contracts, layout and frame scheduling. No ASR or network calls."""
import copy
import functools
from fractions import Fraction
import math
from pathlib import Path

from verified.policy import digest, fingerprint, load, number, require, write

SCHEMA = 'fulcrum.clip-captions.v1'
SAFE = (180, 290, 900, 1250)
FONT = Path(__file__).resolve().parents[1] / 'fonts/Poppins-ExtraBold.ttf'


def frozen_spans(clip):
    a, b = number(clip['start'], 'clip start'), number(clip['end'], 'clip end')
    require(a < b, 'Clip duration must be positive')
    if clip.get('exact_range'):
        require(not clip.get('cut'), 'Exact clips cannot contain cuts')
        spans = [[a, b]]
    else:
        spans = clip.get('source_spans')
        require(bool(spans), 'Edited captions require explicit frozen source_spans')
    previous = a
    for s, e in spans:
        number(s, 'span start'); number(e, 'span end')
        require(a <= s < e <= b and s >= previous, 'Invalid or unordered kept spans')
        previous = e
    return spans


def intersect(a, b, spans):
    return any(a < e and b > s for s, e in spans)


def prepare(clip, transcript, issues, source_hash, fps, style):
    require(transcript.get('source_sha256') == source_hash, 'Transcript/source mismatch')
    spans = frozen_spans(clip)
    require(spans[-1][1] <= transcript['duration'], 'Clip exceeds source duration')
    unresolved = transcript.get('verification_report', {}).get('unresolved_material_ids', [])
    by_id = {i['id']: i for i in issues}
    require(all(i in by_id for i in unresolved), 'Incomplete unresolved issue ledger')
    relevant = []
    for key in unresolved:
        item = by_id[key]
        # Unlocated material flags cannot be silently excluded.
        if item.get('start') is None or item.get('end') is None or intersect(item['start'], item['end'], spans):
            relevant.append(copy.deepcopy(item))
    selected = []
    for index, word in enumerate(transcript['words']):
        a, b = word.get('start'), word.get('end')
        if a is None or b is None:
            a, b = word.get('source_start'), word.get('source_end')
            if a is None or b is None:
                segment = next((s for s in transcript.get('segments', [])
                                if s['word_start'] <= index < s['word_end']), None)
                require(segment is not None, 'Cannot locate a word with missing timing')
                a, b = segment['start'], segment['end']
        if intersect(a, b, spans):
            row = copy.deepcopy(word)
            row.update(id=word.get('id', 'w%06d' % index), original_index=index,
                       estimate_start=a, estimate_end=b)
            selected.append(row)
    require(selected, 'No caption words in selected spans; record no-speech separately')
    return dict(schema=SCHEMA, clip=copy.deepcopy(clip), source_sha256=source_hash,
        transcript_sha256=fingerprint(transcript), source_duration=transcript['duration'],
        spans=spans, fps=str(fps), style=copy.deepcopy(style),
        words=selected, relevant_issues=relevant, threshold=transcript.get('verification_report', {}).get(
            'verification_threshold', .8), duration=sum(e-s for s, e in spans))


def review_template(packet, timing):
    return dict(input_sha256=fingerprint(packet), timing_sha256=fingerprint(timing),
        reviewer='', confidence=None, calibrated=False, text_accepted=False,
        timing_accepted=False, basis='', issue_decisions=[dict(id=i['id'], material=None,
        reason='') for i in packet['relevant_issues']], boundary_decisions=[])


def alignment_key(packet):
    return fingerprint(dict(source_sha256=packet['source_sha256'],words=packet['words']))


def approve(packet, timing, review):
    config=timing.get('configuration', {})
    require(config.get('alignment_input_sha256') == alignment_key(packet) or
            config.get('input_sha256') == fingerprint(packet),
            'Timing belongs to another caption input')
    require(review.get('input_sha256') == fingerprint(packet) and
            review.get('timing_sha256') == fingerprint(timing), 'Stale caption review')
    require(review.get('reviewer') and review.get('basis', '').strip(), 'Caption review provenance required')
    require(review.get('calibrated') is False, 'Caption review cutoff is not calibrated')
    number(review.get('confidence'), 'caption review confidence', packet['threshold'], 1)
    require(review.get('text_accepted') is True and review.get('timing_accepted') is True,
            'Caption text and timing require explicit review')
    decisions = {i['id']: i for i in review.get('issue_decisions', [])}
    require(len(decisions)==len(review.get('issue_decisions',[])) and
            set(decisions)=={i['id'] for i in packet['relevant_issues']}, 'Caption issue coverage is incomplete or duplicated')
    for issue in packet['relevant_issues']:
        decision = decisions.get(issue['id'], {})
        require(decision.get('material') is False and decision.get('reason', '').strip(),
                'Resolve or explicitly reclassify relevant material issue: ' + issue['id'])
    words = timing['words']
    require([w['id'] for w in words] == [w['id'] for w in packet['words']], 'Alignment changed word coverage')
    require([w['w'] for w in words] == [w['w'] for w in packet['words']], 'Alignment changed caption text')
    boundary = {i['id']: i for i in review.get('boundary_decisions', [])}
    require(len(boundary)==len(review.get('boundary_decisions',[])) and set(boundary)<={w['id'] for w in words},
            'Unknown or duplicate boundary decisions')
    for word in words:
        a = number(word.get('start'), 'aligned start')
        b = number(word.get('end'), 'aligned end')
        require(a < b, 'Unresolved/zero caption word timing: ' + word['id'])
        require(b <= packet['source_duration'], 'Caption word exceeds source')
        hits = [(s, e) for s, e in packet['spans'] if a < e and b > s]
        if not hits:
            decision = boundary.get(word['id'], {})
            require(decision.get('action') == 'omit_fragment' and decision.get('reason', '').strip(),
                    'Alignment moved a token outside the clip; record exclusion: ' + word['id'])
            continue
        require(len(hits) == 1, 'Caption word split across edits: ' + word['id'])
        s, e = hits[0]
        if a < s or b > e:
            decision = boundary.get(word['id'], {})
            require(decision.get('action') in ('show', 'omit_fragment') and decision.get('reason', '').strip(),
                    'Partial boundary word requires caption decision: ' + word['id'])
        else:
            require(word['id'] not in boundary, 'Cannot omit an interior caption token as a boundary fragment')
    return dict(schema=SCHEMA, input=packet, timing=timing, review=review,
        caption_ready=True, purpose='human_review', wording_is_gold=False,
        timing_is_human_verified=False, human_verification='pending')


def output_words(bundle):
    packet, words = bundle['input'], bundle['timing']['words']
    omitted = {i['id'] for i in bundle['review'].get('boundary_decisions', [])
               if i['action'] == 'omit_fragment'}
    redactions = bundle.get('redactions')
    if redactions:
        import redaction
        redaction.validate(redactions,bundle)
        omitted.update(redactions['omitted_word_ids'])
    out, offset = [], 0.
    for span_index, (s, e) in enumerate(packet['spans']):
        barrier = 0
        for word in words:
            if word['id'] in omitted:
                barrier += 1
            if word['id'] not in omitted and word['start'] < e and word['end'] > s:
                row = copy.deepcopy(word)
                row.update(start=offset+max(s, word['start'])-s,
                           end=offset+min(e, word['end'])-s, span_index=span_index, redaction_segment=barrier)
                out.append(row)
        offset += e-s
    return out


@functools.lru_cache(maxsize=32)
def font(size):
    from PIL import ImageFont
    require(FONT.is_file(), 'Bundled caption font is required; no silent font download')
    return ImageFont.truetype(str(FONT), size)


def line_width(text, face):
    # Conservative painted bounds include stroke and the shadow offset.
    box = face.getbbox(text, stroke_width=8)
    return max(face.getlength(text), box[2]-box[0]) + 8


def phrase_width(tokens, face):
    # Drawing uses separate word runs; account for their advance widths too.
    advances=sum(face.getlength(t) for t in tokens)+face.getlength(' ')*max(0,len(tokens)-1)
    return max(line_width(' '.join(tokens),face),advances+24)


def lines_for(tokens, face, width=720):
    lines, current = [], []
    for token in tokens:
        require(line_width(token, face) <= width, 'Single caption word exceeds safe width')
        if current and line_width(' '.join(current+[token]), face) > width:
            lines.append(current); current = []
        current.append(token)
    if current: lines.append(current)
    return lines


def layout(bundle):
    words = output_words(bundle); p = bundle['input']; style = p['style']
    upper = style.get('uppercase', False)
    display = lambda w: w['w'].upper() if upper else w['w']
    size = next((s for s in range(96, 47, -2)
                 if all(line_width(display(w), font(s)) <= 720 for w in words)), None)
    require(size is not None, 'Caption cannot fit at readable minimum size')
    face = font(size); groups, current = [], []
    for i, w in enumerate(words):
        current.append(w)
        nxt = words[i+1] if i+1 < len(words) else None
        if (nxt is None or len(current) >= 3 or w['w'][-1:] in '.?!,;:' or
                nxt['start']-w['end'] > .25 or nxt['span_index'] != w['span_index'] or
                nxt.get('redaction_segment') != w.get('redaction_segment') or
                len(lines_for([display(x) for x in current+[nxt]], face)) > 2):
            groups.append(current); current = []
    if current: groups.append(current)
    fps = Fraction(p['fps']); require(0 < fps <= 120, 'Invalid output FPS')
    # Coarticulation/crosstalk can make a complete phrase shorter than a frame.
    # Merge its display group, never stretch its acoustic interval or drop text.
    while len(groups)>1:
        changed=False
        for i,group in enumerate(groups):
            start=min(w['start'] for w in group)
            end=min(max(w['end'] for w in group)+.1,
                    min(w['start'] for w in groups[i+1]) if i+1<len(groups) else p['duration'])
            first=math.ceil(start*float(fps)-.5-1e-9)
            last=math.ceil(end*float(fps)-.5-1e-9)
            if last>first: continue
            for neighbor in (i+1,i-1):
                if not 0<=neighbor<len(groups): continue
                lo,hi=sorted((i,neighbor)); merged=groups[lo]+groups[hi]
                if len({(w['span_index'],w.get('redaction_segment')) for w in merged})==1 and len(lines_for([display(w) for w in merged],face))<=2:
                    groups[lo:hi+1]=[merged];changed=True;break
            require(changed,'Sub-frame caption phrase cannot fit; revise grouping/style')
            break
        if not changed: break
    # Freeze phrase composition/timing, then fit the entire clip to one size.
    # Varying line count and per-glyph top anchoring made prior captions jump.
    minimum=number(style.get('caption_min_size',48),'caption minimum font',48,96)
    fitted=[]; floor_face=font(int(minimum))
    for group in groups:
        current=[]
        for word in group:
            require(phrase_width([display(word)],floor_face)<=720,
                    'Single caption token cannot fit at readable floor; choose an explicit style')
            if current and phrase_width([display(w) for w in current+[word]],floor_face)>720:
                fitted.append(current);current=[]
            current.append(word)
        if current:fitted.append(current)
    groups=fitted
    size=next((s for s in range(96,int(minimum)-1,-2)
               if all(phrase_width([display(w) for w in group],font(s))<=720 for group in groups)),None)
    require(size is not None,'Caption phrases cannot fit on one line at the readable minimum; revise grouping/style')
    face=font(size)
    bottom = number(style.get('caption_y', 1230), 'caption bottom', SAFE[1], SAFE[3])
    ascent,descent=face.getmetrics()
    baseline=bottom-descent-14
    planned = []
    for i, group in enumerate(groups):
        lines = [[display(w) for w in group]]
        top = baseline-ascent-8
        require(top >= SAFE[1], 'Caption exceeds vertical safe area')
        span_end = sum(e-s for s,e in p['spans'][:group[0]['span_index']+1])
        end = min(p['duration'], span_end, max(w['end'] for w in group)+.10,
                  min(w['start'] for w in groups[i+1]) if i+1<len(groups) else p['duration'])
        for a,b in bundle.get('redactions',{}).get('audio_intervals',[]):
            if max(w['end'] for w in group) <= a < end:
                end = a
        planned.append(dict(words=group, lines=lines, start=min(w['start'] for w in group), end=end,
                            bounds=[180, top, 900, bottom],baseline=baseline))
    # Hooks use the same measured geometry; they cannot overlap the caption region.
    hook = p['clip'].get('hook') if style.get('hook', True) else None
    hook_plan = None
    if hook:
        hs, hl = None, None
        for trial in range(78, 69, -2):
            try: candidate = lines_for(hook.split(), font(trial), 640)
            except ValueError: continue
            if len(candidate) <= 2: hs, hl = trial, candidate; break
        require(hs is not None, 'Hook does not fit; revise hook/style')
        hh = len(hl)*math.ceil(hs*1.3)+56
        ht = 330
        require(ht+hh+36 <= min((g['bounds'][1] for g in planned), default=1230),
                'Hook overlaps caption area')
        hook_plan = dict(text=hook, lines=hl, size=hs, bounds=[180,ht,900,ht+hh])
    count = math.ceil(p['duration']*float(fps)-1e-9)
    events = []
    for frame in range(count):
        t = (frame+.5)/float(fps)
        visible = [i for i,g in enumerate(planned) if g['start'] <= t < g['end']]
        require(len(visible) <= 1, 'Overlapping caption groups require review')
        gi = visible[0] if visible else None
        active = tuple(w['id'] for w in planned[gi]['words'] if w['start'] <= t < w['end']) if gi is not None else ()
        show_hook = bool(hook_plan and (t < min(3.5,p['duration']) or
                         p['duration'] > 40 and p['duration']/2 <= t < p['duration']/2+2))
        state = (gi, active, show_hook)
        if events and tuple(events[-1]['state']) == state:
            events[-1]['end_frame'] = frame+1
        else:
            events.append(dict(start_frame=frame,end_frame=frame+1,state=state))
    # A sub-frame word still appears in its phrase, even if no frame highlights it.
    highlighted = {key for event in events for key in event['state'][1]}
    visible_groups = {event['state'][0] for event in events if event['state'][0] is not None}
    require(visible_groups == set(range(len(planned))),
            'A caption group has no output frame; regroup short events before export')
    return dict(schema=SCHEMA, layout_version=2, alignment='single_line_fixed_baseline',
        font_sha256=digest(FONT), size=size, groups=planned,
        hook=hook_plan, events=events, fps=str(fps), duration=p['duration'],
        unhighlighted_subframe_ids=[w['id'] for w in words if w['id'] not in highlighted],
        word_ids=[w['id'] for w in words], safe_area=SAFE)


def overlays(plan, style, folder, clip_id):
    from PIL import Image, ImageDraw
    folder = Path(folder); face = font(plan['size']); fps = float(Fraction(plan['fps']))
    accent = style.get('accent', '#FFD43B').lstrip('#')
    require(len(accent) == 6, 'Accent must be a six-digit hex color')
    rgb = tuple(int(accent[i:i+2],16) for i in (0,2,4))
    cached, entries = {}, []
    for event in plan['events']:
        gi, active, show_hook = event['state']; key = fingerprint(event['state'])
        if key not in cached:
            path = folder / ('cap-%s-%s.png' % (clip_id,key[:16]))
            img = Image.new('RGBA',(1080,1920)); draw = ImageDraw.Draw(img)
            if gi is not None:
                group = plan['groups'][gi]; idx=0
                for line_no,line in enumerate(group['lines']):
                    total=sum(face.getlength(t) for t in line)+face.getlength(' ')*max(0,len(line)-1)
                    x=540-total/2
                    y=group['baseline']
                    for token in line:
                        word=group['words'][idx]; idx+=1
                        draw.text((x,y+6),token,font=face,anchor='ls',fill=(0,0,0,140))
                        draw.text((x,y),token,font=face,anchor='ls',fill=rgb+(255,) if word['id'] in active else 'white',
                                  stroke_width=8,stroke_fill='black')
                        x+=face.getlength(token+' ')
            if show_hook:
                hook=plan['hook']; hf=font(hook['size']); x0,y0,x1,y1=hook['bounds']
                draw.rounded_rectangle((x0,y0,x1,y1),24,fill='white')
                for i,line in enumerate(hook['lines']):
                    draw.text((540,y0+28+i*math.ceil(hook['size']*1.3)), ' '.join(line),font=hf,
                              anchor='mt',fill='black')
            # Validate actual painted pixels, including glyph bearings/strokes/shadow.
            box=img.getbbox()
            require(box is None or box[0]>=180 and box[1]>=290 and box[2]<=900 and box[3]<=1250,
                    'Painted overlay exceeds configured safe area')
            img.save(path); cached[key]=path.name
        entries.append((cached[key],(event['end_frame']-event['start_frame'])/fps))
    require(entries,'Empty caption event schedule')
    path=folder/('captions-%s.ffconcat'%clip_id)
    with path.open('w',encoding='utf-8') as f:
        f.write('ffconcat version 1.0\n')
        for name,duration in entries:
            f.write("file '%s'\noption framerate %s\nduration %.9f\n"%(name,plan['fps'],duration))
        f.write("file '%s'\noption framerate %s\n"%(entries[-1][0],plan['fps']))
    return path.name


def validate_bundle(bundle, source_hash, clip, style, fps):
    require(bundle.get('schema') == SCHEMA and bundle.get('caption_ready') is True, 'Unapproved caption bundle')
    p=bundle['input']
    require(p['spans']==frozen_spans(clip),'Caption spans differ from frozen clip edits')
    require(p['source_sha256']==source_hash, 'Caption source changed')
    require(fingerprint(p['clip'])==fingerprint(clip), 'Clip edit/metadata changed after caption review')
    require(p['style']==style and abs(float(Fraction(p['fps']))-float(Fraction(fps)))<1e-6, 'Caption style/FPS changed')
    approve(p,bundle['timing'],bundle['review'])
    return p['spans']
