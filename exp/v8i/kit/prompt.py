"""Send one first-class multimodal Claude Code message rather than tool discovery turns."""
from pathlib import Path
import json
import base64
import sys

s=Path('/opt/shot')
skill=Path('/opt/skills/media2threejs/SKILL.md').read_text().split('---',2)[-1]
text=Path('/goal.txt').read_text()+'\n'+skill
data=json.loads((s/'data.json').read_text())
text+=f"\nNative {data['width']} x {data['height']} pixels. Ends {data['duration']:.4f}s."
text+=' Use the coordinates of one full frame. Read the nine frames left-to-right, then down. Match the contact sheet, not example numbers.'
people=sum(v['count']>=data['frames']*.5 for k,v in data['tracks'].items() if k.startswith('p'))
if not people:text+=' No reliable body detection. If only cropped hands appear, use hand, held or contact. Never add a person that was not there.'
else:text+=' Track the operator first. A held object belongs to an existing arm via left/right.tool. Do not attach a third arm. Use the shoulder tracks when they fit.'
for key,val in data['tracks'].items():
    if val['count']<data['frames']*.50:continue
    if key.startswith('h'):
        arr=val['palm']
        observed=[list(map(round,arr[int(a*(len(arr)-1))])) for a in (.05,.5,.95)]
        text+=f" Possible {key} (not an extra person): hand centroid {observed} over {val['begin']/data['fps']:.1f}..{val['end']/data['fps']:.1f}s, palm~{round(val['size'])}px."
        continue
    pos=val.get('nose',val['ls'] if 'ls' in val else [None])
    both_feet=all(k in val for k in ('lf','rf'))
    if both_feet:
        feet=[val[k][len(val[k])//2] for k in ('lf','rf')]
        if all(.35*data['height']<f[1]<data['height'] for f in feet):
            text+=f" Check if feet are visible for {key}. For a full actor enable legs:true, set floor: y-coordinate of foot support (use horizon only for distant subjects), keep shoulder/foot tracks automatic, use pants and sleeveColor hex, yaw track in radians. A spoked wheel is kind wheel, at, r, t (rim thickness), rot:[x,y,z] or track, starting in horizontal plane."
    text+=f" Body hint {key}, nose near {pos[len(pos)//2]}, shoulder width {val['size']}. If real, use operator with track {key} and omit center to follow shoulders."
text+=' Keep each held prop tied to exactly one hand. An operator owns both hands: assign its left/right tool by ID, never add a separate free sleeve. Fixed apparatus only rotates at its joint. Put the background BEHIND the people. Keep supports joined and timing correct. If a close-up hides the shoulder, put the entry clearly beyond the nearest correct frame edge. Track ids are hints: do not confuse spectators with operators. Preserve any change of state even if the camera is static. Do not add parts unrelated to the action.'
text+=' Every time-varying 3D point uses [[seconds,x,y,z],...] and all z values follow scale. A track of [x,y,z] alone is invalid. Annotate only relevant motion extrema.'
print(json.dumps(dict(type='user',session_id='',parent_tool_use_id=None,message=dict(role='user',content=[
    dict(type='text',text=text),
    dict(type='image',source=dict(type='base64',media_type='image/jpeg',data=base64.b64encode((s/'ref.jpg').read_bytes()).decode()))
]))))
