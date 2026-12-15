from modelscope_hub.api import HubApi
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor,as_completed
import json,time,logging
logging.disable(logging.CRITICAL)
base=Path('/data/data1/lwm_workspace/public/dataset/lwm-video-curated-20261215T180552+0800')
api=HubApi();api.login(Path('/data/data1/lwm_workspace/gsy/codemotion/.secrets/modelscope/token').read_text().strip())
files=[f for f in api.list_repo_files('Lab-World-Model/lab-video-curated','dataset',recursive=True) if f.path.startswith('selected/') and f.type not in ('tree','directory')]
(base/'manifest.json').write_text(json.dumps([{'path':f.path,'bytes':f.size} for f in files],indent=2))
print('START',len(files),sum(f.size for f in files),flush=True)
def get(f):
 for attempt in range(5):
  try:
   api.download_file('Lab-World-Model/lab-video-curated','dataset',f.path,local_dir=base,file_size=f.size)
   return f.path
  except Exception:
   if attempt==4:raise
   time.sleep(2**attempt)
with ThreadPoolExecutor(max_workers=8) as pool:
 for i,f in enumerate(as_completed([pool.submit(get,f) for f in files]),1):
  p=f.result()
  with (base/'completed.jsonl').open('a') as out:out.write(json.dumps({'path':p})+'\n')
  if i%10==0:print('PROGRESS',i,'/',len(files),flush=True)
print('DOWNLOAD_COMPLETE',flush=True)
