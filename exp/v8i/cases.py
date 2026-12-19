"""Paired clips. Never mix evaluation data into a generation/training manifest."""
from pathlib import Path
import json

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DATA = ROOT / "data/deepseek-v41-flash-1214"
OUT = DATA / "v8i/h4"
LEGACY = Path("claude_code/deepseek-v4.1-flash")
CASES = {
    'tubes': 'v8h_dc7cc224c054b443c6e0',
    'valve': 'v8h_54897a79104a3890db91',
    'filter': 'v8h_e31ea2d6fb7cf83ccdd5',
    'demo': 'v8h_285e26574fa101aad173',
    'rack': 'v8h_30212539730348ca523d',
    'bench': 'v8h_17600ee1d527033c09f6',
    'beaker': 'v8h_9932d83259603b69ee09',
    'separate': 'v8h_1e47dbfb826413af0eaf',
    'lever': 'physics-fixed-11-lever-and-hanging-weight',
    'cart': 'physics-fixed-02-track-cart',
    'drop': 'chem-fixed-03-drop-and-stir',
    'ego': 'ego-01-flask-clamp-and-transfer',
    'cradle': 'physics-fixed-03-newtons-cradle',
    'wheel':'full_4552eebf31a37c711f5e',
    'lecture':'full_3691fa4a159c4a22ee74',
    'meter':'v8h_1e53679ddc82d236f4e5',
    'boil':'v8h_3d95de8e0a98c581d9fd',
    'decant':'v8h_746f9fee6c2d99c9565b',
    'clamp':'v8h_a6a20c4f74c27f956490',
    'bath':'v8h_eacb782644d08c69a707',
    'gloves':'v8h_cb80de6f4f1b6a7fa968',
}
DEV = ('tubes','valve','filter')
HOLDOUT = ('demo','rack','bench','beaker','separate','lever','cart','drop','ego','cradle','wheel','lecture')
BLIND = ('meter','boil','decant','clamp','bath','gloves')


def inputs():
    found={}
    for path in (DATA/'v8h/h4/items.jsonl',ROOT/'exp/eval/_control/items.jsonl'):
        for row in map(json.loads,path.open()):
            if row['id'] in CASES.values():
                found[row['id']] = row
    for row in extra_references():
        found[row['id']]=row
    if set(found)!=set(CASES.values()):
        raise ValueError('Missing original references')
    groups=set()
    for label,key in CASES.items():
        row=found[key]
        group=row.get('source_group',key)
        if group in groups:
            raise ValueError(f'overlapping source {group}')
        groups.add(group)
        if Path(row['video']).stat().st_size!=row['bytes']:
            raise ValueError(f'input changed: {label}')
    return {label:found[key] for label,key in CASES.items()}


def extra_references():
    """Full-body sources, outside both the generation run and fixed evaluation groups."""
    import sqlite3
    snap=ROOT.parents[1]/'public/dataset/lwm-video-curated-20261219T134546+0800'
    conn=sqlite3.connect((snap/'catalog.sqlite').as_uri()+'?immutable=1',uri=True)
    conn.row_factory=sqlite3.Row
    try:
        for k in ('wheel','lecture'):
            identifier=CASES[k]
            rows=conn.execute("select * from videos where variant='selected' and clip_id like ?",
                              (identifier.removeprefix('full_')+'%',)).fetchall()
            if len(rows)!=1:raise ValueError(identifier)
            r=rows[0]
            video=OUT/'fullbody'/(identifier+'.mp4')
            if not video.exists():
                video.parent.mkdir(parents=True,exist_ok=True)
                with (snap/r['remote']).open('rb')as f:
                    f.seek(r['byte_offset']); buf=f.read(r['bytes'])
                if len(buf)!=r['bytes'] or buf[4:8]!=b'ftyp':raise RuntimeError('Unexpected MP4')
                with video.open('xb')as f:f.write(buf)
            yield dict(id=identifier,video=str(video),duration_s=r['frames']/24,clip_start=0,
                       clip_seconds=r['frames']/24,frames=r['frames'],fps='24/1',width=832,height=480,
                       bytes=r['bytes'],source_group=r['source_group'],lwm_clip_id=r['clip_id'],
                       body_instruction=' Reconstruct all visible people, not just working hands.')
    finally:conn.close()


def fixed_file(path, data):
    if path.exists():
        if path.read_text()!=data:
            raise FileExistsError(f'Pick a fresh run directory for changed inputs: {path}')
    else:
        with path.open("x") as f:
            f.write(data)
