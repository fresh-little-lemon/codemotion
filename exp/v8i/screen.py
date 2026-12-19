"""Join video, motion and cost measurements. No token cost can offset an invalid reconstruction."""
from collections import Counter, defaultdict
import argparse
import json
import math
from pathlib import Path
import statistics
import time
from cases import OUT, DATA, DEV, LEGACY, CASES, inputs, BLIND

SIGNALS={
 'invalid_transform':'非有限变换','empty_scene':'场景没有登记物体','shaft_depth_mm':'手与握柄相交，单位毫米',
 'shaft_angle':'器材轴角度偏离','shaft_span':'器材长度不匹配','wrist_jump':'腕部跳动','contact_shift':'抓握目标漂移',
 'object_jump':'物体位置突变','reach_clipped':'手部目标超出臂展','tip_shift':'器材端点漂移','proxy_overlap':'碰撞体重叠，需看真实几何',
 'leg_reach':'腿长和脚点冲突','foot_clearance':'鞋底离开支撑面','wrist_bend':'手腕过度弯曲',
 'blank_frame':'空白帧','few_contours':'轮廓细节不足','weak_match':'局部特征相似度低','motion_missing':'运动缺失',
 'abrupt_change':'画面突变','motion_mismatch':'运动区域偏离','layout_diff':'画面布局偏离',
 'multiple_limbs':'独立手臂超过可见人体数量','legs_absent':'两脚均可见，场景没有腿部轨迹',
 'flow_missing':'液面改变时未找到可核对的流动或液滴','quality_unobserved':'缺少可核对的最终几何轨迹',
 'detached_wrist':'手掌与腕部断开','pose_gap':'身体或手的轨迹覆盖不足','missing_hand':'可靠手部轨迹没有重建',
 'person_missing':'可靠的身体轨迹没有重建','runtime_invalid':'场景状态异常','extra_actor':'源片只观察到手，渲染却有额外身体',
 'joint_speed':'关节方向突变','static_mismatch':'原片显著运动而复刻基本静止','camera_unverified':'缺少可核对的运镜证据',
 'stale_review':'最后一次几何检查早于最终源码','limb_appears':'肢体在画面中部突然出现或消失',
 'shaft_unbound':'活动器材未按刚性握持登记','contact_unverified':'手部交互需要看视频复核'}
CRITICAL={'empty_scene','invalid_transform','blank_frame','static_mismatch','runtime_invalid'}
MOTION={'contact_shift','leg_reach','foot_clearance','tip_shift','wrist_jump','object_jump','wrist_bend','shaft_angle',
        'shaft_span','shaft_depth_mm','detached_wrist','joint_speed','limb_appears','multiple_limbs','missing_hand','legs_absent'}


def read(p,default=None):
    if not p.is_file() or p.is_symlink() or p.stat().st_size>70<<20:return default
    try:return json.loads(p.read_text())
    except (ValueError,OSError):return default


def clamp(x):
    return min(1,max(0,float(x)))


def angle(v,w):
    norm=math.dist([0]*len(v),v)*math.dist([0]*len(w),w)
    if norm<1e-7:return 0
    return math.degrees(math.acos(min(1,max(-1,sum(i*j for i,j in zip(v,w))/norm))))


