from __future__ import annotations
import json,os,queue,sys,threading,uuid
from pathlib import Path
from .ui_settings import atomic_write_text
from .encode import build_job,run_job
from .production import iter_production_specs
from .formats import resolve_prores_encoder, is_prores, validate_format
from . import resolve_decode
from . import osdeps

class _FinishStop(Exception):
    """The user asked to finish the file in progress and then stop (the rest of the queue stays unmade and can be resumed)."""

def _voice_wanted(cfg):
    """The spoken result at the end of a run: off with SPEAK=0, or when the user switched Voice alerts off in the window (read now, so a change during the run counts)."""
    if os.environ.get('SPEAK')=='0': return False
    pref=cfg.get('voice_pref')
    try: return bool(json.loads(Path(pref).read_text(encoding='utf-8')).get('on',True)) if pref else True
    except Exception: return True

def _make_reel(rc,made_paths,payload,update,total_clips,cancel):
    """After the proxies exist: join them (new ones plus ones already in the output folder) in the listed order into the reel. 'Reel only' then clears the
    temporary parts this run made, but only once the reel verified; anything that did not verify is kept and reported."""
    from . import reel
    paths=[]
    for cid in rc.get('order_ids') or []:
        p=(rc.get('existing') or {}).get(cid) or made_paths.get(cid)
        if p and Path(p).is_file(): paths.append(p)
    spec={k:rc[k] for k in ('name','folder','container','audio','tc_start','order')}
    def progress(f): update({'state':'reel','current':total_clips,'total':total_clips,'clip':'Making the reel: '+rc['name'],'frame':int(f*1000),'frame_count':1000})
    res=reel.make_reels(paths,spec,progress=progress,cancelled=lambda: Path(cancel).exists())
    payload['reels']=res
    payload['reel_mode']=rc.get('mode','with_proxies')
    if rc.get('mode')=='only':
        payload['reel_only']=True
        if res['status']=='PASS' and not res['refused']:
            work=Path(rc['work_root'])
            if '.Proxymity-reel-parts' in work.parts:   # only ever the temporary folder this run made: its parts and the encoder's hidden .partial links to them
                for f in list(work.iterdir()):
                    try:
                        if f.is_file() or f.is_symlink(): f.unlink()
                    except OSError: pass
                for d in (work,work.parent):
                    try: d.rmdir()
                    except OSError: pass
            payload['reel_parts_cleared']=True
        else:
            payload['reel_parts_cleared']=False
            payload['reel_note']='The reel did not fully verify, so the parts made for it were kept in the folder .Proxymity-reel-parts.'
    if res['status'] in ('FAIL','PARTIAL') and payload.get('status')=='PASS':
        payload['status']='FAIL'
        payload['error']='Reel: '+(res.get('error') or '; '.join(r['why'] for r in res['refused'][:2]))

