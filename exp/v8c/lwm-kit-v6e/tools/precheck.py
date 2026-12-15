#!/usr/bin/env python3
"""Agent-side pre-delivery check (run inside the container before whitebox-render). Prints one JSON line; exit 0 = ok.

  python3 /opt/lwm-kit/tools/precheck.py [--scene /home/node/project/scene] [--no-hands]

Checks
  kit      scene/src/kit/{labHand,handData,lwmKit,entityTypes}.ts are unmodified copies of /opt/lwm-kit/src
  install  main.ts calls installLwmState(...) and at least one registerEntity(...) exists
  hands    check_hands.py (no hands built from primitives, no robots/torsos); --hands-expected unless --no-hands
  text     no 2D text in scene code (TextGeometry, fillText, CSS2D/3D renderers, troika)
  state    builds the scene (vite build) and, in headless Chromium, reads window.__LWM_STATE__ at 24 Hz:
           every registered entity has a known type; hands registered as type 'hand'; at least one entity is visible
  camera   a locked reference needs one camera pose for the whole clip (--camera-moves when the reference pans/zooms)
  motion   no registered object jumps >4 cm between consecutive frames more than once
  hold     a tool a hand holds is attached with hand.hold(tool) and stays rigid relative to the hand
"""
import argparse, hashlib, os, json, re, subprocess, sys, tempfile, threading, http.server, functools
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
TEXT_PAT = re.compile(r"\b(TextGeometry|TextBufferGeometry|FontLoader|CSS2DRenderer|CSS3DRenderer|CSS2DObject|troika|fillText|strokeText)\b")
FILES = ["labHand.ts", "handData.ts", "lwmKit.ts", "entityTypes.ts", "glassware.ts"]


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scene", default="/home/node/project/scene")
    ap.add_argument("--no-hands", action="store_true", help="no human hand is visible in the reference")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--camera-moves", action="store_true", help="the reference camera really moves (pan/zoom/handheld)")
    ap.add_argument("--body", action="store_true", help="the reference shows the person's torso/shoulders/head")
    ap.add_argument("--expect", default="", help="expect.json from the reference caption: its entity categories must be "
                    "covered by the scene. Defaults to ../input/expect.json when present.")
    a = ap.parse_args()
    scene = Path(a.scene); src = scene / "src"
    problems = []

    for f in FILES:
        hits = [p for p in src.rglob(f) if "node_modules" not in p.parts]
        if not hits:
            problems.append(f"kit: {f} missing; cp /opt/lwm-kit/src/{f} {src}/kit/")
        elif any(sha(p) != sha(KIT / "src" / f) for p in hits):
            problems.append(f"kit: {f} differs from /opt/lwm-kit/src/{f}; copy it unchanged")

    code = {p: p.read_text(errors="ignore") for p in list(src.rglob("*.ts")) + list(src.rglob("*.js"))
            if "node_modules" not in p.parts and p.name not in FILES}
    allc = "\n".join(code.values())
    if "installLwmState(" not in allc:
        problems.append("install: call installLwmState({scene, camera, renderer, renderAt, duration, state, holding}) in main.ts")
    if "registerEntity(" not in allc:
        problems.append("install: registerEntity(object, {id, type}) every physical object and every hand")

    args = [sys.executable, str(KIT / "tools" / "check_hands.py"), str(src)] + ([] if a.no_hands else ["--hands-expected"])
    hc = subprocess.run(args, capture_output=True, text=True)
    try:
        h = json.loads(hc.stdout.strip().splitlines()[-1])
        problems += [f"hands: {x}" for x in h.get("problems", [])]
    except Exception:
        problems.append("hands: check_hands.py failed: " + hc.stderr[-200:])

    for p, t in code.items():
        for m in TEXT_PAT.finditer(t):
            problems.append(f"text: {p.relative_to(src)}:{t.count(chr(10), 0, m.start()) + 1}: {m.group(0)} (no 2D text)")

    state = None
    if not a.no_browser and not problems:
        state = probe_state(scene, problems, a.no_hands, a.camera_moves, a.body or os.environ.get('LWM_BODY_REQUIRED') == '1',
                        a.expect or _find_expect(scene))

    ok = not problems
    print(json.dumps({"ok": ok, "problems": problems[:40], "entities": state}, ensure_ascii=False))
    return 0 if ok else 1


