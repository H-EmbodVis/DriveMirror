"""V2C fidelity judge runtime: evidence tools, delivery validator and checkpoint arithmetic.

This module runs inside the judge container (``python3 -m drivemirror.eval.fidelity.runtime_v2c``)
and on the host. It is a port of the runtime used to produce the reported V2C fidelity scores:
the evidence tools (``overview``, ``frames``, ``crop``, ``sheet``, ``packet``), the deterministic
``validate`` command used as the Harbor verifier, and the ``scoring_bank`` / ``subset_bank`` /
``summarize`` / ``fuse`` arithmetic. It makes no model or network calls and needs only the Python
standard library, Pillow, ffmpeg and ffprobe.

The visual stage sees only the reference video, the candidate video and the frozen checkpoint bank.
A separate ``basic_code`` stage may answer only the Basic checkpoints that the visual stage marked
``needs_code``, using the candidate's Python sources and the reference calibration.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile

# FFmpeg executables (overridable like drivemirror.common.video) and the frame-exact output flag for select filters:
# `-fps_mode passthrough` on FFmpeg >= 5.1 (newer builds dropped `-vsync`), else the equivalent older `-vsync 0`.
FFMPEG=os.environ.get('FFMPEG','ffmpeg');FFPROBE=os.environ.get('FFPROBE','ffprobe')
_PASSTHROUGH=[]


def passthrough_flags():
    if not _PASSTHROUGH:
        try:
            text=subprocess.run([FFMPEG,'-hide_banner','-h','long'],capture_output=True,text=True,timeout=60).stdout
        except (OSError,subprocess.SubprocessError):
            text=''
        _PASSTHROUGH.extend(['-fps_mode','passthrough'] if '-fps_mode' in text else ['-vsync','0'])
    return list(_PASSTHROUGH)


BASIC = {f'B{i:02d}' for i in range(1, 9)}
GROUPS = BASIC | {f'S{i}' for i in range(1, 7)} | {f'D{i}' for i in range(1, 4)}
SCORE_FIELDS = ('id', 'quota_group', 'criterion', 'time_scope')
CODE_REASONS = {'camera_intrinsics', 'camera_extrinsics', 'world_coordinates_or_scale',
                'frame_or_time_configuration', 'nonvisible_basic_parameter'}
FINAL_STATES = {'pass', 'fail', 'unscored'}
MAX_RUBRICS, MAX_CHECKPOINTS = 20, 50  # per-scene caps of the frozen V2C bank

INPUT_SCHEMA = 'drivemirror-v2c-score-input/1'
SCORE_SCHEMA = 'drivemirror-v2c-checkpoint-scores/1'
VALIDATION_SCHEMA = 'drivemirror-v2c-score-validation/1'
STAGE_SCHEMA = 'drivemirror-v2c-score-stage/1'


def schema_ok(value, expected):
    """True when a document carries the expected schema string."""
    return value == expected


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n'
    temporary = path.with_name(path.name+'.tmp')
    temporary.write_text(raw, encoding='utf-8'); temporary.replace(path)


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def canonical_sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def text(value):
    return isinstance(value, str) and bool(value.strip())


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def tree(bank):
    """Index a frozen bank: (rubrics by id, checkpoints by id, checkpoint id -> rubric id)."""
    if not isinstance(bank, dict) or not text(bank.get('case_id')):
        raise ValueError('Rubric bank must identify the scene')
    parents, points, owners = {}, {}, {}
    if not isinstance(bank.get('rubrics'), list) or not bank['rubrics']:
        raise ValueError('Rubric bank is empty')
    for parent in bank['rubrics']:
        rid = parent['id']
        if not text(rid) or rid in parents or not parent.get('checkpoints'):
            raise ValueError('Duplicate/empty parent rubric')
        parents[rid] = parent
        for cp in parent['checkpoints']:
            cid = cp['id']; window = cp['time_scope']
            if not text(cid) or cid in points or not text(cp.get('criterion')) or not text(cp.get('quota_group')):
                raise ValueError('Duplicate/empty checkpoint')
            if cp['quota_group'] not in GROUPS:
                raise ValueError('Unknown checkpoint dimension')
            if not isinstance(window, dict) or any(not number(window.get(k)) for k in ('start_s','end_s')):
                raise ValueError('Invalid checkpoint time scope')
            if not 0 <= window['start_s'] <= window['end_s']:
                raise ValueError('Invalid checkpoint time ordering')
            points[cid], owners[cid] = cp, rid
    if len(parents)>MAX_RUBRICS or len(points)>MAX_CHECKPOINTS:
        raise ValueError('The frozen V2C bank exceeds its 20/50 contract')
    if set(parents)&set(points):raise ValueError('Rubric and checkpoint IDs overlap')
    return parents, points, owners


def scoring_bank(full_bank):
    """Only grading text, not historical answers/opinions or source-lineage clues."""
    tree(full_bank)
    return {'case_id': full_bank['case_id'], 'rubrics': [{
        'id': r['id'], 'title': r['title'], 'primary_group': r['primary_group'],
        'checkpoints': [{k:deepcopy(c[k]) for k in SCORE_FIELDS} for c in r['checkpoints']]
    } for r in full_bank['rubrics']]}


def subset_bank(bank, ids):
    """The Basic checkpoints requested by the visual stage, with their parent rubrics."""
    selected = set(ids)
    parents, points, _ = tree(bank)
    if not selected or not selected <= points.keys():
        raise ValueError('Unknown or empty Basic subset')
    if any(points[i]['quota_group'] not in BASIC for i in selected):
        raise ValueError('Only Basic checkpoints may enter the code-assisted phase')
    result = deepcopy(bank)
    result['rubrics'] = [{**deepcopy(r), 'checkpoints': [deepcopy(c) for c in r['checkpoints'] if c['id'] in selected]}
                         for r in bank['rubrics'] if any(c['id'] in selected for c in r['checkpoints'])]
    return result


def summarize(bank, verdicts):
    """Per-pair counts. A rubric passes iff all its checkpoints pass; ``pass_fraction_of_all``
    (pass / total, unscored counted as not passed) is the reported metric. Never hide unscored children."""
    parents, points, owners = tree(bank)
    if set(verdicts) != set(points):
        raise ValueError('Summary requires every frozen checkpoint exactly once')
    normalized = {key: ('unscored' if value == 'needs_code' else value) for key,value in verdicts.items()}
    if any(value not in FINAL_STATES for value in normalized.values()):
        raise ValueError('Unknown scoring verdict')
    def counts(values):
        values = list(values); total = len(values)
        result = {key:values.count(key) for key in ('pass','fail','unscored')}
        result.update(total=total, evaluated=result['pass']+result['fail'])
        result['coverage'] = result['evaluated']/total if total else None
        result['pass_fraction_of_all'] = result['pass']/total if total else None
        result['pass_rate'] = result['pass']/total if total and not result['unscored'] else None
        return result
    rubric_rows = []
    for rid,rubric in parents.items():
        child = [normalized[c['id']] for c in rubric['checkpoints']]
        verdict = 'pass' if all(v=='pass' for v in child) else 'fail' if 'fail' in child else 'unscored'
        rubric_rows.append({'rubric_id':rid,'verdict':verdict,'checkpoint_ids':[c['id'] for c in rubric['checkpoints']]})
    cp = counts(normalized.values()); rub = counts(r['verdict'] for r in rubric_rows)
    complete = cp['unscored'] == 0
    # Even a mathematically settled parent score does not label an incomplete
    # child score set as fully evaluated.
    if not complete:
        rub['pass_rate'] = None
    groups = {}
    for label,prefix in [('basic','B'),('static','S'),('dynamic','D')]:
        selected = [identity for identity,c in points.items() if c['quota_group'].startswith(prefix)]
        groups[label] = counts(normalized[i] for i in selected)
    return {'complete':complete,'checkpoint':cp,'rubric':rub,'rubric_scores':rubric_rows,
            'checkpoint_by_dimension':groups,'aggregation':'unweighted; parent passes iff every frozen child passes'}


def fuse(bank, visual_rows, basic_rows=None):
    """Merge visual rows with the basic_code rows; only requested ``needs_code`` IDs may be replaced."""
    _,points,_ = tree(bank)
    def unique(rows):
        if not isinstance(rows,list) or any(not isinstance(r,dict) for r in rows):
            raise ValueError('Score rows must be a list of objects')
        indexed = {r['checkpoint_id']:r for r in rows}
        if len(indexed)!=len(rows):raise ValueError('Duplicate checkpoint score')
        return indexed
    visual = unique(visual_rows)
    if set(visual)!=set(points):raise ValueError('Visual scores must cover the full frozen bank')
    pending = {identity for identity,row in visual.items() if row['verdict']=='needs_code'}
    if any(points[i]['quota_group'] not in BASIC for i in pending):
        raise ValueError('Static/dynamic checkpoints cannot request code')
    basic = unique(basic_rows or [])
    if basic_rows is not None and set(basic)!=pending:
        raise ValueError('Basic results must cover only and all visually unresolved Basic IDs')
    final = []
    for identity,original in visual.items():
        row = deepcopy(basic[identity] if identity in basic else original)
        if identity in basic and row.get('verdict') not in FINAL_STATES:
            raise ValueError('Basic follow-up must give a final or explicitly unscored decision')
        row['phase'] = 'basic_code' if identity in basic else 'visual'
        if row['verdict']=='needs_code':
            row['visual_verdict']='needs_code';row['verdict']='unscored'
            row['unscored_reason']='Awaiting the separately validated, requested Basic code assistance.'
        final.append(row)
    rates = summarize(bank,{r['checkpoint_id']:r['verdict'] for r in final})
    return {'checkpoint_scores':final,'pending_basic_ids':sorted(pending-basic.keys()),'summary':rates}


def _inside(directory, name):
    if not isinstance(name,str) or not name or Path(name).is_absolute() or '..' in Path(name).parts:
        raise ValueError('Expected a relative file path')
    path=(Path(directory)/name).resolve()
    if not path.is_relative_to(Path(directory).resolve()) or not path.is_file():
        raise ValueError('Referenced evidence is missing or outside its directory')
    return path


def validate_artifacts(input_dir, output_dir):
    inp,out=Path(input_dir).resolve(),Path(output_dir).resolve()
    report={'schema':VALIDATION_SCHEMA,'valid':False,'errors':[],
            'scope':'Bindings, modality restrictions, real-file citations and exact score coverage; semantic scoring is model-authored.'}
    errors=report['errors']
    try:
        if inp==out or inp.is_relative_to(out) or out.is_relative_to(inp):raise ValueError('Input/output overlap')
        meta=read(inp/'inputs.json');stage=meta['stage'];bank=read(inp/'rubrics.json');_,points,owners=tree(bank)
        if meta.get('scoring_session_mode') == 'per_checkpoint':
            raise ValueError('Per-checkpoint session mode is not supported by this runtime')
        report.update(stage=stage,pair_id=meta['pair_id'],case_id=meta['case_id'])
        if stage not in ('visual','basic_code') or bank['case_id']!=meta['case_id']:raise ValueError('Bad stage/scene')
        files=meta['file_sha256']
        mandatory={'rubrics.json','reference.mp4','candidate.mp4'}
        if stage=='basic_code':mandatory |= {'code_manifest.json','visual_pending.json'}
        if not mandatory <= files.keys():raise ValueError('Frozen file manifest is incomplete')
        actual={str(p.relative_to(inp)) for p in inp.rglob('*') if p.is_file()}
        if actual != set(files)|{'inputs.json'}:raise ValueError('Unexpected or missing input files')
        for name,digest in files.items():
            if sha(_inside(inp,name))!=digest:raise ValueError('Frozen input changed: '+name)
        if stage=='visual' and set(files)!=mandatory:raise ValueError('Visual phase allows only the two videos and criteria')
        if stage=='basic_code' and any(c['quota_group'] not in BASIC for c in points.values()):
            raise ValueError('Code-assisted input contains a static/dynamic checkpoint')
        document=read(out/'checkpoint_scores.json')
        if not schema_ok(document.get('schema'),SCORE_SCHEMA):raise ValueError('Unexpected score schema')
        if document.get('pair_id')!=meta['pair_id'] or document.get('case_id')!=meta['case_id'] or document.get('stage')!=stage:
            raise ValueError('Output identity/stage mismatch')
        if document.get('input_fingerprint')!=canonical_sha(meta):raise ValueError('Score output input fingerprint mismatch')
        rows=document.get('checkpoint_scores')
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):raise ValueError('Invalid checkpoint scores')
        if len(rows)!=len(points) or {r.get('checkpoint_id') for r in rows}!=set(points):
            raise ValueError('Every assigned checkpoint must occur exactly once')
        ledger=read(out/'evidence/frames.json');frame_rows=ledger['frames']
        frames={f['evidence_id']:f for f in frame_rows}
        if len(frames)!=len(frame_rows):raise ValueError('Duplicate frame evidence ID')
        from PIL import Image
        for identity,frame in frames.items():
            if frame.get('video') not in ('reference','candidate'):raise ValueError('Invalid evidence modality')
            source=frame['video']+'.mp4'
            if frame.get('source_sha256')!=files[source]:raise ValueError('Frame belongs to another video')
            if not number(frame.get('time_s')) or frame['time_s']<0 or type(frame.get('frame_index')) is not int or frame['frame_index']<0:
                raise ValueError('Invalid frame timestamp/index')
            path=_inside(out,frame['path'])
            if sha(path)!=frame['sha256']:raise ValueError('Frame evidence hash mismatch')
            with Image.open(path) as image:
                if list(image.size)!=frame['size']:raise ValueError('Frame dimensions mismatch')
                image.verify()
        verify_frame_pixels(inp,out,frames.values())
        sheets=verify_sheets(out,frames)
        code = read(inp/'code_manifest.json') if stage=='basic_code' else {'files':[]}
        code_files={row['path']:row for row in code['files']}
        pending=read(inp/'visual_pending.json') if stage=='basic_code' else None
        if pending is not None and (pending.get('pair_id')!=meta['pair_id'] or set(pending['checkpoint_ids'])!=set(points)):
            raise ValueError('Basic subset differs from the frozen visual request')
        if stage=='basic_code':
            if len(code_files)!=len(code['files']) or code.get('entry') not in code_files:
                raise ValueError('Missing/duplicate source bundle entry')
            for name,item in code_files.items():
                if not ((name.startswith('source_code/') and name.endswith('.py')) or name=='reference_calibration.json'):
                    raise ValueError('Unexpected auxiliary code input')
                if item['sha256']!=files.get(name):raise ValueError('Code manifest binding mismatch')
            if set(files)!=mandatory|set(code_files):raise ValueError('Unexpected Basic input')
            requests=pending.get('requests',[])
            if (len(requests)!=len(points) or {r.get('checkpoint_id') for r in requests}!=set(points)
                    or pending.get('visual_score_sha256')!=meta.get('visual_score_sha256')
                    or not re.fullmatch('[a-f0-9]{64}',str(pending.get('visual_score_sha256','')))):
                raise ValueError('Missing frozen visual decision binding')
            for request in requests:
                if request.get('verdict')!='needs_code':raise ValueError('Basic task may only follow an explicit visual code request')
                validate_code_request(request)
        for row in rows:
            identity=row['checkpoint_id'];cp=points[identity];verdict=row.get('verdict')
            allowed=FINAL_STATES|({'needs_code'} if stage=='visual' and cp['quota_group'] in BASIC else set())
            if verdict not in allowed or row.get('rubric_id')!=owners[identity]:raise ValueError(identity+': invalid verdict/parent')
            if not text(row.get('reason')) or not text(row.get('reference_observation')) or not text(row.get('candidate_observation')):
                raise ValueError(identity+': concrete reference/candidate observations and reason required')
            ids=row.get('evidence_ids');cited=[]
            if not isinstance(ids,list) or not ids or len(ids)!=len(set(ids)):raise ValueError(identity+': both-video frame citations required')
            for eid in ids:
                if eid not in frames:raise ValueError(identity+': unknown evidence '+str(eid))
                cited.append(frames[eid])
            if {f['video'] for f in cited}!={'reference','candidate'}:raise ValueError(identity+': cite both videos')
            sheet_ids=row.get('evidence_sheet_ids',[])
            if not isinstance(sheet_ids,list) or len(sheet_ids)!=len(set(sheet_ids)):
                raise ValueError(identity+': invalid sheet citations')
            for sid in sheet_ids:
                if sid not in sheets or not set(ids)&set(sheets[sid]['evidence_ids']):
                    raise ValueError(identity+': unknown or unrelated evidence sheet')
            for modality in ('reference','candidate'):
                samples=[f for f in cited if f['video']==modality];w=cp['time_scope']
                if not any(w['start_s']-.12<=f['time_s']<=w['end_s']+.12 for f in samples):
                    if not text(row.get('time_alignment_note')):raise ValueError(identity+': evidence outside time scope requires an explicit timing explanation')
                if cp['quota_group']=='B01' and not any(f['frame_index']==0 for f in samples):raise ValueError('Opening weather requires frame zero from both videos')
            citations=row.get('code_evidence',[])
            if stage=='visual':
                if row.get('basis')!='visual' or citations:raise ValueError(identity+': code is forbidden in visual scores')
            else:
                if row.get('basis')!='visual_plus_code' or not isinstance(citations,list):raise ValueError(identity+': Basic follow-up evidence basis required')
                if verdict in ('pass','fail') and not citations:raise ValueError(identity+': decisive Basic code result needs line citations')
                if verdict in ('pass','fail') and not any(c.get('path','').startswith('source_code/') for c in citations):
                    raise ValueError(identity+': reference calibration alone cannot establish candidate construction')
                for cite in citations:
                    name=cite.get('path')
                    if name not in code_files:raise ValueError(identity+': code citation outside frozen bundle')
                    path=_inside(inp,name);lines=path.read_text(encoding='utf-8').splitlines();start,end=cite.get('start_line'),cite.get('end_line')
                    if type(start)is not int or type(end)is not int or not 1<=start<=end<=len(lines):raise ValueError(identity+': invalid code line range')
                    excerpt='\n'.join(lines[start-1:end])
                    if cite.get('quote')!=excerpt or cite.get('sha256')!=files[name]:raise ValueError(identity+': source quote/hash mismatch')
                    if not text(cite.get('active_path_reason')):raise ValueError(identity+': explain executed construction path, not comments or declarations')
            if verdict=='needs_code':
                validate_code_request(row)
            if verdict=='unscored' and not text(row.get('unscored_reason')):raise ValueError(identity+': explain why no defensible binary verdict is possible')
        report.update(valid=True,rows=len(rows),binary_scored=sum(r['verdict'] in ('pass','fail') for r in rows),
                      needs_code=sum(r['verdict']=='needs_code' for r in rows),unscored=sum(r['verdict']=='unscored' for r in rows))
        if stage=='visual':report['summary']=summarize(bank,{r['checkpoint_id']:r['verdict'] for r in rows})
    except (OSError,ValueError,TypeError,KeyError,AttributeError,UnicodeError,subprocess.SubprocessError) as exc:
        errors.append(f'{type(exc).__name__}: {exc}')
    return report


def validate_code_request(row):
    why=row.get('visual_insufficiency',{})
    if (why.get('kind') not in CODE_REASONS or not text(why.get('why_video_cannot_decide'))
            or not text(why.get('parameter_or_fact_to_check')) or why.get('more_video_would_resolve') is not False):
        raise ValueError(str(row.get('checkpoint_id'))+': code request needs a genuine nonvisual Basic limitation')


def verify_frame_pixels(inp,out,frames):
    """Re-decode the cited source frames, including exact native-pixel crops."""
    from PIL import Image, ImageChops
    frames=list(frames)
    if not frames or len(frames)>600:raise ValueError('Expected 1..600 evidence frames')
    for video in ('reference','candidate'):
        chosen=[f for f in frames if f['video']==video]
        if not chosen:continue
        meta=video_metadata(inp/(video+'.mp4'));ts=meta['timestamps']
        indexes=sorted({f['frame_index'] for f in chosen})
        if len(indexes)>300:raise ValueError('At most 300 native evidence frames per video')
        for f in chosen:
            index=f['frame_index']
            if index>=len(ts) or abs(f['time_s']-(ts[index]-ts[0]))>.001:
                raise ValueError('Evidence timestamp/index differs from source video')
        with tempfile.TemporaryDirectory(prefix='v2c_score_verify_') as folder:
            expression='+'.join(f'eq(n\\,{i})' for i in indexes)
            subprocess.run([FFMPEG,'-v','error','-nostdin','-threads','2','-filter_threads','1',
                '-i',str(inp/(video+'.mp4')),'-vf','select='+expression,*passthrough_flags(),
                '-threads','1',str(Path(folder)/'%08d.png')],capture_output=True,check=True,timeout=240)
            decoded={index:Path(folder)/f'{order:08d}.png' for order,index in enumerate(indexes,1)}
            for frame in chosen:
                with Image.open(decoded[frame['frame_index']]) as source, Image.open(_inside(out,frame['path'])) as evidence:
                    original=source.convert('RGB')
                    if 'crop_box' in frame:
                        box=frame['crop_box'];w,h=original.size
                        if (not isinstance(box,list) or len(box)!=4 or any(type(v)is not int for v in box)
                                or not 0<=box[0]<box[2]<=w or not 0<=box[1]<box[3]<=h):
                            raise ValueError('Invalid native crop bounds')
                        original=original.crop(box)
                    if original.size!=evidence.size or ImageChops.difference(original,evidence.convert('RGB')).getbbox():
                        raise ValueError('Evidence pixels do not match the source video')


def video_metadata(path):
    response=subprocess.run([FFPROBE,'-v','error','-select_streams','v:0','-show_frames',
        '-show_entries','stream=width,height:frame=best_effort_timestamp_time','-of','json',str(path)],
        capture_output=True,text=True,check=True,timeout=180)
    data=json.loads(response.stdout);timestamps=[float(f['best_effort_timestamp_time']) for f in data['frames']]
    if not timestamps or timestamps!=sorted(timestamps) or any(not math.isfinite(t) for t in timestamps):
        raise ValueError('Video has no usable ordered timeline')
    return {'timestamps':timestamps,'size':[data['streams'][0]['width'],data['streams'][0]['height']]}


def extract_frames(input_dir, output_dir, modality='both', times=None, count=12):
    inp,out=Path(input_dir).resolve(),Path(output_dir).resolve()
    if inp==out or out.is_relative_to(inp) or inp.is_relative_to(out):raise ValueError('Input/output overlap')
    if not 2<=count<=100:raise ValueError('Frame count must be 2..100')
    if times is not None and (not times or any(not number(t) or t<0 for t in times)):raise ValueError('Use real nonnegative times')
    destination=out/'evidence';destination.mkdir(parents=True,exist_ok=True)
    ledger_path=destination/'frames.json';ledger=read(ledger_path) if ledger_path.exists() else {'frames':[]}
    known={f['evidence_id']:f for f in ledger['frames']};requested=[]
    for video in (('reference','candidate') if modality=='both' else (modality,)):
        if video not in ('reference','candidate'):raise ValueError('Unknown video')
        path=inp/(video+'.mp4');meta=video_metadata(path);ts=meta['timestamps'];start=ts[0]
        if times is None:
            indexes=sorted({round(i*(len(ts)-1)/(min(count,len(ts))-1)) for i in range(min(count,len(ts)))}) if len(ts)>1 else [0]
        else:
            indexes=[]
            for value in times:
                if value>ts[-1]-start+.12:raise ValueError(f'Requested time {value} exceeds {video} duration')
                indexes.append(min(range(len(ts)),key=lambda i:abs(ts[i]-start-value)))
            indexes=sorted(set(indexes))
        digest=sha(path);missing=[]
        for index in indexes:
            eid=('R' if video=='reference' else 'C')+f'{index:06d}'
            requested.append(eid)
            target=destination/(eid+'.png')
            if eid in known:
                if known[eid]['source_sha256']!=digest or sha(target)!=known[eid]['sha256']:raise ValueError('Existing frame binding changed')
                continue
            missing.append(index)
        if missing:
            # Decode one sequence, rather than starting ffmpeg once per frame.
            with tempfile.TemporaryDirectory(prefix='extract_',dir=destination) as folder:
                expression='+'.join(f'eq(n\\,{i})' for i in missing)
                subprocess.run([FFMPEG,'-v','error','-nostdin','-threads','2','-filter_threads','1','-i',str(path),
                    '-vf','select='+expression,*passthrough_flags(),'-frames:v',str(len(missing)),str(Path(folder)/'%06d.png')],
                    capture_output=True,check=True,timeout=180)
                for n,index in enumerate(missing,1):
                    eid=('R' if video=='reference' else 'C')+f'{index:06d}';target=destination/(eid+'.png')
                    (Path(folder)/f'{n:06d}.png').replace(target)
                    known[eid]={'evidence_id':eid,'video':video,'frame_index':index,'time_s':ts[index]-start,
                        'path':str(target.relative_to(out)),'sha256':sha(target),'source_sha256':digest,'size':meta['size']}
    ledger={'frames':sorted(known.values(),key=lambda x:(x['video'],x['frame_index'])),
            'viewed':False,'note':'Extraction proves availability, not that the model inspected the pixels.'}
    write(ledger_path,ledger)
    return {**ledger,'requested_ids':requested}


SHEET_LAYOUT={'columns':4,'rows_per_page':4,'tile_width':384,'image_height':216,
              'label_height':28,'header_height':32}
SHEET_SCHEMA='drivemirror-v2c-thumbnail-sheets/1'


def _sheet_geometry(slot_count):
    if not 1<=slot_count<=16:raise ValueError('A sheet page needs 1..16 slots')
    g=SHEET_LAYOUT;columns=min(slot_count,g['columns']);cell_h=g['image_height']+g['label_height']
    return columns,[columns*g['tile_width'],g['header_height']+math.ceil(slot_count/columns)*cell_h]


def _sheet_tile(out,frame):
    from PIL import Image
    g=SHEET_LAYOUT;tile=Image.new('RGB',(g['tile_width'],g['image_height']),(24,24,24))
    if frame is not None:
        with Image.open(_inside(out,frame['path'])) as source:
            thumb=source.convert('RGB');thumb.thumbnail(tile.size,Image.Resampling.LANCZOS)
            tile.paste(thumb,((tile.width-thumb.width)//2,(tile.height-thumb.height)//2))
    return tile


def _sheet_summary(out,page):
    return {k:page[k] for k in ('sheet_id','size','evidence_ids')}|{'path':str(out/page['path'])}


def _render_sheets(out,slots,destination,paired=False):
    from PIL import Image,ImageDraw,ImageFont
    out=Path(out).resolve();frames={f['evidence_id']:f for f in read(out/'evidence/frames.json')['frames']}
    if not 1<=len(slots)<=600:raise ValueError('Select 1..600 frame slots, paginated automatically')
    target=out/destination
    if Path(destination).is_absolute() or not target.resolve().is_relative_to(out):raise ValueError('Contact sheet must stay under output')
    ledger_path=out/'evidence/sheets.json'
    ledger=read(ledger_path) if ledger_path.exists() else {'schema':SHEET_SCHEMA,'pages':[]}
    if not schema_ok(ledger.get('schema'),SHEET_SCHEMA):raise ValueError('Unknown sheet ledger')
    existing={p['sheet_id']:p for p in ledger['pages']};pages=[];g=SHEET_LAYOUT
    try:font=ImageFont.truetype('DejaVuSans.ttf',16)
    except OSError:font=ImageFont.load_default()
    for offset in range(0,len(slots),16):
        part=slots[offset:offset+16];columns,size=_sheet_geometry(len(part));bound=[]
        for slot in part:
            frame=frames.get(slot.get('evidence_id'))
            if frame is None and slot.get('evidence_id') is not None:raise ValueError('Unknown sheet frame')
            if frame is None and (slot.get('video') not in ('reference','candidate') or not number(slot.get('requested_time_s'))):
                raise ValueError('Missing frame slot needs a real requested time and video')
            bound.append({**slot,'video':frame['video'] if frame else slot['video'],
                'frame_sha256':frame['sha256'] if frame else None,'time_s':frame['time_s'] if frame else None})
        recipe={'layout':g,'slots':bound,'paired':paired};sid='S'+canonical_sha(recipe)[:20]
        if sid in existing:
            page=existing[sid]
            if sha(_inside(out,page['path']))!=page['sha256']:raise ValueError('Existing sheet changed')
            pages.append(page);continue
        image=Image.new('RGB',size,'white');draw=ImageDraw.Draw(image)
        heading='REFERENCE / CANDIDATE - same elapsed-time samples' if paired else 'Video frame evidence - native IDs and actual timestamps'
        draw.text((6,6),heading,fill='black',font=font)
        for i,slot in enumerate(bound):
            x=(i%columns)*g['tile_width'];y=g['header_height']+(i//columns)*(g['image_height']+g['label_height'])
            frame=frames.get(slot.get('evidence_id'));label=slot['video'].upper()
            if frame:
                label+=f" {frame['evidence_id'].split('_crop_')[0]} {frame['time_s']:.3f}s"
                if 'crop_box' in frame:label+=' CROP'
            else:label+=f" -- no frame at {slot['requested_time_s']:.3f}s"
            draw.text((x+5,y+5),label,fill='black',font=font)
            image.paste(_sheet_tile(out,frame),(x,y+g['label_height']))
            slot['image_box']=[x,y+g['label_height'],x+g['tile_width'],y+g['label_height']+g['image_height']]
            slot['label']=label
        path=target.with_name(target.stem+'_'+sid+'.png');path.parent.mkdir(parents=True,exist_ok=True)
        image.save(path,format='PNG')
        page={'sheet_id':sid,'path':str(path.relative_to(out)),'sha256':sha(path),'size':size,
              'layout':dict(g),'paired':paired,'slots':bound,
              'evidence_ids':list(dict.fromkeys(s['evidence_id'] for s in bound if s.get('evidence_id')))}
        existing[sid]=page;pages.append(page)
    ledger['pages']=list(existing.values());write(ledger_path,ledger)
    return {'path':str(out/pages[0]['path']),'pages':[_sheet_summary(out,p) for p in pages],
        'evidence_ids':list(dict.fromkeys(e for p in pages for e in p['evidence_ids'])),
        'ledger':str(ledger_path),'viewed':False,
        'note':'View each needed sheet once; judge clear features directly. For unresolved detail, inspect native frames/crops only as needed. Cite native IDs, not invented frames.'}


def contact_sheet(output_dir,evidence_ids,destination='evidence/selected.png'):
    # Caller order is preserved, including native crops. No unbounded tall sheet.
    return _render_sheets(output_dir,[{'evidence_id':eid} for eid in evidence_ids],destination)


def overview(input_dir,output_dir,times=None,count=12,start=None,end=None):
    """Bounded paired pages on a common clock; never extend a clip's last frame."""
    inp=Path(input_dir).resolve();out=Path(output_dir).resolve()
    meta={v:video_metadata(inp/(v+'.mp4')) for v in ('reference','candidate')}
    timelines={v:[t-m['timestamps'][0] for t in m['timestamps']] for v,m in meta.items()}
    last=max(ts[-1] for ts in timelines.values())
    if times is not None and (start is not None or end is not None):raise ValueError('Use explicit times OR a start/end window')
    if not 2<=count<=100:raise ValueError('Frame count must be 2..100')
    if times is None:
        lo=0 if start is None else start;hi=last if end is None else end
        if not number(lo) or not number(hi) or not 0<=lo<=hi<=last+.000001:raise ValueError('Window outside video timelines')
        times=[lo+(hi-lo)*i/(count-1) for i in range(count)]
        # Preserve both endpoints when clips have different lengths.
        times+= [ts[-1] for ts in timelines.values() if lo<=ts[-1]<=hi]
    if not times or len(times)>200 or any(not number(t) or not 0<=t<=last+.000001 for t in times):
        raise ValueError('Use 1..200 finite times inside at least one clip')
    slots=[];previous=None;requested={v:[] for v in timelines}
    for t in sorted(set(times)):
        pair=[]
        for v,ts in timelines.items():
            index=min(range(len(ts)),key=lambda i:abs(ts[i]-t)) if t<=ts[-1]+.000001 else None
            eid=(('R' if v=='reference' else 'C')+f'{index:06d}') if index is not None else None
            pair.append({'evidence_id':eid,'video':v,'requested_time_s':t})
            if index is not None:requested[v].append(ts[index])
        identity=tuple(s['evidence_id'] for s in pair)
        if identity!=previous:slots.extend(pair);previous=identity
    for v,ts in requested.items():
        if ts:extract_frames(inp,out,v,sorted(set(ts)),count)
    result=_render_sheets(out,slots,'evidence/paired',paired=True)
    result['timeline_end_s']={v:ts[-1] for v,ts in timelines.items()}
    return result