def main():
    print('Proxy worker started', flush=True)
    cfg=json.loads(Path(sys.argv[1]).read_text()); report=Path(cfg['report']); progress=Path(cfg['progress']); results=[]; notes_log=[]; decode_modes={}; made_paths={}; ran_to_end=False
    progress.parent.mkdir(parents=True,exist_ok=True)
    skipped=list(cfg.get('skipped') or [])   # clips the preflight could not make (kept across a resume)
    os.environ['PROXYMITY_CANCEL_FILE'] = cfg['cancel']
    _cp=Path(cfg['cancel']); finish_file=_cp.with_name(_cp.name.replace('CANCEL','FINISH',1))   # 'finish this file, then stop'
    req=cfg.get('request') or {}
    os.environ['PROXYMITY_HWDECODE']='1' if req.get('hw_decode',False) else '0'   # the setting "Hardware decoding" (proxymity/hwdecode.py proves it per codec before use)
    prores_encoder,encoder_note=resolve_prores_encoder(req.get('prores_encoder','ffmpeg'),req.get('format','h264_allI'))   # the setting "ProRes encoder": probes (once) only when Apple is asked for on a ProRes format; otherwise falls back to ffmpeg with a note
    all_ids=[c['clip_id'] for c in (req.get('snapshot') or {}).get('clips',[])]
    specs=list(cfg.get('specs') or [])                       # already prepared (resume / retry)
    # clips still to be decoded/prepared: a fresh run = all of them; an older worker.json has no list = none
    pending=list(cfg['pending_clip_ids']) if cfg.get('pending_clip_ids') is not None else ([] if cfg.get('specs') is not None else list(all_ids))
    total_clips=len(all_ids) or len(specs)
    def update(value): atomic_write_text(progress, json.dumps(value, ensure_ascii=False))
    def save_state():
        # worker.json is rewritten as each clip becomes ready, so a stopped run can be resumed from exactly where it was
        if cfg.get('worker_spec'):
            atomic_write_text(Path(cfg['worker_spec']), json.dumps({**cfg,'specs':specs,'skipped':list(skipped),'pending_clip_ids':pending},indent=2,ensure_ascii=False)+'\n')
    def encode_one(spec,position):
        if Path(cfg['cancel']).exists(): raise KeyboardInterrupt('cancel requested')
        spec['resume_requested']=bool(cfg.get('resume',False)); spec['cancel_file']=cfg['cancel']; spec['progress_file']=str(progress); update({'state':'hashing_sources','current':position,'total':total_clips,'clip':spec['clip']['display_name'],'frame':0,'frame_count':1}); job=build_job(spec); job['cancel_file']=cfg['cancel']; job['progress_file']=str(progress)
        dec=bool((spec.get('native') or {}).get('resolve_decode')); n=job['frame_count_expected']; update({'state':'encoding','current':position,'total':total_clips,'clip':spec['clip']['display_name'],'frame_count':n*2 if dec else n,'frame_base':n if dec else 0,'frame':n if dec else 0,'log':str(Path(spec['run_dir'])/(job['clip_id']+'.ffmpeg.log'))})
        result=run_job(job,Path(spec['run_dir']),resume=bool(cfg.get('resume',False))); results.append(result)
        if isinstance(result,dict) and result.get('final_path'): made_paths[spec['native']['clip_id']]=result['final_path']   # for the reel
        _d=(result.get('decode') or {}) if isinstance(result,dict) else {}
        if _d.get('mode'): decode_modes[_d['mode']]=decode_modes.get(_d['mode'],0)+1
        _n=(spec.get('audio_plan') or {}).get('audio_notes')
        if _n: notes_log.append({'clip':spec['clip']['display_name'],'audio_notes':_n})   # e.g. Resolve maps more tracks than the source has: stated in the report
        if result.get('state')=='published' and (spec.get('native') or {}).get('resolve_decode'): resolve_decode.discard_decoded(spec['native']['resolve_decode'].get('path'))
        update({'state':'complete','current':position,'total':total_clips,'clip':spec['clip']['display_name'],'frame_count':job['frame_count_expected'],'frame':job['frame_count_expected'],'output':result['final_path']})
    def stop_after(spec,more):
        if more and finish_file.exists(): raise _FinishStop(spec['clip']['display_name'])
    try:
        for index,spec in enumerate(list(specs)):
            encode_one(spec,index+1); stop_after(spec,index+1<len(specs) or bool(pending))
        if pending and req:
            update({'state':'preflight','current':len(specs)+len(skipped),'total':total_clips,'clip':'Starting read-only source inventory'})
            # One clip at a time: decode (if Resolve must), then encode it right away. The first proxies exist after minutes, and a problem
            # with the output drive or the encode shows up on clip 1, not after every clip has been decoded.
            # Overlap: a producer thread prepares clip N+1 (Resolve renders/decodes it) while this thread encodes clip N. It looks exactly one
            # clip ahead (the semaphore), so decoded pictures never pile up on the disk. The producer has its own cancel file (prod_cancel):
            # this thread writes it to stop the producer (finish-then-stop, cancel, error) and waits for it, so Resolve is always put back.
            prod_cancel=_cp.with_name(_cp.name+'-PRODUCER'); only=set(pending)
            q=queue.Queue(); slot=threading.Semaphore(1); busy=threading.Event()
            def produce():
                try:
                    gen=iter_production_specs(req['snapshot'],req['output_root'],req['run_root'],req['bitrates'],cancel_file=str(prod_cancel),progress_file=str(progress),scale_divisor=int(req.get('scale_divisor',4)),burnin_filename=bool(req.get('burnin_filename',True)),burnin_timecode=bool(req.get('burnin_timecode',True)),verify_full_hash=bool(req.get('verify_full_hash',False)),fmt=req.get('format','h264_allI'),lut=req.get('lut'),replicate_levels=int(req.get('replicate_levels',0)),skipped=skipped,only_clip_ids=only,burnin_enabled=bool(req.get('burnin_enabled',True)),burnin_style=req.get('burnin_style','classic'),burnin_layout=req.get('burnin_layout'),decode_method=req.get('decode_method','frames'),progress_gate=lambda: not busy.is_set(),prores_encoder=prores_encoder,burnin_frame=bool(req.get('burnin_frame',True)),burnin_rate=bool(req.get('burnin_rate',True)),burnin_res=bool(req.get('burnin_res',False)),burnin_custom=str(req.get('burnin_custom','')),resume=bool(cfg.get('resume',False)))
                    while True:
                        slot.acquire()
                        if prod_cancel.exists(): break
                        try: spec=next(gen)
                        except StopIteration: break
                        q.put(('spec',spec))
                    q.put(('done',None))
                except BaseException as exc: q.put(('error',exc))
            producer=threading.Thread(target=produce,name='proxy-producer',daemon=True); producer.start()
            try:
                while True:
                    try: kind,val=q.get(timeout=0.5)
                    except queue.Empty:
                        if Path(cfg['cancel']).exists(): raise KeyboardInterrupt('cancel requested')
                        continue
                    if kind=='done': break
                    if kind=='error': raise val
                    spec=val; slot.release()   # the producer may now start the next clip while this one is encoded
                    specs.append(spec)
                    done={s['native']['clip_id'] for s in specs}|{s['clip_id'] for s in list(skipped) if s.get('clip_id')}
                    pending=[i for i in pending if i not in done]
                    p=Path(spec['run_dir']); p.mkdir(parents=True,exist_ok=True)
                    if not (p/'spec.json').exists(): (p/'spec.json').open('x', encoding='utf-8').write(json.dumps(spec,indent=2,ensure_ascii=False))
                    save_state()
                    busy.set()
                    try: encode_one(spec,len(specs)+len(skipped))
                    finally: busy.clear()
                    stop_after(spec,bool(pending))
            finally:
                try: prod_cancel.write_text('stop\n',encoding='utf-8')
                except OSError: pass
                slot.release(); producer.join(timeout=90)
                try: prod_cancel.unlink()
                except OSError: pass
            pending=[]; save_state()
        ran_to_end=True
        payload={'status':'PASS' if not skipped else 'FAIL','error':'' if not skipped else f"{len(skipped)} of {len(skipped)+len(specs or [])} clips were not made: "+'; '.join(s['reason'] for s in skipped[:5])+(f' (and {len(skipped)-5} more)' if len(skipped)>5 else ''),'skipped':list(skipped),'jobs':results,'runtime_gate':'PENDING: Resolve native audio playback gate not passed','linking_enabled':False}
    except _FinishStop as exc:
        save_state(); left=max(0,total_clips-len(results)-len(skipped))
        payload={'status':'CANCELLED','error':f"Stopped on request after finishing {exc}; {left} clip{'s' if left!=1 else ''} not started.",'skipped':list(skipped),'jobs':results,'runtime_gate':'PENDING: Resolve native audio playback gate not passed','linking_enabled':False}
    except BaseException as exc:
        payload={'status':'CANCELLED' if isinstance(exc,KeyboardInterrupt) or Path(cfg['cancel']).exists() else 'FAIL','error':str(exc),'skipped':list(skipped),'jobs':results,'runtime_gate':'PENDING: Resolve native audio playback gate not passed','linking_enabled':False}
    report.parent.mkdir(parents=True,exist_ok=True)
    if notes_log: payload['audio_notes']=notes_log
    burnin_notes=[{'clip':Path(str(r.get('final_path') or r.get('clip_id') or '')).name,'note':r['burn_in_note']} for r in results if isinstance(r,dict) and r.get('burn_in_note')]
    if burnin_notes: payload['burn_in_notes']=burnin_notes
    rc_cfg=req.get('reel')
    if rc_cfg and ran_to_end and not Path(cfg['cancel']).exists():
        _make_reel(rc_cfg,made_paths,payload,update,total_clips,cfg['cancel'])
    if decode_modes: payload['decode_modes']=decode_modes
    encoders={}
    for r in results:   # which encoder made each proxy is in jobs[].encoder (and the manifest); this is the count
        if isinstance(r,dict) and r.get('encoder'): encoders[r['encoder']]=encoders.get(r['encoder'],0)+1
    if encoders: payload['encoders']=encoders
    if is_prores(validate_format(req.get('format','h264_allI'))):
        payload['prores_encoder']={'requested':req.get('prores_encoder','ffmpeg'),'used':prores_encoder,'note':encoder_note}
        if encoder_note: payload['encoder_note']=encoder_note
    staged=report.with_name(report.name+'.'+uuid.uuid4().hex+'.next')
    with staged.open('x',encoding='utf-8') as stream:
        stream.write(json.dumps(payload,indent=2,sort_keys=True,ensure_ascii=False)+'\n'); stream.flush(); os.fsync(stream.fileno())
    osdeps.publish_exclusive(staged,report)  # Exclusive atomic publication; retain staged evidence (a create-only copy on a drive without hard links).
    update({'state':payload['status'].lower(),'current':len(results),'total':total_clips,'report':str(report),'error':payload.get('error','')})
    if _voice_wanted(cfg):
        try:
            from . import voice
            made=sum(1 for r in results if isinstance(r,dict) and str(r.get('status','PASS')).upper()=='PASS') or len(results)
            voice.speak(voice.pick(voice.load(cfg.get('voice_pref') or ''),payload['status'],made))
        except Exception: pass
    return 0 if payload['status']=='PASS' else 2
if __name__=='__main__': raise SystemExit(main())