# Glassware dimension guard (v6e-alpha).
# Agents override the builders' calibrated defaults with implausible values — a 19.6 cm test tube in a
# rack ("far too long, extending out of frame"), a 16.6 cm funnel. The kit's defaults match real lab
# glass, so a value outside roughly [0.5x, 2.2x] of the default is either a large/small variant that
# the caption called out, or a mistake. Arguments are often identifiers (height: TUBE_LEN), so resolve
# simple numeric const/let bindings in the same file before judging.
GLASSWARE_DEFAULTS = {
    "createBeaker":              {"radius": 0.032, "height": 0.070},
    "createFlask":               {"radius": 0.042, "height": 0.095, "neck": 0.030},
    "createGraduatedCylinder":   {"radius": 0.014, "height": 0.190},
    "createPetriDish":           {"radius": 0.045, "height": 0.012},
    "createRoundFlask":          {"radius": 0.043, "neck": 0.035},
    "createFunnel":              {"radius": 0.035, "height": 0.045, "stem": 0.075},
    "createTestTube":            {"radius": 0.008, "height": 0.075},
    "createVial":                {"radius": 0.011, "height": 0.045},
    "createVolumetricFlask":     {"radius": 0.038, "neck": 0.055},
    "createSeparatoryFunnel":    {"radius": 0.033, "height": 0.052, "stem": 0.075},
    "createGlassTube":           {"radius": 0.004, "height": 0.120},
}
_DIM_LO, _DIM_HI = 0.5, 2.2

# Per-(builder, param) overrides, set from measured association rather than a uniform factor.
# Grouping the 239 scored pairs by violation type showed that a large beaker is not a mistake:
# createBeaker height was flagged on 14 clips whose judge delta averaged +0.25 (a 3 L beaker really is
# ~24 cm tall, and wide shots legitimately show one). Guarding it would block a change that helps.
# Funnel stem is the opposite: 4 clips averaging -0.88, and a 16 cm stem on a 4.5 cm funnel is not a
# real object. So the cap there stays tight.
_DIM_OVERRIDE = {
    ("createBeaker", "height"):        (0.5, 3.6),   # up to ~25 cm: 3 L beakers are real
    ("createFunnel", "stem"):          (0.5, 1.6),   # a long thin stem reads wrong; tighten
}


def check_glassware_dimensions(scene_txt, HINTS=None):
    """Flag builder calls whose radius/height/neck/stem is far outside the calibrated default."""
    import re as _re
    consts = {}
    for m in _re.finditer(r"\b(?:const|let|var)\s+([A-Za-z_][\w]*)\s*=\s*([0-9]*\.?[0-9]+)\s*[;\n]", scene_txt):
        try:
            consts[m.group(1)] = float(m.group(2))
        except ValueError:
            pass
    problems = []
    for builder, params in GLASSWARE_DEFAULTS.items():
        for call in _re.finditer(builder + r"\s*\(\s*\{([^}]*)\}", scene_txt):
            args = call.group(1)
            for param, default in params.items():
                m = _re.search(param + r"\s*:\s*([A-Za-z_][\w]*|[0-9]*\.?[0-9]+)", args)
                if not m:
                    continue
                raw = m.group(1)
                try:
                    val = float(raw)
                except ValueError:
                    if raw not in consts:
                        continue
                    val = consts[raw]
                f_lo, f_hi = _DIM_OVERRIDE.get((builder, param), (_DIM_LO, _DIM_HI))
                lo, hi = default * f_lo, default * f_hi
                # a size hint narrows the acceptable band further: "large" must actually be large,
                # "small" must actually be small, otherwise the hint had no visible effect
                hint = (HINTS or {}).get(builder)
                if hint == "large":
                    lo = default * 1.2
                elif hint == "small":
                    hi = default * 0.85
                if val < lo or val > hi:
                    problems.append(
                        "glassware size: %s %s = %.3f m is outside [%.3f, %.3f] m (kit default %.3f). "
                        "The defaults are calibrated to real lab glassware; keep them unless the reference "
                        "clearly shows a different size class." % (builder, param, val, lo, hi, default))
    return problems


