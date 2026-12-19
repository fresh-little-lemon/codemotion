"""Publish only the annotated previews and aggregate review data, never raw captures."""
import json
from pathlib import Path
from fractions import Fraction
from concurrent.futures import ThreadPoolExecutor
import html
import argparse
import os
import subprocess as sp
import shutil
import tempfile
import time
import sys
import statistics as st
from collections import Counter
from cases import OUT,DATA,ROOT,LEGACY,inputs,CASES,DEV,BLIND
from screen import read,screen

DIR=OUT/'delivery'
FILES=DIR/'web'
FF='codemotion:v8c-fps'
GROUPS=['v8h','v8h-pre-rsi','studio1','studio2','studio3','studio4','holdout4','blind5','contact5',
        'full-wheel','full-lecture','control','full-control']
# Comparison clips are declared separately from metric cohorts. No case-specific camera or geometry.
EXAMPLES={
    'tubes':('双手对接试管','studio4','low','开口靠近后两管竖起，手和器材一起移动。指节仍偏硬，管口间隙与原片不同。'),
    'valve':('单手转动旋塞','studio4','high','手进入、接触、旋转后退出。蓝色背景、橡胶管和支架已找回，进出画面的时刻和玻璃结构还有偏差。'),
    'filter':('双人过滤实验','studio4','high','能看到两名实验员、口罩、护目镜和手套。锥形瓶造型、手臂交叠和器材接触仍需复核。'),
    'meter':('电极与指针表','blind5','low','指针表、导线与被测物更容易辨认，手和电极的实际接触需检查。'),
    'boil':('烧杯与探头','blind5','low','探头、杯壁和仪表轮廓更接近原片。液面和气泡运动需要复核。'),
    'decant':('分液操作','blind5','low','黑手套、阀门、下方烧杯的布局更清楚。液流的起止仍需检查。'),
    'clamp':('冷凝管与夹具','blind5','low','长轴方向有所改善，手与夹具存在错位，列为需返工样本。'),
    'bath':('加热平台与球形烧瓶','blind5','high','夹具、球形轮廓和内部探头更清楚，夹持和底面支撑需复核。'),
    'gloves':('瓶组与双手操作','blind5','high','器材数量和布局改善，局部遮挡和移液动作仍有偏差。'),
    'demo':('试管架与操作员','holdout4','low','肩膀、手臂和试管架由同一场景驱动。手在脸前的遮挡仍需核查。'),
    'lever':('杠杆与砝码','holdout4','high','身体和前臂连接明显改善。原片平均帧率为非常规分数，渲染后元数据有微差。'),
    'cart':('气垫导轨与滑块','holdout4','low','滑块移动与导轨方向可辨认。站姿与手的接触不够准确。'),
    'rack':('俯视移液','holdout4','low','旧版尺寸不符。新版有手臂断开和视角偏差，作为失败样例展示。'),
    'bench':('斜视实验台','holdout4','high','斜向台面和器材能够辨认，但身体位置与手臂动作不稳定。'),
    'beaker':('倾倒液体','holdout4','high','烧杯和液位可辨认，连贯液流和容器角度仍未复现。'),
    'separate':('漏斗过滤','holdout4','high','夹持支架和漏斗更清楚，玻璃杯的可见度、握持与倾角有误。'),
    'drop':('杯中搅拌','holdout4','high','勺棒与烧杯可辨认，动作幅度不足。'),
    'ego':('第一视角移液','holdout4','high','运动相机和遮挡仍是明显弱项。用这条检查失败筛选。'),
    'cradle':('牛顿摆','holdout4','high','球与摆线可辨认，但碰撞时序、手和球的接触仍需复核。'),
    'wheel':('全身转动演示','contact5','high','脚底有支撑，转身和车轮运动可见。黑色衣物遮挡、手轮接触和站姿还不自然。'),
    'lecture':('多人讲台演示','contact5','high','能区分台上两名操作员和台下观众。身体朝向和道具交互仍有误。'),
}
BASE={'tubes':('v8h',CASES['tubes']),'valve':('v8h',CASES['valve']),'filter':('v8h-pre-rsi',CASES['filter'])}


def get_video(label,name):
    root=DATA/label/'h4'if label in ('v8h','v8h-pre-rsi') else OUT/label
    return root/LEGACY/'whitebox'/(name+'.mp4')