def geometry(project,meta,visual):
    summary=read(project/'review/geometry.json')
    pose=read(project/'review/pose.json')
    spec=read(project/'shot.json',{})
    shot=spec.get('objects',[]) if isinstance(spec,dict)else []
    frame_count=meta['frames'];fps=meta['fps'];width=meta['width'];h=meta['height']
    events=[]
    def flag(code,frame=0,value=0,id='',detail='',frames=1):
        events.append(dict(code=code,frame=frame,frames=frames,seconds=round(frame/fps,3),value=value,id=id,detail=detail))
    if not summary or not pose or len(pose)!=frame_count:
        flag('quality_unobserved')
        return events,{}
    events.extend(summary['events'])
    sources=[project/'shot.json'] if (project/'shot.json').is_file()else list((project/'scene/src').glob("*.ts"))
    if any(f.stat().st_mtime>(project/'review/geometry.json').stat().st_mtime+.05 for f in sources):
        flag('stale_review')
    has_humans=[k for k,v in meta['tracks'].items()if k.startswith('p') and v['count']>=.56*frame_count]
    has_hands=[k for k,v in meta['tracks'].items()if k.startswith('h')and v['count']>.65*frame_count and v['size']>width*.024]
    if has_humans and not summary['people']:flag('person_missing',value=len(has_humans))
    if has_hands and not summary['hands']:flag('missing_hand',value=len(has_hands))
    if not has_humans and has_hands and summary['people']:flag('extra_actor',value=summary['people'])
    if summary['people'] and summary['hands']>2*summary['people']:
        flag('multiple_limbs',value=summary['hands']-2*summary['people'])
    for key in has_humans:
        tr=meta['tracks'][key]
        if all(k in tr for k in ('nose','lf','rf','ls','rs')):
            i=len(tr['nose'])//2
            if (.24*h<min(tr['lf'][i][1],tr['rf'][i][1])-tr['nose'][i][1] and
              max(tr['lf'][i][1],tr['rf'][i][1])<h and
              not any('lf' in a for a in pose[frame_count//2]['subjects'].values())):
                flag('legs_absent',frame_count//2,id=key)
    bends=[];scores=defaultdict(list)
    for i,s in enumerate(pose):
        for name,z in s['hands'].items():
            bends.append(z['bend'])
            if not i:continue
            prev=pose[i-1]['hands'].get(name)
            if prev:
                def axis(a):return [p-q for p,q in zip(a['wrist'],a['elbow'])]
                turn=angle(axis(prev),axis(z))
                if turn>55 and all(.04*width<a['palm'][0]<.96*width and .04*h<a['palm'][1]<.96*h for a in (z,prev)):
                    scores[('joint_speed',name)].append((turn,i))
            elif .13*width<z['palm'][0]<.87*width and .13*h<z['palm'][1]<.87*h:
                scores[('limb_appears',name)].append((1,i))
    for (code,k),v in scores.items():
        value,index=max(v);flag(code,index,round(value,2),k,frames=len(v))
    if shot:
        kinds=Counter(a.get('kind')for a in shot if isinstance(a,dict))
        levels=any(isinstance(a.get('level'),list)for a in shot if isinstance(a,dict))
        if levels and not any(kinds[k]for k in ('line','stream','drop','ball','rod','held','pipette')):
            flag('flow_missing')
        if kinds['held'] and not any(z.get('held') for a in pose for z in a['hands'].values()): flag('shaft_unbound')
    else:kinds=Counter()
    if summary['hands'] and not any(x.get('held')for a in pose for x in a['hands'].values()):
        flag('contact_unverified')
    return events,dict(hands=summary['hands'],people=summary['people'],observed_hand_tracks=has_hands,
                      observed_body_tracks=has_humans,peak_wrist_degrees=max(bends,default=None),
                      frames_with_hands=sum(bool(x['hands'])for x in pose),
                      with_grip=sum(any(h.get('held')for h in x['hands'].values())for x in pose),
                      geometry_kinds=dict(kinds),checked_frames=len(pose))


def screen(folder):
    v=read(folder/'visual.json');c=read(folder/'cost.json')
    if not v or not c:return
    label,case,name=v['stage'],v['case'],v['id']
    base=(DATA/label/'h4' if label in ('v8h','v8h-pre-rsi') else OUT/label)
    project=base/LEGACY/'workspace'/name/'project'
    media=base/LEGACY/'whitebox'/(name+'.mp4')
    ref=read(OUT/'prepared'/case/'data.json')
    if not ref:return
    events=list(v.get('flags',[]))
    try:
        g,details=geometry(project,ref,v)
        events+=g
    except (KeyError,TypeError,IndexError,ValueError,AttributeError,OverflowError)as e:
        details={};events.append(dict(code='runtime_invalid',detail=type(e).__name__,frame=0))
    for e in events:
        e['reason']=SIGNALS.get(e['code'],e['code'])
    flags=v['format_flags']
    hard=any(k in flags for k in ('frames','size','duration','pts','monotonic'))or any(e['code']in CRITICAL for e in events)
    concern=any(e['code'] in MOTION and (e.get('frames',1)>.10*ref['frames'] or e['code']in
                   ('wrist_bend','missing_hand','multiple_limbs','joint_speed','legs_absent')) for e in events)
    scores={}
    if 'semantic'in v:
        motion=v['motion'] if v['motion']is not None else 0
        timing=v['timing'] if v['timing']is not None else 0
        semantic=.6*v['semantic']+.4*v['spatial']
        # Closeness of contour count in both directions. More edges alone cannot win.
        shape=min(v['contour_ratio'],1/max(.0001,v['contour_ratio']))
        contour=.64*v['contour_f1']+.36*shape
        temporal=.65*motion+.35*timing
        combined=(.60*semantic+.40*contour if v['source_motion']<.08 else
                  .45*semantic+.30*contour+.25*temporal)
        scores={k:round(x,5)for k,x in dict(dino_global=v['semantic'],dino_local=v['spatial'],contour=v['contour_f1'],
                 contour_detail=shape,consistency=semantic,temporal=temporal,rank=combined).items()}
    if flags or concern or not details or any(e['code'] in ('motion_missing','extra_actor','stale_review','person_missing','shaft_unbound')for e in events):grade='review'
    elif scores.get('rank',0)>=.44 and scores.get('contour',0)>=.48 and not any(e['code']=='proxy_overlap'and e.get('frames',1)>.4*ref['frames'] for e in events):grade='candidate'
    else:grade='review'
    if hard:grade='reject'
    if c.get('missing',0) or c.get('no_usage',0): cost_status='lower_bound'
    else:cost_status='recorded'
    out=dict(case=case,id=name,stage=label,video=str(media),grade=grade,signals=scores,format_flags=flags,
         pose=details,events=events,cost_status=cost_status,
         cost={k:c.get(k,0)for k in ('requests','new_tokens','output_tokens','cache_read_input_tokens','logical_tokens','tool_calls','writes','renders','checks','repeat_command_or_path')},
         scope='dev' if case in DEV else 'blind' if case in BLIND else 'holdout',
         human_review_required=True)
    f=folder/'screen.json'
    t=f.with_suffix('.tmp')
    t.write_text(json.dumps(out,ensure_ascii=False,allow_nan=False,indent=2));t.replace(f)
    return out


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('groups',nargs='*')
    args=ap.parse_args()
    for root in sorted((OUT/'metrics').iterdir()):
        if args.groups and root.name not in args.groups:continue
        rows=[screen(f)for f in sorted(root.iterdir()) if f.is_dir()]
        print(root.name,dict(Counter(r['grade']for r in rows if r)),flush=True)