def _find_expect(scene):
    """expect.json sits next to the scene inside the project: project/input/expect.json."""
    for cand in (scene / "input" / "expect.json", scene.parent / "input" / "expect.json"):
        if cand.is_file():
            return str(cand)
    return ""


def probe_state(scene, problems, no_hands, camera_moves=False, body=False, expect_path=''):
    from playwright.sync_api import sync_playwright
    with tempfile.TemporaryDirectory() as tmp:
        dist = Path(tmp) / "dist"
        r = subprocess.run(["npx", "vite", "build", "--outDir", str(dist), "--emptyOutDir", "--logLevel", "error", "--base", "./"],
                           cwd=scene, capture_output=True, text=True)
        if r.returncode:
            problems.append("build: vite build failed: " + (r.stderr or r.stdout)[-300:])
            return None
        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass
        h = functools.partial(Quiet, directory=str(dist))
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with sync_playwright() as p:
                b = p.chromium.launch(headless=True, args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
                pg = b.new_page(viewport={"width": 640, "height": 360})
                pg.goto(f"http://127.0.0.1:{port}/?capture=1")
                pg.wait_for_function("() => Boolean(window.__IMG2THREEJS_READY__)", timeout=120000)
                if not pg.evaluate("() => typeof window.__LWM_STATE__ === 'function'"):
                    problems.append("state: window.__LWM_STATE__ missing (installLwmState not reached)")
                    return None
                dur = pg.evaluate("() => window.__MEDIA2THREEJS_DURATION__")
                seen, types, hands_vis = set(), {}, 0
                n = max(2, int(dur * 24) + 1)
                states = pg.evaluate("(ts) => ts.map(t => window.__LWM_STATE__(t))", [dur * k / (n - 1) for k in range(n)])
                for s in states:
                    for e in s["entities"]:
                        types[e["id"]] = e["type"]
                        if e["visible"] and e.get("bbox2d"):
                            seen.add(e["id"])
                            hands_vis += e["type"] == "hand"
                b.close()
                motion_checks(states, problems, camera_moves)
        finally:
            srv.shutdown()
    if not seen:
        problems.append("state: no registered entity is ever visible on screen")
    # Object-category coverage.  The caption's entity categories and the kit's ENTITY_CATEGORY are the
    # same vocabulary, so the reference's category set is ground truth for what the scene must contain.
    # The judge's most common complaint is exactly this ("the proxy shows a small cup instead",
    # "bottle looks empty/hollow"), and it is deterministic to check here instead of after a 90-minute
    # render.  Tolerance: allow up to 40% of the categories to be missing, so a single hard-to-model
    # category (liquid, solid) does not trap the agent in a correction loop — the failure mode is a
    # scene that skipped a whole kind of object.
    if expect_path and Path(expect_path).is_file():
        try:
            exp = json.loads(Path(expect_path).read_text())
            want = [c for c in exp.get("categories", []) if c and c != "other"]
            got = {e["category"] for s in states for e in s["entities"] if e["visible"]}
            # Liquid and solid may legitimately live as a .fill child of a container instead of being
            # registered on their own, so tolerate those; everything else is a hard requirement. Glassware
            # is the single most common complaint (0.37 per clip), so it is never tolerated away.
            SOFT = {"liquid", "solid"}
            missing = [c for c in want if c not in got and c not in SOFT]
            # A hand-made cylinder registered as type 'beaker' satisfies the category check while
            # teaching the video model nothing about the real shape (the judge's complaint is exactly
            # "the proxy shows a small cup instead"). So when the reference contains glassware, require
            # the scene to actually call one of the kit's canonical builders.
            # flatten the scene source once, unconditionally: the builder check, the component check and
            # the dimension guard all scan it, and not every clip has a glassware category
            scene_txt = ""
            _src = scene / "src"
            for pth in list(_src.rglob("*.ts")) + list(_src.rglob("*.js")):
                if "node_modules" in pth.parts or "kit" in pth.parts:
                    continue
                try:
                    scene_txt += pth.read_text(errors="ignore")
                except Exception:
                    pass
            if "glassware" in want:
                # v6d: when expect.json names the exact containers the reference shows, every one of
                # them must be built. A test tube built as a beaker is the failure this replaces —
                # the category was right, the object was wrong (58% of the v6c losses).
                required = exp.get("glassware_components") or []
                if required:
                    absent = [b for b in required if b not in scene_txt]
                    if absent:
                        problems.append(
                            "objects: expect.json lists %s but the scene never calls %s. "
                            "Each named container must be built with its matching kit function — do not "
                            "substitute one shape for another (a test tube is createTestTube, not createBeaker "
                            "or createFunnel). See the glassware_components field in project/input/expect.json."
                            % (", ".join(required), ", ".join(absent)))
                else:
                    builders = ("createBeaker", "createFlask", "createRoundFlask", "createGraduatedCylinder",
                                "createPetriDish", "createFunnel", "createTestTube", "createVial",
                                "createVolumetricFlask", "createSeparatoryFunnel", "createGlassTube")
                    if not any(b in scene_txt for b in builders):
                        problems.append(
                            "objects: the reference contains glassware, but the scene never calls a kit builder. "
                            "A hand-made cylinder registered as type 'beaker' does not count: import the "
                            "builders from './kit/glassware' and call the appropriate one.")
            for prob in check_glassware_dimensions(scene_txt, exp.get("size_hints") or {}):
                problems.append(prob)
            if want and missing:
                problems.append("objects: the reference contains %s but the scene registers no entity of category %s; "
                                "build every kind of object the reference shows (use /opt/lwm-kit/src/glassware.ts for "
                                "beaker/flask/cylinder/dish/funnel, and give containers a .fill for their liquid)"
                                % (", ".join(want), ", ".join(missing)))
        except Exception as e:
            problems.append("objects: could not read %s: %s" % (expect_path, str(e)[:80]))
    if body and not any(types.get(i) == "body" for i in seen):
        problems.append("body: the reference shows the person's torso/shoulders/head but no registered 'body' entity is visible; "
                        "add createLabBody, registerEntity(body.root, {id: 'body_1', type: 'body'}) and pass body.shoulder(side) to the hands")
    if not no_hands and hands_vis == 0:
        problems.append("state: no registered 'hand' entity is visible at any sampled time; register lab hands with type 'hand'")
    if sum(1 for t in types.values() if t == "other") > max(2, len(types) // 3):
        problems.append("state: too many entities typed 'other'; pick the closest type in entityTypes.ts")
    return {"count": len(types), "visible": len(seen), "types": sorted(set(types.values()))}


def _d(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5


def motion_checks(states, problems, camera_moves):
    """Dense (24 Hz) checks on __LWM_STATE__: these are the failure modes the proxy judge punishes most."""
    cams = [s["camera"] for s in states]
    path = sum(_d(cams[i]["position"], cams[i + 1]["position"]) for i in range(len(cams) - 1))
    fov = max(c["fov"] for c in cams) - min(c["fov"] for c in cams)
    qd = max(1 - abs(sum(x * y for x, y in zip(cams[0]["quaternion"], c["quaternion"]))) for c in cams)
    if not camera_moves and (path > 0.005 or fov > 0.2 or qd > 1e-4):
        problems.append(f"camera: moves (path {path:.3f} m, fov range {fov:.2f} deg) but the reference camera is locked; "
                        "use ONE camera pose for the whole clip (pass --camera-moves only if the reference itself pans/zooms)")
    # per-entity world tracks
    tr = {}
    for s in states:
        for e in s["entities"]:
            tr.setdefault(e["id"], []).append(e)
    for eid, es in tr.items():
        steps = [_d(es[i]["position"], es[i + 1]["position"]) for i in range(len(es) - 1)
                 if es[i]["visible"] and es[i + 1]["visible"]]
        if len(steps) < 6:
            continue
        # Judge a jump against the entity's OWN motion, not a fixed threshold. A hand that sweeps
        # fast is legitimately moving several cm per frame; the failure mode is a single frame that
        # jumps far outside that entity's established speed (a teleport), repeated. A fixed 4 cm
        # threshold flagged 18 of 20 precheck failures on real scenes and made agents slow their
        # hands down to pass, which is the opposite of what we want.
        p90 = sorted(steps)[int(0.9 * (len(steps) - 1))]
        limit = max(0.06, 5.0 * p90)
        big = [x for x in steps if x > limit]
        if len(big) >= 2:
            problems.append(f"continuity: '{eid}' teleports {len(big)}x (up to {max(big)*100:.0f} cm/frame, "
                            f"its own 90th-percentile step is {p90*100:.1f} cm); make the motion continuous")
    # hand / held-tool coupling
    hands = {eid: es for eid, es in tr.items() if es and es[0]["type"] == "hand"}
    for eid, es in tr.items():
        if not es or es[0]["type"] == "hand":
            continue
        rel = []
        for k, e in enumerate(es):
            hb = e.get("heldBy")
            if not hb:
                continue
            hand = next((h for h in hands.values() if h[k].get("handRoot") == hb), None)
            if hand:
                rel.append([a - b for a, b in zip(e["position"], hand[k]["position"])])
        if len(rel) >= 3:
            # the offset vector rotates with the hand; its LENGTH must stay fixed for a rigid hold
            L = [sum(x * x for x in r) ** 0.5 for r in rel]
            drift = max(L) - min(L)
            if drift > 0.02:
                problems.append(f"hold: '{eid}' drifts {drift*100:.0f} cm relative to the hand holding it; use hand.hold(tool)")
    # A frozen hand is never right in these clips: every reference shows the operator working. The judge
    # penalises it directly ("the proxy hand stays nearly static with fingers extended"), and a static hand
    # teaches the video model to ignore the proxy. Guard: only when the hand is visible for most of the
    # clip, so a hand that legitimately enters late is not punished for the frames it is absent.
    for hid, hs in hands.items():
        vis = [e for e in hs if e["visible"]]
        if len(vis) < 0.6 * len(hs) or len(vis) < 8:
            continue
        path = sum(_d(vis[i]["position"], vis[i + 1]["position"]) for i in range(len(vis) - 1)
                   if hs.index(vis[i + 1]) - hs.index(vis[i]) == 1)
        if path < 0.02:
            problems.append(f"motion: '{hid}' is visible for {len(vis)}/{len(hs)} frames but travels only "
                            f"{path*100:.1f} cm; key the hand so it performs the reference action")
    for hid, hs in hands.items():
        declared = {h.get("holding") for h in hs if h.get("holding")}
        for tid in declared:
            es = tr.get(tid)
            if es and not any(e.get("heldBy") for e in es):
                problems.append(f"hold: holding() says {hid} holds '{tid}' but it is never attached; call hand.hold({tid}) "
                                "so the tool moves with the hand")


if __name__ == "__main__":
    sys.exit(main())
