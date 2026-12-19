"""Self-contained review page for an offline transfer. Only created in H4's delivery folder."""
import base64
import json
from pathlib import Path
from cases import OUT

dest=OUT/'delivery'
web=dest/'web'
summary=json.loads((web/'results.json').read_text())
index=(web/'index.html').read_text()
assets={}
for item in summary['gallery']:
    key=item['case']
    assets[key]=base64.b64encode((web/item['href']).read_bytes()).decode()
    item['href']=key
payload=json.dumps(summary,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')
inject="""const clipSources=%s
const manifest=%s
const clips={}
for(const item of manifest.gallery){
 let b=atob(clipSources[item.case]),buf=new Uint8Array(b.length)
 for(let i=0;i<b.length;i++)buf[i]=b.charCodeAt(i)
 item.href=URL.createObjectURL(new Blob([buf],{type:'video/mp4'}))
}
Promise.resolve(manifest).then(j=>{"""%(json.dumps(assets,separators=(',',':')),payload)
key="fetch('results.json').then(r=>r.json()).then(j=>{"
if index.count(key)!=1:raise ValueError('Review template changed')
page=index.replace(key,inject)
temp=dest/'review.partial'
temp.write_text(page)
temp.replace(dest/'review.html')
print(len(summary['gallery']),len(page))
