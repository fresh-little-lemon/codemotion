"""Read per-run outputs into the review index and an anonymous, local-only video gallery."""
import argparse
import json
import math
import os
import shutil
from collections import Counter
import statistics as st
from pathlib import Path
from datetime import datetime,timezone,timedelta
from cases import DEV,BLIND,OUT,LEGACY,CASES,DATA
from gallery import EXAMPLES,FILES,GROUPS,material
from screen import read

FIELDS=['requests','new_tokens','logical_tokens','cache_read_input_tokens','output_tokens','tool_calls','writes','renders','checks','repeat_command_or_path']
CLOCK=timezone(timedelta(hours=8))


def aggregate(rows):
    n=len(rows)
    if not n:return {}
    sums={k:sum(r['cost'][k]for r in rows) for k in FIELDS}
    eligible=sum(r['grade']=='candidate' for r in rows)
    return dict(n=n,candidates=eligible,mean={k:round(v/n,1)for k,v in sums.items()},
                sum=sums,cost_per_candidate=round(sums['new_tokens']/eligible,1) if eligible else None,
                lower_bound=sum(r['cost_status']!='recorded'for r in rows),
                signals={k:round(st.mean(r['signals'][k]for r in rows if k in r['signals']),4)for k in
                         ['dino_global','dino_local','contour','contour_detail','temporal','rank']
                         if any(k in r['signals']for r in rows)})


def save(path,data):
    tmp=path.with_suffix('.partial')
    tmp.write_text(json.dumps(data,indent=2,ensure_ascii=False,allow_nan=False)+'\n')
    tmp.replace(path)


def brief(j):
    if not j:return None
    return dict(stage=j['stage'],id=j['id'],grade=j['grade'],cost=j['cost'],signals=j['signals'],
        cost_status=j['cost_status'],flags=j['format_flags'],evidence=[{
            k:z.get(k)for k in ['reason','frame','seconds','frames','id','detail','value']} for z in j['events'][:6]])


def main():
    gallery=[]
    now=datetime.now(CLOCK).isoformat(timespec='minutes')
    docs=[j for f in sorted((OUT/'metrics').glob('*/*/screen.json')) if (j:=read(f))]
    rows=[]
    for x in docs:
        rows.append(dict(**x,report=str(OUT/'metrics'/x['stage']/x['id']/'screen.json')))
    # Store the complete analysis only on the host. The HTTP gallery has no agent messages or CLI paths.
    root=FILES.parent
    root.mkdir(parents=True,exist_ok=True)
    tmp=root/'all.partial'
    tmp.write_text(''.join(json.dumps(x,ensure_ascii=False,allow_nan=False)+'\n' for x in rows))
    tmp.replace(root/'all.jsonl')
    table={}
    for stage in GROUPS:
        subset=[r for r in docs if r['stage']==stage]
        if stage in ('v8h','v8h-pre-rsi'):
            expected=sum((OUT/'metrics'/stage/r/'screen.json').is_file()for r in CASES.values())
        else:
            items=OUT/stage/'items.jsonl'
            if not items.exists():continue
            expected=len(items.read_text().splitlines())
        table[stage]={'expected':expected,'scored':len(subset),'levels':{}}
        for mode in ['off','low','high','xhigh','max','ultracode']:
            rr=[r for r in subset if r['id'].endswith('_'+mode)]
            if rr:table[stage]['levels'][mode]=aggregate(rr)
    for case in EXAMPLES:
        x=material(case)
        video=FILES/'comparisons'/(case+'.mp4')
        if not x or not video.is_file():continue
        summary=brief(x['last']);original=brief(x['first'])
        source=read(video.with_suffix('.json'))
        view={'case':case,'title':x['title'],'text':x['note'],'mode':x['mode'],'stage':x['label'],
              'old_state':source['labels'][1] if len(source['labels'])==3 else '旧版未交付',
              'href':'comparisons/'+case+'.mp4','frames':source['frames'],'fps':x['ref']['fps'],
              'size':[x['ref']['width'],x['ref']['height']],'before':original,'after':summary,
              'scope':'开发样例'if case in DEV else '追加留出' if case in BLIND else '独立样例'}
        gallery.append(view)
    # These rows were chosen for illustration after review. Never pool their costs as a prospective policy.
    index={'updated':now,'gallery':gallery,'results':table}
    save(root/'summary.json',index)
    save(FILES/'results.json',index)
    shutil.copyfile(Path(__file__).with_name('review.html'),FILES/'index.html')
    print('published',now,len(rows),len(gallery),{k:(v['scored'],v['expected'])for k,v in table.items()})


if __name__=='__main__': main()