def verify_sheets(out,frames):
    """Validate native-frame mapping and thumbnail pixels; labels are metadata too."""
    from PIL import Image,ImageChops
    out=Path(out);path=out/'evidence/sheets.json'
    if not path.exists():return {}
    ledger=read(path)
    if not schema_ok(ledger.get('schema'),SHEET_SCHEMA):raise ValueError('Unknown sheet ledger')
    pages={p['sheet_id']:p for p in ledger['pages']}
    if len(pages)!=len(ledger['pages']):raise ValueError('Duplicate sheet ID')
    g=SHEET_LAYOUT
    for page in pages.values():
        columns,size=_sheet_geometry(len(page['slots']))
        if page['layout']!=g or page['size']!=size:raise ValueError('Sheet layout/dimensions mismatch')
        if sha(_inside(out,page['path']))!=page['sha256']:raise ValueError('Sheet hash mismatch')
        recipe_slots=[];ids=[]
        with Image.open(out/page['path']) as source:
            image=source.convert('RGB')
            if list(image.size)!=size:raise ValueError('Sheet image size mismatch')
            for i,slot in enumerate(page['slots']):
                frame=frames.get(slot.get('evidence_id'));ids+=([slot['evidence_id']] if frame else [])
                if slot.get('evidence_id') is not None and frame is None:raise ValueError('Sheet cites unknown native frame')
                if frame and any(slot.get(k)!=frame[v] for k,v in [('video','video'),('time_s','time_s'),('frame_sha256','sha256')]):
                    raise ValueError('Sheet source binding mismatch')
                if not frame and (slot.get('video') not in ('reference','candidate') or not number(slot.get('requested_time_s'))):
                    raise ValueError('Invalid missing-frame slot')
                x=(i%columns)*g['tile_width'];y=g['header_height']+(i//columns)*(g['image_height']+g['label_height'])+g['label_height']
                box=[x,y,x+g['tile_width'],y+g['image_height']]
                if slot['image_box']!=box:raise ValueError('Sheet tile position mismatch')
                if ImageChops.difference(image.crop(box),_sheet_tile(out,frame)).getbbox():
                    raise ValueError('Sheet thumbnail pixels differ from native evidence')
                recipe_slots.append({k:v for k,v in slot.items() if k not in ('image_box','label')})
        if page['evidence_ids']!=list(dict.fromkeys(ids)):raise ValueError('Sheet evidence mapping mismatch')
        if page['sheet_id']!='S'+canonical_sha({'layout':g,'slots':recipe_slots,'paired':page['paired']})[:20]:
            raise ValueError('Sheet recipe changed')
    return pages


def compact_frames(output_dir,result):
    out=Path(output_dir).resolve();wanted=set(result['requested_ids'])
    return {'frames':[{k:f[k] for k in ('evidence_id','video','frame_index','time_s','size')}|{'path':str(out/f['path'])}
                      for f in result['frames'] if f['evidence_id'] in wanted],
            'ledger':str(out/'evidence/frames.json'),'viewed':False}


def crop_frame(output_dir, evidence_id, box):
    from PIL import Image
    out=Path(output_dir).resolve();ledger=read(out/'evidence/frames.json')
    frames={f['evidence_id']:f for f in ledger['frames']};frame=frames[evidence_id]
    if 'crop_box' in frame:raise ValueError('Crop a native frame, not an earlier crop')
    with Image.open(_inside(out,frame['path'])) as source:
        w,h=source.size
        if len(box)!=4 or any(type(v)is not int for v in box) or not 0<=box[0]<box[2]<=w or not 0<=box[1]<box[3]<=h:
            raise ValueError('Use an in-frame native-pixel crop: left top right bottom')
        eid=evidence_id+'_crop_'+'_'.join(map(str,box));target=out/'evidence'/(eid+'.png')
        source.crop(box).save(target)
    record={**frame,'evidence_id':eid,'crop_box':box,'path':str(target.relative_to(out)),
            'sha256':sha(target),'size':[box[2]-box[0],box[3]-box[1]]}
    frames[eid]=record;ledger['frames']=list(frames.values());write(out/'evidence/frames.json',ledger)
    return record


def main(argv=None):
    """In-container CLI; prints one JSON object and returns 0 on success."""
    parser=argparse.ArgumentParser(prog='python3 -m drivemirror.eval.fidelity.runtime_v2c',description=__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter);sub=parser.add_subparsers(dest='command',required=True)
    for name in ('validate','frames','overview','packet'):
        p=sub.add_parser(name);p.add_argument('--input-dir',type=Path,default=Path('/workspace/input'))
        if name!='packet':p.add_argument('--output-dir',type=Path,default=Path('/workspace/output'))
        if name=='frames':
            p.add_argument('--video',choices=['both','reference','candidate'],default='both');p.add_argument('--times',nargs='+',type=float);p.add_argument('--count',type=int,default=12)
        if name=='overview':
            p.add_argument('--times',nargs='+',type=float);p.add_argument('--count',type=int,default=12)
            p.add_argument('--start',type=float);p.add_argument('--end',type=float)
        if name=='packet':p.add_argument('--checkpoint',required=True)
    p=sub.add_parser('sheet');p.add_argument('--output-dir',type=Path,default=Path('/workspace/output'));p.add_argument('--ids',nargs='+',required=True);p.add_argument('--destination',default='evidence/selected.png')
    p=sub.add_parser('crop');p.add_argument('--output-dir',type=Path,default=Path('/workspace/output'));p.add_argument('--id',required=True);p.add_argument('--box',nargs=4,type=int,required=True)
    args=parser.parse_args(argv)
    try:
        if args.command=='validate':
            result=validate_artifacts(args.input_dir,args.output_dir);write(args.output_dir/'validation.json',result)
            if result['valid']:write(args.output_dir/'stage_result.json',{'schema':STAGE_SCHEMA,'pair_id':result['pair_id'],'stage':result['stage'],'delivery_valid':True,'summary':result.get('summary')})
        elif args.command=='overview':result=overview(args.input_dir,args.output_dir,args.times,args.count,args.start,args.end)
        elif args.command=='frames':
            if args.video=='both' and (len(args.times) if args.times else args.count)>3:
                result=overview(args.input_dir,args.output_dir,args.times,args.count)
            else:
                extracted=extract_frames(args.input_dir,args.output_dir,args.video,args.times,args.count)
                result=(contact_sheet(args.output_dir,extracted['requested_ids']) if len(extracted['requested_ids'])>6
                        else compact_frames(args.output_dir,extracted))
        elif args.command=='sheet':result=contact_sheet(args.output_dir,args.ids,args.destination)
        elif args.command=='crop':
            frame=crop_frame(args.output_dir,args.id,args.box)
            result={k:frame[k] for k in ('evidence_id','video','frame_index','time_s','size','crop_box')}|{'path':str(args.output_dir/frame['path'])}
        else:
            bank=read(args.input_dir/'rubrics.json');_,points,_=tree(bank)
            result={'case_id':bank['case_id'],'checkpoint':points[args.checkpoint],
                    'input_fingerprint':canonical_sha(read(args.input_dir/'inputs.json'))}
        print(json.dumps(result,ensure_ascii=False,allow_nan=False));return 0 if result.get('valid',True) else 1
    except (OSError,ValueError,KeyError,subprocess.SubprocessError) as exc:
        print(json.dumps({'error_type':type(exc).__name__,'message':str(exc)[:300]}));return 1


if __name__=='__main__':
    raise SystemExit(main())
