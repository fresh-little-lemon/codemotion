from pathlib import Path
import tarfile,json,os,shutil
from concurrent.futures import ThreadPoolExecutor,as_completed
b=Path('/data/data1/lwm_workspace/public/dataset/lwm-video-curated-20261215T180552+0800')
m=json.load(open(b/'manifest.json'))
def extract(x):
 p=b/x['path'];out=p.with_suffix('')
 if not p.exists():
  if out.is_dir():return {'shard':x['path'],'already_extracted':True}
  raise FileNotFoundError(str(p))
 out.mkdir(exist_ok=True)
 rows=[]
 with tarfile.open(p,'r:') as t:
  for member in t:
   dest=out/member.name
   if not dest.resolve().is_relative_to(out.resolve()) or not (member.isfile() or member.isdir()):raise ValueError('Invalid member '+member.name)
   if member.isdir():dest.mkdir(parents=True,exist_ok=True);continue
   dest.parent.mkdir(parents=True,exist_ok=True)
   tmp=dest.with_name(dest.name+'.extracting')
   with t.extractfile(member) as src,tmp.open('wb') as dst:shutil.copyfileobj(src,dst,1024*1024)
   if tmp.stat().st_size!=member.size:raise ValueError('size mismatch')
   tmp.replace(dest)
   rows.append({'path':str(dest.relative_to(b)),'bytes':member.size})
 for row in rows:
  if (b/row['path']).stat().st_size!=row['bytes']:raise ValueError('verification failed')
 (out/'members.json').write_text(json.dumps(rows))
 p.unlink()
 return {'shard':x['path'],'files':len(rows),'bytes':sum(r['bytes'] for r in rows),'archive_deleted':True}
with ThreadPoolExecutor(max_workers=4) as pool:
 for i,f in enumerate(as_completed([pool.submit(extract,x) for x in m]),1):
  result=f.result()
  with (b/'extracted.jsonl').open('a') as out:out.write(json.dumps(result)+'\n')
  if i%50==0:print('EXTRACTED',i,'/',len(m),flush=True)
print('EXTRACTION_COMPLETE',flush=True)
