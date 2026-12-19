"""Separate fresh input, reads, cache writes, output, requests, tools and changes from the Messages wire."""
import argparse
from collections import Counter
from contextlib import closing
import gzip
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from cases import ROOT,DATA,LEGACY,OUT,CASES

sys.path[:0]=[str(ROOT/'exp/v8c'),str(ROOT/'env/v8c/libs')]
import wire


def content(c,td,entry,limit=None):
    name,size,_=entry
    start=max(0,size-limit)if limit else 0
    try:
        with (td/name).open('rb')as f:
            f.seek(start)
            return f.read()
    except FileNotFoundError:
        if c is None:raise
        return wire.read(c,name,start)


def meter(root, name):
    d=root/'trace'/name
    file=d/(name+'.jsonl')
    if not file.is_file():
        return {'requests':0,'missing':1}
    db=root/'wire-store'/(name+'.sqlite')
    c=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=5)if db.exists()else None
    counts=Counter()
    tools=Counter()
    efforts=Counter()
    errors=[]
    seen=set()
    def command(tool,args):
        tools[tool]+=1
        op=str(args.get('command',''))
        path=str(args.get('file_path',''))
        if tool in ('Edit','MultiEdit','Write','NotebookEdit') or (tool=='Bash' and
                re.search(r'(?i)write_text\(|open\([^)]*,\s*["\x27]w|sed -i|cat\s*>{1,2}[^>]|tee\s+.*\.(ts|json)',op)):
            counts['writes']+=1
        if tool=='Bash' and re.search(r'whitebox-render(?!\s+--(?:wait|status))|shot\.py\s+finish',op):
            counts['renders']+=1
        if tool=='Bash' and re.search(r'precheck\.py|shot\.py\s+check',op):
            counts['checks']+=1
        if tool=='Read' and path.endswith(('.png','.jpg','.webp','.jpeg')):
            counts['images_read']+=1
        action=(tool,op,path)
        if (op or path) and action in seen:counts['repeat_command_or_path']+=1
        seen.add(action)
    try:
        for line in file.open():
            if not line.endswith('\n'): continue
            row=json.loads(line)
            if row['request_target'].partition('?')[0]!='/v1/messages':continue
            counts['requests']+=1
            if row['response_status']!=200:
                counts['http_failed']+=1;continue
            try:
                q,r=wire.names(name,row)[:2]
                tail=content(c,d,q,1400)
                think=re.search(rb'"thinking":\{"type":"([a-z_]+)"',tail)
                level=re.search(rb'"output_config":\{"effort":"([a-z]+)"',tail)
                if think and level: mode,effort=think[1].decode(),level[1].decode()
                else:
                    qj=json.loads(content(c,d,q))
                    mode=(qj.get('thinking')or{}).get('type','absent')
                    effort=(qj.get('output_config')or{}).get('effort','absent')
                efforts[f'{mode}/{effort}']+=1
                b=content(c,d,r)
                if b[:2]==b'\x1f\x8b':b=gzip.decompress(b)
                uses={};u={};summary=False
                if b.lstrip().startswith(b'{'):
                    event=json.loads(b)
                    u=event.get('usage',{})
                    for j,block in enumerate(event.get('content',[])):
                        if block.get('type')=='tool_use':uses[j]=[block.get('name'),json.dumps(block.get('input',{}))]
                        if block.get('type') in ('thinking','redacted_thinking'):summary=True
                else:
                    for l in b.splitlines():
                        if not l.startswith(b'data:')or l[5:].strip()==b'[DONE]':continue
                        if b'"thinking_delta"' in l: summary=True;continue
                        if b'"text_delta"' in l and b'"input_json_delta"' not in l:continue
                        e=json.loads(l[5:])
                        if e.get('type')=='message_start':u.update(e.get('message',{}).get('usage',{}))
                        u.update(e.get('usage')or{})
                        block=e.get('content_block')or{}
                        if block.get('type')=='tool_use':uses[e['index']]=[block['name'],'']
                        if block.get('type') in ('thinking','redacted_thinking'):summary=True
                        if e.get('delta',{}).get('type')=='input_json_delta' and e.get('index') in uses:
                            uses[e['index']][1]+=e['delta']['partial_json']
                for tool,args in uses.values():
                    try:obj=json.loads(args or '{}')
                    except ValueError:obj={};counts['partial_tool']+=1
                    command(tool,obj if isinstance(obj,dict)else{})
                counts['thinking_requests']+=int(summary)
                if not u or 'output_tokens' not in u:counts['no_usage']+=1
                else:
                    counts['measured']+=1
                    for k in ('input_tokens','cache_creation_input_tokens','cache_read_input_tokens','output_tokens'):
                        counts[k]+=int(u.get(k)or 0)
            except (KeyError,OSError,ValueError,sqlite3.Error)as e:
                errors.append([row['n'],type(e).__name__])
    finally:
        if c is not None:c.close()
    counts['new_tokens']=counts['input_tokens']+counts['cache_creation_input_tokens']+counts['output_tokens']
    counts['logical_tokens']=counts['new_tokens']+counts['cache_read_input_tokens']
    counts['tool_calls']=sum(tools.values())
    counts['missing']=len(errors)
    nt={}
    stream=d/'log'/(name+'.claude.stream.jsonl')
    if stream.is_file():
        for l in stream.open():
            if not l.startswith('{')or '"result"' not in l:continue
            try:j=json.loads(l)
            except ValueError:continue
            if j.get('type')!='result':continue
            nt={k:v for k,v in j.get('usage',{}).items()if k.endswith('tokens')and type(v)==int}
    return {**counts,'tools':dict(tools),'wire_modes':dict(efforts),'gaps':errors[:6],'last_native_result':nt}


def run(label,only=()):
    if label in ('v8h','v8h-pre-rsi'):
        root=DATA/label/'h4'/LEGACY
        tasks=[(name,case)for case,name in CASES.items() if (root/'whitebox'/(name+'.mp4')).exists()]
    else:
        root=OUT/label/LEGACY
        tasks=[(r['id'],r['case'])for r in map(json.loads,(OUT/label/'items.jsonl').open())]
    for name,case in tasks:
        if only and name not in only:continue
        done=(root/'whitebox'/(name+'.mp4')).is_file()
        target=OUT/'metrics'/label/name
        target.mkdir(parents=True,exist_ok=True)
        output=target/('cost.json' if done else 'running.json')
        if done and output.exists() and json.loads(output.read_text()).get('missing')==0:continue
        stats=meter(root,name)
        stats.update(stage=label,case=case,id=name,delivered=done)
        temp=output.with_suffix('.tmp')
        temp.write_text(json.dumps(stats,indent=2))
        temp.replace(output)
        print(label,name,done,stats.get('requests'),stats.get('tool_calls'),stats.get('new_tokens'),
              stats.get('output_tokens'),stats.get('missing'),stats.get('wire_modes'),flush=True)


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('runs',nargs='+')
    ap.add_argument('--only',nargs='+')
    a=ap.parse_args()
    for label in a.runs:run(label,a.only)
