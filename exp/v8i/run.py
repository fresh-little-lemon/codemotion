"""Small controlled comparisons using the same H4 service, native Claude and capture sidecar."""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess as sp
import sys
from cases import HERE, ROOT, OUT, LEGACY, CASES, DEV, inputs, fixed_file

ENGINE = ROOT/'exp/v8c'
sys.path.insert(0,str(ROOT/'exp/v8g'))
from start import PORTS, gateway_map, limits, route_captures, wire_watch
from whitebox_orchestrator import cli
from whitebox_orchestrator.goal import render_goal
from whitebox_orchestrator.layout import OutputLayout
from whitebox_orchestrator.settings import RunSettings

DISABLE={"MAX_THINKING_TOKENS":"0","CLAUDE_CODE_EXTRA_BODY":'{"thinking":{"type":"disabled"}}'}
MODES=('off','low','high','xhigh','max','ultracode')


def instrument(ports,files,revision):
    route_captures(ports)
    class Studio(cli.BatchContainers):
        @staticmethod
        def entry_script(settings,model,layout,item,continue_session,**kw):
            effort=item['effort'] if item['effort']!='off' else 'ultracode'
            cmd=super(Studio,Studio).entry_script(replace(settings,effort=effort),model,layout,item,continue_session,**kw)
            if revision!='legacy':
                inject = 'claude --append-system-prompt-file /opt/motion/director.md '
                cmd=cmd.replace("claude --dangerously-skip-permissions",inject+"--dangerously-skip-permissions")
                if not continue_session:
                    cmd=cmd.replace('cd /home/node/project && ','cd /home/node/project && python3 /opt/motion/shot.py init && ')
                    marker='-p "/goal $(cat /goal.txt)"'
                    if marker not in cmd:
                        raise ValueError("Claude invocation changed")
                    cmd=cmd.replace(marker,'-p --input-format stream-json < <(python3 /opt/motion/prompt.py)',1)
            return cmd

        def run_command(self,settings,model,layout,item,continue_session,**kw):
            cmd=super().run_command(settings,model,layout,item,continue_session,**kw)
            if revision!='legacy':
                name=item['case']
                mount=['--memory','24g','--memory-swap','24g',
                       '-v',f'{files}/kit:/opt/motion:ro','-v',f'{files}/SKILL.md:/opt/skills/media2threejs/SKILL.md:ro',
                       '-v',f'{files}/inputs/{name}:/opt/shot:ro']
                at=cmd.index(settings.image)
                cmd[at:at]=mount
            return cmd
    cli.BatchContainers=Studio


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('name')
    ap.add_argument('--legacy',action='store_true')
    ap.add_argument('--cases',nargs='+',choices=list(CASES),default=list(DEV))
    ap.add_argument('--modes',nargs='+',choices=MODES,default=None)
    ap.add_argument('--evaluate-externally',action='store_true',help='An existing evaluator follows this group')
    ap.add_argument('--check',action='store_true')
    a=ap.parse_args()
    if not a.modes:a.modes=['off' if a.legacy else 'low']
    if socket.gethostname().lower()!='gpu05-h05-3u-1a' or not re.fullmatch('[a-z0-9_-]{1,24}',a.name):
        raise ValueError('Need H4 and a short run name')
    os.umask(0o077)
    os.environ['PYTHONPATH']=str(ROOT/'env/v8c/libs')
    os.environ.pop('CODEMOTION_STATE_DIR',None)
    data=inputs()
    folder=OUT/a.name
    folder.mkdir(parents=True,exist_ok=True)
    files=folder/'bundle'
    if not files.exists():
        files.mkdir()
        shutil.copyfile((ENGINE if a.legacy else HERE)/'goal.txt',files/'goal.txt')
        if not a.legacy:
            shutil.copyfile(HERE/'SKILL.md',files/'SKILL.md')
            shutil.copytree(HERE/'kit',files/'kit',ignore=shutil.ignore_patterns('__pycache__','demo.ts','close.ts','pair.ts'))
            shutil.copyfile(OUT/'assets/head.json',files/'kit/head.json')
            for name in a.cases:
                shutil.copytree(OUT/'prepared'/name,files/'inputs'/name)
    cfg=json.loads((ENGINE/'h4.json').read_text())
    model=json.loads((ENGINE/'model.json').read_text())
    limits(262144,32000).apply(model,cfg)
    model['anthropic_base_url']=f'http://172.17.0.1:{PORTS[0]}'
    rows=[]
    env={}
    for j,case in enumerate(a.cases):
        for i in range(len(a.modes)):
            mode=a.modes[(i+j)%len(a.modes)]
            k=f'i_{case}_{mode}'
            rows.append(dict(data[case],id=k,case=case,source_id=data[case]['id'],effort=mode,
                             scope='dev' if case in DEV else 'holdout',evaluation_only=True))
            env[k]=DISABLE if mode=='off' else {}
    if len(env)!=len(rows):raise ValueError('Duplicate trials')
    cfg.update(items_file=str(folder/'items.jsonl'),goal_file=str(files/'goal.txt'),
               output_dir=str(folder),model_file=str(folder/'model.json'),completed_artifacts='keep',
               concurrency=len(rows),max_concurrency=256,claude_env_by_item=env)
    layout=OutputLayout(folder,model['model_name'])
    for row in rows:
        render_goal((files/'goal.txt').read_text(),row,layout)
    ports=gateway_map(rows)
    fixed_file(folder/'items.jsonl',''.join(json.dumps(r)+'\n' for r in rows))
    revision='legacy' if a.legacy else 'studio5'
    for key,doc in [('config',cfg),('model',model),('routes',ports),('trial',dict(revision=revision,cases=a.cases,modes=a.modes))]:
        fixed_file(folder/(key+'.json'),json.dumps(doc,indent=2)+'\n')
    RunSettings.from_file(folder/'config.json')
    img=sp.check_output(['docker','image','inspect','--format','{{.Id}}',cfg['image']],text=True).strip()
    if not img.startswith('sha256:b21319a21a9b'):
        raise RuntimeError('Unexpected renderer')
    engine=sp.check_output(['docker','inspect','--format','{{.Image}}','deepinfer-1214-client'],text=True).strip()
    fixed_file(folder/'images.json',json.dumps(dict(engine=engine,renderer=img))+'\n')
    print(folder, len(rows), cfg['image'],engine,flush=True)
    if not a.check:
        layout.root.mkdir(exist_ok=True,parents=True)
        instrument(ports,files,revision)
        (folder/'manager.pid').write_text(str(os.getpid()))
        if not a.evaluate_externally:
            with (folder/'evaluate.log').open('a') as stream:
                sub=sp.Popen(['/usr/bin/python3','-Bu',str(HERE/'evaluate.py'),a.name,'--until-closed'],
                             stdout=stream,stderr=sp.STDOUT,stdin=sp.DEVNULL,start_new_session=True)
                (folder/'evaluate.pid').write_text(str(sub.pid))
        with wire_watch(layout.root,list(env)):
            return cli.main(['--config',str(folder/'config.json')])


if __name__=='__main__':
    raise SystemExit(main())
