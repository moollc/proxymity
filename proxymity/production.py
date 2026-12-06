from __future__ import annotations
import json, re
from pathlib import Path
from typing import Any
from .audioplan import plan_audio
from .common import StageError, ffprobe, evidence, identity
from .preflight import inventory_one
from .formats import DEFAULT_FORMAT, DEFAULT_PRORES_ENCODER, FORMATS, validate_format, validate_prores_encoder, has_bitrate
from . import resolve_decode
from . import osdeps

def safe(value: str) -> str:
    return osdeps.reserved_name_fix(re.sub(r'[^A-Za-z0-9._-]+', '_', value).strip('._') or 'clip')

def compare_selected_mapping(pool: Any, selected: Any) -> str:
    """Compare the explicit selected-item slots that Resolve exposes."""
    if not isinstance(pool, dict) or not isinstance(selected, dict): return 'unavailable'
    if pool.get('embedded_audio_channels') != selected.get('embedded_audio_channels') or pool.get('linked_audio', {}) != selected.get('linked_audio', {}): return 'conflict'
    pt, st = pool.get('track_mapping'), selected.get('track_mapping')
    if not isinstance(pt, dict) or not isinstance(st, dict) or not st: return 'unavailable'
    for key, track in st.items():
        reference = pt.get(key)
        if not isinstance(track, dict) or not isinstance(reference, dict): return 'uncomparable'
        if track.get('channel_idx') != reference.get('channel_idx') or bool(track.get('mute')) != bool(reference.get('mute')): return 'conflict'
    return 'selected_slots_match'

def find_pool_items(project: Any, wanted: list[dict[str, Any]]) -> tuple[list[Any], list[str]]:
    """Media Pool items for saved-list entries ({'clip_id','path','name'}), in list order: by Resolve clip id first, else the item with the same file path
    (a clip that was imported again). Returns (items found, names not found). Read-only."""
    pool, stack = [], [project.GetMediaPool().GetRootFolder()]
    while stack:
        folder = stack.pop()
        pool += list(folder.GetClipList() or [])
        stack += list(folder.GetSubFolderList() or [])
    by_id, by_path = {}, {}
    for it in pool:
        try:
            by_id[it.GetUniqueId()] = it
            fp = it.GetClipProperty('File Path') or ''
            if fp: by_path.setdefault(str(Path(fp).expanduser().resolve()), []).append(it)
        except Exception: continue
    found, missing, used = [], [], set()
    for w in wanted:
        it = by_id.get(w.get('clip_id'))
        if it is None and w.get('path'):
            it = next((c for c in by_path.get(str(Path(w['path']).expanduser().resolve()), []) if c.GetUniqueId() not in used), None)
        if it is None: missing.append(str(w.get('name') or w.get('clip_id'))); continue
        uid = it.GetUniqueId()
        if uid in used: continue
        used.add(uid); found.append(it)
    return found, missing

