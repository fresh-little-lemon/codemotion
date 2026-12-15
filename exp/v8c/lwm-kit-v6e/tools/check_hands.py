#!/usr/bin/env python3
"""Pre-delivery hand check for LWM whiteboxes.

Usage: python3 check_hands.py <scene/src> [--hands-expected]
Fails (exit 1) when
  - the scene builds a robot / claw / gripper / torso (identifiers, comments or strings),
  - hand-like geometry is built by hand (identifiers such as finger, palm, thumb, knuckle) outside labHand.ts,
  - labHand.ts / handData.ts are modified copies of /opt/lab-hand,
  - --hands-expected is given and createLabHand is never called.
Prints one JSON line with the findings.
"""
import hashlib
import json
import re
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parent.parent / "src"
ROBOT = re.compile(r"\b(robot\w*|claw\w*|gripper\w*|manipulator\w*|mech(anical)?[_-]?(hand|arm)\w*|end[_-]?effector\w*|torso\w*|mannequin\w*)\b", re.I)
# hand-building identifiers: a word that is (or starts/ends with) finger/palm/thumb/knuckle/phalanx, but not
# lab words that merely contain them (thumbscrew, fingerprint) and not lab-hand pose fields in object literals.
HANDGEO = re.compile(r"\b(?!thumbscrew|thumbwheel|thumbnail|fingerprint)(\w*(?:finger|knuckle|phalan)\w*|palm\w*|\w*Palm|thumb\w*|\w*Thumb)\b", re.I)
POSE_FIELD = re.compile(r"\b(palm|fingers)\s*:")      # createLabHand / track pose keys are allowed
STRIP = re.compile(r"//[^\n]*|/\*.*?\*/|'[^'\n]*'|\"[^\"\n]*\"|`[^`]*`", re.S)
POINT_NAMES = {"thumb_tip", "middle_tip", "index_tip"}
ALLOWED = {"labhand.ts", "handdata.ts", "lwmkit.ts", "entitytypes.ts"}


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    src = Path(sys.argv[1])
    expected = "--hands-expected" in sys.argv
    problems, uses = [], 0
    for f in sorted(src.rglob("*.ts")) + sorted(src.rglob("*.js")):
        if "node_modules" in f.parts or f.name.endswith(".d.ts"):
            continue
        if f.name.lower() in ALLOWED:
            ref = LIB / f.name
            if ref.exists() and sha(ref) != sha(f):
                problems.append(f"{f}: modified copy of lab-hand {f.name}; copy it unchanged from {ref}")
            continue
        text = f.read_text(errors="ignore")
        uses += len(re.findall(r"\bcreateLabHand\s*\(", text))
        for m in ROBOT.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            problems.append(f"{f}:{line}: robot/torso term '{m.group(0)}' - use createLabHand, no robots or bodies")
        code = STRIP.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)   # blank out comments/strings, keep lines
        code = POSE_FIELD.sub("", code)
        geo = [m for m in HANDGEO.finditer(code) if m.group(0).lower() not in POINT_NAMES]
        if geo:
            line = code.count("\n", 0, geo[0].start()) + 1
            problems.append(f"{f}:{line}: hand geometry term '{geo[0].group(0)}' ({len(geo)}x) - do not build hands, use createLabHand")
    if expected and uses == 0:
        problems.append("hands are visible in the reference but createLabHand is never called")
    ok = not problems
    print(json.dumps({"ok": ok, "createLabHand_calls": uses, "problems": problems[:30]}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