def resolve(case):
    if case in BASE:return BASE[case]
    if CASES[case].startswith('v8h_'):
        for batch in ['v8h-pre-rsi','v8h']:
            if get_video(batch,CASES[case]).is_file():return (batch,CASES[case])
    group='full-control' if case in ['wheel','lecture']else 'control'
    return (group,'i_'+case+'_off')


def record(stage,name):
    path=OUT/'metrics'/stage/name/'screen.json'
    if not path.is_file():return None
    return read(path)


def material(case):
    title,label,mode,note=EXAMPLES[case]
    ref=inputs()[case]
    old,prior=resolve(case)
    before=get_video(old,prior)
    state='旧版'
    if not before.is_file():
        before=OUT/'interim'/old/prior/'result/whitebox.mp4'
        state='旧版中间场景' if before.is_file() else '旧版未交付'
    name=f'i_{case}_{mode}'
    after=get_video(label,name)
    if not after.exists():return None
    return dict(case=case,title=title,label=label,mode=mode,note=note,ref=ref,
                source=Path(ref['video']),before=before,after=after,old=old,prior=prior,
                name=name,old_state=state,first=record(old,prior),last=record(label,name))


def join(case):
    x=material(case)
    if not x:return
    w,h=x['ref']['width'],x['ref']['height']
    fps=x['ref']['fps']
    width=644 if w>=h else 388
    height=round(width*h/w/2)*2
    clips=[x['source'],x['before'],x['after']]
    display=[(0,'原片'),(1,x['old_state']),(2,'新版  ·  '+x['mode'])]
    if not clips[1].is_file():display.pop(1)
    base=FILES/'comparisons'
    dst=base/(case+'.mp4')
    if dst.exists() and dst.stat().st_mtime>max(clips[i].stat().st_mtime for i,_ in display):
        if read(dst.with_suffix('.json'),{}).get('labels')==[s for i,s in display]:return
    mount=['docker','run','--rm','--network=none','--runtime=runc','--pull','never','--cpus','4',
           '--user',f'{os.getuid()}:{os.getgid()}','--memory','6g','--read-only','--tmpfs','/tmp:mode=1777',
           '-v',str(base)+':/out:rw']
    args=['--entrypoint','ffmpeg',FF,'-nostdin','-v','error','-y','-filter_complex_threads','2']
    graph=[]
    for j,(i,s) in enumerate(display):
        mount+=['-v',str(clips[i])+f':/in{j}.mp4:ro']
        args+=['-threads','2','-i',f'/in{j}.mp4']
        graph.append(f"[{j}:v]setpts=PTS-STARTPTS,fps={fps},scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x121920,setsar=1,"
                     f"pad=iw+4:ih+46:2:46:color=0x111820,drawtext=fontfile=/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc:fontsize=23:fontcolor=white:x=16:y=9:text='{s}',"
                     f"tpad=stop_mode=clone:stop=3[v{j}]")
    graph.append(''.join('[v%d]'%j for j in range(len(display)))+f'hstack=inputs={len(display)}:shortest=1[v]')
    tmp=dst.with_suffix('.part.mp4')
    args+=['-filter_complex',';'.join(graph),'-map','[v]','-an','-frames:v',str(x['ref']['frames']),
           '-c:v','libx264','-threads','3','-crf','18','-preset','fast','-pix_fmt','yuv420p','-movflags','+faststart','/out/'+tmp.name]
    r=sp.run(mount+args,capture_output=True,text=True)
    if r.returncode:raise RuntimeError((case,r.stderr[-600:]))
    check=sp.check_output(mount+['--entrypoint','ffprobe',FF,'-v','error','-select_streams','v:0',
            '-count_frames','-show_entries','stream=nb_read_frames','-of','csv=p=0','/out/'+tmp.name],text=True)
    if int(check.strip())!=x['ref']['frames']:raise RuntimeError((case,check))
    tmp.replace(dst)
    dst.with_suffix('.json').write_text(json.dumps({'labels':[a[1]for a in display],'frames':int(check.strip())},ensure_ascii=False))
    print(case, x['old_state'],int(check.strip()),dst.stat().st_size,flush=True)


if __name__=='__main__':
    (FILES/'comparisons').mkdir(exist_ok=True,parents=True)
    with ThreadPoolExecutor(4)as workers:list(workers.map(join,EXAMPLES))