def resolve_snapshot_for(resolve: Any, wanted: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """The same rows as resolve_snapshot, for the clips of a saved list instead of the current selection. Returns (snapshot, names not found)."""
    return resolve_snapshot(resolve, wanted)

def resolve_snapshot(resolve: Any, wanted: list[dict[str, Any]] | None = None) -> Any:
    """Read selected Media Pool items (or, with `wanted`, the items of a saved list) and native mappings; never mutates Resolve."""
    project=resolve.GetProjectManager().GetCurrentProject()
    if not project: raise StageError('No active Resolve project')
    rows=[]; missing=[]
    if wanted is None: items=project.GetMediaPool().GetSelectedClips() or []
    else: items,missing=find_pool_items(project,wanted)
    for item in items:
        props=item.GetClipProperty() or {}; path=props.get('File Path') or props.get('FilePath')
        if not path: continue
        raw=item.GetAudioMapping()
        try: mapping=json.loads(raw) if isinstance(raw,str) else raw
        except (TypeError,json.JSONDecodeError): mapping=None
        try: metadata = item.GetMetadata() or {}
        except (AttributeError, TypeError, RuntimeError): metadata = {}
        if not isinstance(metadata, dict): metadata = {}
        keys = {'scene':'Scene', 'take':'Take', 'shot':'Shot', 'angle':'Angle', 'camera':'Camera #', 'date_recorded':'Date Recorded'}
        burn_metadata = {out: str(metadata.get(key) or props.get(key) or '') for out, key in keys.items()}
        burn_metadata['file_path'] = str(Path(path).expanduser().resolve())
        linked = mapping.get('linked_audio', {}) if isinstance(mapping, dict) else {}
        linked_paths = {str(v.get('path')) for v in linked.values() if isinstance(v, dict) and v.get('path')} if isinstance(linked, dict) else set()
        burn_metadata['synced_audio_name'] = Path(next(iter(linked_paths))).name if len(linked_paths) == 1 else ''
        rows.append({'clip_id':item.GetUniqueId(),'name':item.GetName(),'path':str(Path(path).expanduser().resolve()),'existing_proxy':props.get('Proxy Media Path','') or '', 'audio_mapping_raw':raw,'audio_mapping':mapping,'burnin_metadata':burn_metadata,'source_properties':{key: props.get(key) for key in ('Resolution', 'FPS', 'Start TC')}})
    # Only inspect selected timeline items; no project-wide scan or project mutation.
    timeline = project.GetCurrentTimeline()
    selected = []
    if timeline:
        try:
            for item in timeline.GetSelectedClips() or []:
                pool = item.GetMediaPoolItem()
                if not pool: continue
                raw = item.GetSourceAudioChannelMapping()
                try: mapping = json.loads(raw) if isinstance(raw, str) else raw
                except (TypeError, json.JSONDecodeError): mapping = None
                selected.append({'clip_id': pool.GetUniqueId(), 'timeline_item_id': item.GetUniqueId(), 'timeline_name': timeline.GetName(), 'timeline_id': timeline.GetUniqueId(), 'mapping': mapping})
        except Exception as exc:
            selected.append({'inspection_error': str(exc)})
    for row in rows:
        contexts = [x for x in selected if x.get('clip_id') == row['clip_id']]
        for context in contexts:
            # Different native mapping schemas cannot safely be equated.
            context['comparison'] = compare_selected_mapping(row['audio_mapping'], context.get('mapping'))
        row['selected_timeline_contexts'] = contexts
        row['timeline_inspection'] = 'selected_items_only' if not any(x.get('inspection_error') for x in selected) else 'unavailable'
    snap={'project_id':project.GetUniqueId(),'project_name':project.GetName(),'clips':rows}
    return snap if wanted is None else (snap,missing)

def mapped_indices(mapping: dict[str,Any]) -> list:
    """The source channel (0 = silence, -1 = unreadable) of every output slot Resolve's own mapping defines, in order."""
    out=[]; tracks=mapping.get('track_mapping') if isinstance(mapping,dict) else None
    if not isinstance(tracks,dict): return out
    for _,row in sorted(tracks.items(),key=lambda x:int(x[0]) if str(x[0]).isdigit() else 0):
        if not isinstance(row,dict) or not isinstance(row.get('channel_idx'),list): continue
        idx=row['channel_idx']
        if row.get('mute') is True: out+=[0]*max(1,len(idx)); continue
        for raw in idx:
            try: out.append(int(raw))
            except (TypeError,ValueError): out.append(-1)
    return out

def extra_tracks(mapping: dict[str,Any], original: int):
    """Resolve may map MORE output tracks than the clip has audio channels (for example 8 camera + 7 recorder channels as 15 mono tracks).
    A proxy always carries exactly the source's own number of audio tracks (editors refuse to link a proxy with a different count), so the
    surplus is not carried. None when there is no surplus; otherwise plain numbers for the window and the report."""
    idx=mapped_indices(mapping); extra=idx[original:]
    if not extra: return None
    return {'code':'mapping_tracks_not_carried','source_tracks':original,'resolve_tracks':len(idx),'not_carried':len(extra),
            'camera':sum(1 for i in extra if 0<i<=original),'recorder':sum(1 for i in extra if i>original),'silent':sum(1 for i in extra if i<=0)}

def audio_inputs(clip: dict[str,Any], mapping: dict[str,Any]):
    original=int(clip['original_embedded_audio_channel_count']); linked=mapping.get('linked_audio') or {}; tracks=mapping.get('track_mapping') or {}
    inputs=[{'input_id':'original','path':clip['path'],'channel_count':original,'duration_seconds':clip['video']['duration_seconds'],'sample_rate':48000,'audio_streams':clip['embedded_audio_streams'],'offset':{'unit':'rational_seconds','numerator':0,'denominator':1}}]
    blockers=[]; global_channels={n:('original',n) for n in range(1,original+1)}; next_global=original+1
    if not isinstance(linked,dict): blockers.append('linked_audio mapping is malformed'); linked={}
    for key,value in sorted(linked.items(),key=lambda x:int(x[0])):
        iid=f'linked_{key}'; path=value.get('path') if isinstance(value,dict) else None
        try: declared=int(value.get('channels'))
        except (TypeError,ValueError): declared=0; blockers.append(f'linked audio {key} declared channel count missing/invalid')
        if declared<=0: continue
        start=next_global
        for local in range(1,declared+1): global_channels[next_global]=(iid,local); next_global+=1
        probe=None; streams=[]; rate=0; duration=0.0; actual=0; source_identity=None
        if not path or not Path(path).is_file(): blockers.append(f'linked audio {key} path missing: {path}')
        else:
            source_identity=identity(path); probe=evidence(path, 'probe', lambda: ffprobe(path));  # noqa: B023 (called in the same iteration)
            if identity(path)!=source_identity: raise StageError(f'linked audio changed during probe: {path}')
            streams=[s for s in probe.get('streams',[]) if s.get('codec_type')=='audio']; actual=sum(int(s.get('channels') or 0) for s in streams)
            rate=int(next((s.get('sample_rate') for s in streams if s.get('sample_rate')),0) or 0); duration=float(probe.get('format',{}).get('duration') or 0)
            if actual!=declared: blockers.append(f'linked audio {key} declares {declared} channel(s), ffprobe found {actual}')
            if rate<=0: blockers.append(f'linked audio {key} sample rate unavailable')
        try: offset=int(value.get('offset'))
        except (TypeError,ValueError): blockers.append(f'linked audio {key} offset samples unavailable'); offset=0
        rows=[{'stream_index':s['index'],'channels':s.get('channels'),'sample_rate':int(s['sample_rate']) if str(s.get('sample_rate','')).isdigit() else None} for s in streams]
        inputs.append({'input_id':iid,'path':str(Path(path).resolve()) if path else None,'channel_count':declared,'duration_seconds':duration,'sample_rate':rate,'audio_streams':rows,'offset':{'unit':'samples','numerator':offset,'denominator':1,'sample_rate':rate},'source_identity':source_identity,'linked_input_index':int(key),'declared_global_channel_start':start})
    slots=[]
    if not isinstance(tracks,dict): blockers.append('track_mapping is malformed'); tracks={}
    output_slot=1
    for track_key,row in sorted(tracks.items(),key=lambda x:int(x[0])):
        if not isinstance(row,dict): blockers.append(f'track mapping {track_key} malformed'); continue
        indices=row.get('channel_idx')
        if not isinstance(indices,list): blockers.append(f'track mapping {track_key} lacks channel_idx list'); continue
        if row.get('mute') is True:
            for _ in range(max(1,len(indices))):
                slots.append({'output_slot':output_slot,'input_id':'silence','channel':1}); output_slot+=1
            continue
        for raw_index in indices:
            try: index=int(raw_index)
            except (TypeError,ValueError): blockers.append(f'track mapping {track_key} has invalid channel index {raw_index!r}'); output_slot+=1; continue
            if index==0:
                slots.append({'output_slot':output_slot,'input_id':'silence','channel':1})
            elif index in global_channels:
                iid,channel=global_channels[index]; slots.append({'output_slot':output_slot,'input_id':iid,'channel':channel})
            else: blockers.append(f'track mapping {track_key} refers to unavailable global channel {index}')
            output_slot+=1
    if output_slot-1>original:   # surplus Resolve tracks are not carried: the proxy keeps the source's own track count
        note=extra_tracks(mapping,original)
        if note: clip.setdefault('audio_notes',[]).append(note)
        slots=[s for s in slots if s['output_slot']<=original]
    while output_slot<=original:
        slots.append({'output_slot':output_slot,'input_id':'original','channel':output_slot}); output_slot+=1
    return inputs,slots,blockers

def video_block(fmt:str,scale_divisor:int,kbps:int,prores_encoder:str=DEFAULT_PRORES_ENCODER)->dict[str,Any]:
    """H.264 keeps the exact current block; ProRes/DNxHR carry no bitrate (intra, variable)."""
    f=FORMATS[fmt]
    if fmt==DEFAULT_FORMAT:
        return {'container':'mov','format':fmt,'codec':'libx264','profile':'high','bit_depth':8,'pix_fmt':'yuv420p','gop':1,'b_frames':0,'scale_divisor':scale_divisor,'video_bitrate_kbps':int(kbps),'bitrate_status':'USER_EDITABLE_PRODUCTION_TARGET'}
    block={'container':'mov','format':fmt,'codec':f['codec'],'profile':f['profile'],'bit_depth':10 if '10le' in f['pix_fmt'] else 8,'pix_fmt':f['pix_fmt'],'scale_divisor':scale_divisor,'bitrate_status':'NOT_APPLICABLE_INTRA_FORMAT'}
    if f['codec']=='prores' and validate_prores_encoder(prores_encoder)!=DEFAULT_PRORES_ENCODER: block['prores_encoder']=prores_encoder   # only when not the default, so a default run's spec (and its fingerprint) is exactly what it was
    return block

MAX_REPLICATE_LEVELS=8

def replicated_folders(source_path:str,levels:int)->tuple[str,...]:
    """The last `levels` folder names above a clip, outermost first (levels 2 on /Volumes/SSD/Day1/A001/x.mov -> ('Day1','A001')).
    A shorter path gives whatever folders there are. `/Volumes` itself is not a folder level, the drive name is. 0 -> ()."""
    if levels<=0: return ()
    anchor=Path(source_path).anchor   # '/' on macOS, 'C:\\' or a UNC share on Windows: never a folder level
    parts=[x for x in Path(source_path).parent.parts if x not in ('/','','.','..',anchor)]
    if parts and parts[0]=='Volumes': parts=parts[1:]
    return tuple(parts[-levels:])

class _RunBlocker(StageError):
    """A problem with the whole run (not one clip): never skipped."""

def iter_production_specs(snapshot:dict[str,Any],output_root:str,run_root:str,bitrates:dict[str,int],*,cancel_file:str|None=None,progress_file:str|None=None,scale_divisor:int=4,burnin_filename:bool=True,burnin_timecode:bool=True,verify_full_hash:bool=False,fmt:str=DEFAULT_FORMAT,lut:dict|None=None,replicate_levels:int=0,skipped:list|None=None,only_clip_ids:set|None=None,burnin_style:str='classic',burnin_layout:dict|None=None,burnin_enabled:bool=True,decode_method:str='frames',progress_gate=None,prores_encoder:str=DEFAULT_PRORES_ENCODER,burnin_frame:bool=True,burnin_rate:bool=True,burnin_res:bool=False,burnin_custom:str='',resume:bool=False):
    """Yields one job spec per clip, each as soon as THAT clip is ready (decoded if it needs Resolve). The caller encodes it before asking for the next,
    so the first proxies appear after minutes, not after every clip has been decoded. only_clip_ids: prepare just these (resume)."""
    fmt=validate_format(fmt); prores_encoder=validate_prores_encoder(prores_encoder)
    if type(replicate_levels) is not int or not 0<=replicate_levels<=MAX_REPLICATE_LEVELS: raise StageError(f'Folder levels must be a whole number from 0 to {MAX_REPLICATE_LEVELS}')
    root=Path(output_root).expanduser().resolve(); run=Path(run_root).expanduser().resolve()
    if not root.is_dir(): raise StageError('Choose an existing output folder')
    if scale_divisor not in {1,2,4}: raise StageError('Output size must be quarter (4), half (2), or full (1)')
    specs=[]
    rows=snapshot.get('clips',[])
    wanted=lambda r: only_clip_ids is None or r['clip_id'] in only_clip_ids
    # Proxies go straight into the chosen folder (levels 0) or into a copy of the source folder names below it. Before any (slow)
    # decoding: two clips that would get the same file name in the same folder, or a name already there, stop the run with a clear reason.
    planned:dict[tuple[str,str],str]={}
    for row in (r for r in rows if wanted(r)):
        folder=root.joinpath(*replicated_folders(row['path'],replicate_levels)); name=Path(row['path']).stem+'.mov'
        where=str(folder.relative_to(root)) if folder!=root else 'the output folder'
        key=(str(folder),name.lower())
        if key in planned: raise StageError(f"{row['name']} and {planned[key]} would both be saved as {name} in {where}. Tick Replicate source folders and raise the levels so they land in different folders.")
        planned[key]=row['name']
        if (folder/name).exists(): raise StageError(f"{name} already exists in {where}; nothing is overwritten. Move or rename it, or choose another output folder.")
    for index,row in enumerate(rows):
        if not wanted(row): continue
        try:
            context={'current':index+1,'total':len(rows)}
            if progress_file and (progress_gate is None or progress_gate()):
                from .ui_settings import atomic_write_text
                atomic_write_text(Path(progress_file), json.dumps({**context,'state':'preflight','clip':row.get('name',row['clip_id']),'frame':0,'frame_count':1}, ensure_ascii=False))
            probe_path=row['path']; row_divisor=scale_divisor; decoded=None
            if resolve_decode.is_resolve_only(row['path']):
                # ffmpeg cannot read this camera format: Resolve decodes it (read-only), and the decoded picture file is the source from here on.
                _last={'done':0,'total':1,'paused':None}
                def _decode_write(_ctx=context,_name=row.get('name',row['clip_id'])):
                    if progress_file and (progress_gate is None or progress_gate()):   # while the encode of the previous clip runs, it owns the progress display
                        from .ui_settings import atomic_write_text
                        atomic_write_text(Path(progress_file), json.dumps({**_ctx,'state':'decoding','clip':_name,'frame':_last['done'],'frame_count':_last['total']*2,'paused':_last['paused']}, ensure_ascii=False))  # noqa: B023 (called in the same iteration)
                def _decode_progress(done,total):
                    _last.update(done=done,total=total); _decode_write()  # noqa: B023 (called in the same iteration)
                def _decode_status(reason):   # paused by the user / Resolve busy / waiting for Resolve to come back
                    _last['paused']=reason; _decode_write()  # noqa: B023 (called in the same iteration)
                try:
                    decoded=resolve_decode.decode_clip(row['path'],run/'resolve-decode'/safe(row['clip_id']),scale_divisor,cancel_file=cancel_file,progress=_decode_progress,status=_decode_status,method=decode_method)
                except resolve_decode.DecodeError as exc:
                    raise StageError(f"{row['name']}: Resolve could not decode it: {exc}") from exc
                probe_path=decoded['path']; row_divisor=1
            clip=inventory_one({'clip_id':row['clip_id'],'path':probe_path,'display_name':Path(row['path']).name},cancel_file=cancel_file,progress_file=(progress_file if (progress_gate is None or progress_gate()) else None),progress_context=context)
            clip['burnin_metadata'] = {**dict(row.get('burnin_metadata') or {}), 'file_path': str(row['path'])}
            if not clip['video']['present'] or not clip['video']['frame_count']: raise StageError(f"{row['name']}: decoded frame count unavailable")
            fps=clip['video']['stored_fps']; rate=f"{fps['numerator']}/{fps['denominator']}" if fps else ''
            from .common import rate_bucket
            bucket=rate_bucket(rate)
            if not bucket: raise StageError(f"{row['name']}: unsupported exact frame rate {rate}")
            mapping=row.get('audio_mapping')
            if not isinstance(mapping,dict) or not isinstance(mapping.get('embedded_audio_channels'),int): raise StageError(f"{row['name']}: native audio mapping unavailable")
            if mapping['embedded_audio_channels']!=clip['original_embedded_audio_channel_count']: raise StageError(f"{row['name']}: Resolve and ffprobe embedded channel counts disagree")
            inputs,slots,blockers=audio_inputs(clip,mapping); clip['mapping_snapshots']={'source_media_pool':{'slots':slots},'selected_timeline_override':None}; plan=plan_audio(clip,inputs); blockers+=plan.get('blockers',[])
            if blockers: raise StageError(f"{row['name']}: audio plan blocked: {'; '.join(blockers)}")
            bitrate_tok=f"{bitrates[bucket]}k" if has_bitrate(fmt) else fmt
            lut_tok=f"-lut{lut['id']}" if lut else ''
            variant=f"{safe(row['clip_id'])}-{bitrate_tok}{lut_tok}-{plan['plan_hash'][:10]}"; dest=root.joinpath(*replicated_folders(row['path'],replicate_levels))
            src=Path(row['path']).resolve()
            if src==dest or src in dest.parents or dest in src.parents or root in src.parents or src in root.parents: raise _RunBlocker('output folder must be outside the protected source tree')
            for linked_input in inputs[1:]:
                linked=Path(linked_input['path']).resolve()
                if root==linked or root in linked.parents or linked in root.parents: raise _RunBlocker('output folder must be outside linked audio source trees')
            if not clip['video'].get('timecode'): raise StageError(f"{row['name']}: source timecode unavailable")
            if resume:
                if not dest.is_dir(): raise _RunBlocker('This run belongs to a different output folder. Choose that folder first.')
            else:
                dest.mkdir(parents=True,exist_ok=True)
            spec_out=({'verify_full_hash':bool(verify_full_hash),'lut':lut,'mode':'production','production_enabled':True,'protected_sources':True,'execution_enabled':True,'output_root':str(dest),'output_layout':{'replicate_levels':replicate_levels,'folders':list(replicated_folders(row['path'],replicate_levels))},'run_id':variant,'clip':clip,'audio_plan':plan,'inputs':inputs,
              'video': video_block(fmt,row_divisor,bitrates[bucket],prores_encoder),
              'burn_in':{'enabled':bool(burnin_enabled),'filename':bool(burnin_filename),'timecode':bool(burnin_timecode),'frame':bool(burnin_frame),'rate':bool(burnin_rate),'res':bool(burnin_res),'custom':str(burnin_custom),'style':burnin_style,'layout':burnin_layout,'source_size':_row_size(row)},
              'audio':{'encoding':'pcm_s16le','grouping':'one mono stream per original embedded slot','sample_rate':48000},
              'qa':{'production_mapping_plan_status':'SNAPSHOTTED_NOT_PLAYBACK_VALIDATED','source_media_pool_mapping':mapping,'planned_audio_slots':plan['slots']},
              'mapping_context':{'kind':'custom_routing' if mapping.get('routing_custom') else 'media_pool_default','selected_timeline_contexts':row.get('selected_timeline_contexts',[]),'timeline_inspection':row.get('timeline_inspection','not_checked')},
              'native':{'project_id':snapshot['project_id'],'clip_id':row['clip_id'],'source_path':row['path'],'existing_proxy':row.get('existing_proxy',''),**({'resolve_decode':decoded} if decoded else {})},'run_dir':str(run/safe(row['clip_id'])/variant)})
            specs.append(spec_out); yield spec_out
        except _RunBlocker: raise
        except StageError as exc:
            # one clip that cannot be made (bad audio count, unsupported rate, Resolve refusing it...) must not throw away the others
            if skipped is None: raise
            skipped.append({'clip_id':row['clip_id'],'name':row.get('name',row['clip_id']),'reason':str(exc)})
            continue
    if not specs and skipped: raise StageError('No clip could be made: '+'; '.join(s['reason'] for s in skipped[:3])+(f' (and {len(skipped)-3} more)' if len(skipped)>3 else ''))
    if not specs: raise StageError('Select one or more video clips in the Media Pool')

def _row_size(row):
    """The camera's own picture size (for the 'resolution' burn-in field), from the clip row the window shows."""
    m=re.match(r'\s*(\d+)\s*[x\u00d7]\s*(\d+)',str(row.get('resolution') or ''))
    return [int(m.group(1)),int(m.group(2))] if m else None

def make_production_specs(*args,**kwargs):
    """All specs at once (tests, tools). The worker uses iter_production_specs."""
    return list(iter_production_specs(*args,**kwargs))
