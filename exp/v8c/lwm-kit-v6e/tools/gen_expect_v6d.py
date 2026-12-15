"""Write project/input/expect.json for one clip: object categories plus the exact containers named.

v6c only listed categories, so an agent could satisfy "glassware" with any shape. The audit showed
58% of losses were exactly that — a test tube built as a funnel or a beaker. v6d also lists the
matching kit builders, and precheck requires every one of them.
"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from glassware_match import match_component, extract_size_hint


def build(shot_path, clip):
    shot = json.load(open(shot_path))
    ents = shot.get("entities") or []
    cats = sorted({(e.get("category") or "other") for e in ents})
    comps, hints = [], {}
    for e in ents:
        if (e.get("category") or "") != "glassware":
            continue
        nm = e.get("name") or ""
        c = match_component(nm)
        if c and c not in comps:
            comps.append(c)
        h = extract_size_hint(nm)
        if c and h:
            # one component can legitimately appear at both sizes (a small and a large beaker in the
            # same shot). A component-level hint cannot express that, so mark it ambiguous and drop it.
            hints[c] = "ambiguous" if hints.get(c, h) != h else h
    exp = {"clip": clip, "categories": cats}
    if comps:
        exp["glassware_components"] = sorted(comps)
    decided = {c: h for c, h in hints.items() if h != "ambiguous"}
    if decided:
        exp["size_hints"] = decided
    return exp


if __name__ == "__main__":
    shot_path, clip, out = sys.argv[1], sys.argv[2], sys.argv[3]
    exp = build(shot_path, clip)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump(exp, open(out, "w"), indent=2, ensure_ascii=False)
    print(json.dumps(exp, ensure_ascii=False))
