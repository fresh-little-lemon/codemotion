/**
 * lab-hand: the one standard human hand for LWM whiteboxes.
 *
 * A skinned human hand (WebXR generic-hand mesh, MIT, Copyright (c) 2019 Amazon) plus forearm, glove cuff and
 * sleeve, posed with a few numbers. Every whitebox uses this same hand, so the video model learns one mapping
 * "this hand -> a real hand". Do not build hands from spheres/cylinders and never draw robots or torsos.
 *
 *   import { createLabHand } from './labHand';
 *   const hand = createLabHand({ side: 'right', glove: 'purple', sleeve: 'labcoat' });
 *   scene.add(hand.root);
 *   hand.setPose({ at: [0.1, 0.12, 0], anchor: 'palm', fingers: [0, 0, -1], palm: [-1, 0, 0],
 *                  grip: 'cylinder', radius: 0.03, wristTwist: 0.2 });
 *
 * Or keyframes (linear interpolation, directions re-normalised, grip blended, wristTwist interpolated):
 *   const anim = hand.track([{ t: 0, ...poseA, wristTwist: 0 }, { t: 1.2, ...poseB, wristTwist: 0.5 }]);
 *   timeline: anim(t)            // call every frame with the shot time in seconds
 *
 * Units are metres, world space, Y up. The hand is ~19 cm from wrist to middle fingertip.
 */
import * as THREE from 'three';
import { HAND_DATA, type RawHand } from './handData';

export type Vec3 = [number, number, number];
export type Side = 'left' | 'right';
export type Glove = 'none' | 'white' | 'purple' | 'blue' | 'green' | 'black' | 'orange';
export type Sleeve = 'labcoat' | 'dark' | 'blue' | 'none';
export type GripName = 'relaxed' | 'open' | 'flat' | 'pinch' | 'tripod' | 'cylinder' | 'point' | 'fist' | 'hook';
export type Anchor = 'wrist' | 'palm' | 'pinch' | 'index_tip' | 'grip';

export interface LabHandOptions {
  side: Side;
  glove?: Glove;           // default 'none' (bare skin)
  skinColor?: number;      // default a neutral light skin tone
  sleeve?: Sleeve;         // default 'labcoat'
  sleeveColor?: number;    // overrides the sleeve preset colour
  scale?: number;          // default 1 (adult hand); 0.9-1.1 is plausible
  cuffLength?: number;     // glove cuff length beyond the wrist, m (default 0.07 with gloves, 0 bare)
}

export interface HandPose {
  /** World position of the anchor point. */
  at: Vec3;
  /** Which point of the hand `at` refers to (default 'wrist'). 'palm' = centre of the palm surface,
   *  'pinch' = between thumb tip and index tip (use for holding a rod, dropper, pipette, tweezers).
   *  'grip' = centreline of the cylinder held by a 'cylinder'/'hook' grip: put `at` on the object's axis. The
   *  held axis runs across the palm, perpendicular to `fingers` and to `palm`. */
  anchor?: Anchor;
  /** World direction the (straight) fingers point. */
  fingers: Vec3;
  /** World direction the palm faces (re-orthogonalised against `fingers`). */
  palm: Vec3;
  /** Grip preset (default 'relaxed'). */
  grip?: GripName;
  /** 0..1 blend from 'relaxed' to the grip (default 1). */
  amount?: number;
  /** Object radius for 'cylinder' and 'hook' grips, m (flask neck ~0.012, beaker ~0.035, bottle ~0.04). */
  radius?: number;
  /** Wrist rotation in radians around the forearm axis (fingers direction), applied after palm/fingers orientation.
   *  Positive = pronation (palm rotates toward the ground for a right hand with fingers forward).
   *  Use this to tilt a spoon/spatula held in a cylinder grip, or rotate a stirring rod. Default: 0. */
  wristTwist?: number;
  /** World point the forearm runs to (elbow). Default: straight back from the wrist along -fingers. */
  elbow?: Vec3;
  /** Extra point the upper arm runs to (shoulder), so the sleeve leaves the frame where the real arm does.
   *  Default: continues 0.45 m past the elbow along the forearm direction. */
  shoulder?: Vec3;
  visible?: boolean;
}

export interface PoseKey extends HandPose { t: number }

export interface LabHand {
  root: THREE.Group;
  side: Side;
  setPose(p: HandPose): void;
  /** Returns f(t) that applies the interpolated pose at shot time t (clamped to the first/last key). */
  track(keys: PoseKey[]): (t: number) => void;
  /** World positions of named points of the current pose (for contact checks / attaching objects). */
  point(name: Anchor | 'thumb_tip' | 'middle_tip'): THREE.Vector3;
  /** Rigidly attach a tool to the hand: from now on every setPose/track call also places `tool` so that its local
   *  point `toolPoint` sits on the hand anchor `at` (default 'grip' for cylinder grips, 'pinch' otherwise) and its
   *  local axis `toolAxis` (default +Y, the long axis of a rod/spoon/pipette built along Y) runs along the held axis.
   *  `roll` (rad) spins the tool about that axis. Call release(tool) when the hand lets go; the tool then stays where
   *  it was last placed until the scene moves it. Never animate a held tool yourself. */
  hold(tool: THREE.Object3D, opts?: { at?: Anchor; toolPoint?: Vec3; toolAxis?: Vec3; along?: 'across' | 'fingers'; roll?: number }): void;
  release(tool?: THREE.Object3D): void;
  /** The tools currently held (for the holding() callback of installLwmState). */
  held(): THREE.Object3D[];
  dispose(): void;
}

// ---------------------------------------------------------------------------------------------------------------
// grips: per-finger flexion (radians, split over MCP/PIP/DIP), finger spread, thumb opposition / flexion
// ---------------------------------------------------------------------------------------------------------------
interface Curl { idx: number; mid: number; ring: number; pinky: number; spread: number; thOpp: number; thFlex: number }
const FINGERS = ['index', 'middle', 'ring', 'pinky'] as const;

function gripCurl(name: GripName, radius: number): Curl {
  const wrap = (r: number, k = 1) => Math.min(3.6, (0.085 * k) / Math.max(0.006, r + 0.006));
  switch (name) {
    case 'open': return { idx: 0, mid: 0, ring: 0, pinky: 0, spread: 1, thOpp: 0.0, thFlex: 0 };
    case 'flat': return { idx: 0, mid: 0, ring: 0, pinky: 0, spread: 0, thOpp: 0.15, thFlex: 0 };
    case 'pinch': return { idx: 1.7, mid: 2.4, ring: 2.6, pinky: 2.7, spread: 0.1, thOpp: 1.0, thFlex: 0.9 };
    case 'tripod': return { idx: 2.0, mid: 2.1, ring: 2.6, pinky: 2.7, spread: 0.1, thOpp: 0.95, thFlex: 0.5 };
    case 'point': return { idx: 0.05, mid: 3.0, ring: 3.1, pinky: 3.1, spread: 0, thOpp: 0.8, thFlex: 0.9 };
    case 'fist': return { idx: 3.3, mid: 3.4, ring: 3.4, pinky: 3.4, spread: 0, thOpp: 0.9, thFlex: 1.1 };
    case 'cylinder': {
      const c = wrap(radius);
      return { idx: c, mid: c * 1.04, ring: c * 1.08, pinky: c * 1.12, spread: 0.1, thOpp: 0.75, thFlex: Math.min(1.0, c * 0.35) };
    }
    case 'hook': {
      const c = wrap(radius, 0.8);
      return { idx: c, mid: c, ring: c, pinky: c, spread: 0, thOpp: 0.1, thFlex: 0.1 };
    }
    case 'relaxed':
    default: return { idx: 0.45, mid: 0.6, ring: 0.75, pinky: 0.85, spread: 0.25, thOpp: 0.35, thFlex: 0.2 };
  }
}

function mixCurl(a: Curl, b: Curl, s: number): Curl {
  const o = {} as Curl;
  for (const k of Object.keys(a) as (keyof Curl)[]) o[k] = a[k] + (b[k] - a[k]) * s;
  return o;
}

// ---------------------------------------------------------------------------------------------------------------
// colours
// ---------------------------------------------------------------------------------------------------------------
const GLOVE: Record<Exclude<Glove, 'none'>, number> = {
  white: 0xeeeeea, purple: 0x7b5fc4, blue: 0x4f86d9, green: 0x5aa86a, black: 0x2a2a2e, orange: 0xe8873a,
};
const SLEEVE: Record<Exclude<Sleeve, 'none'>, number> = { labcoat: 0xf2f2ef, dark: 0x2f3340, blue: 0x3b5c8f };
const SKIN = 0xe2b59a;

// ---------------------------------------------------------------------------------------------------------------
// mesh construction
// ---------------------------------------------------------------------------------------------------------------
function b64(s: string): ArrayBuffer {
  const bin = atob(s);
  const u = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
  return u.buffer;
}
function typed(s: string, t: string): ArrayLike<number> & { length: number } {
  const buf = b64(s);
  return t === 'f32' ? new Float32Array(buf) : t === 'u16' ? new Uint16Array(buf) : t === 'u32' ? new Uint32Array(buf) : new Uint8Array(buf);
}

const PARENT: Record<string, string> = { 'thumb-metacarpal': 'wrist' };
for (const f of ['thumb', ...FINGERS.map((n) => `${n}-finger`)]) {
  const chain = f === 'thumb'
    ? ['thumb-metacarpal', 'thumb-phalanx-proximal', 'thumb-phalanx-distal', 'thumb-tip']
    : [`${f}-metacarpal`, `${f}-phalanx-proximal`, `${f}-phalanx-intermediate`, `${f}-phalanx-distal`, `${f}-tip`];
  PARENT[chain[0]] = 'wrist';
  for (let i = 1; i < chain.length; i++) PARENT[chain[i]] = chain[i - 1];
}

interface Rig {
  mesh: THREE.SkinnedMesh;
  bones: Record<string, THREE.Bone>;
  bindQ: Record<string, THREE.Quaternion>;   // local bind rotation (in hierarchy)
  bindW: Record<string, THREE.Matrix4>;      // bind world (mesh space) matrices
  /** canonical frame of the bind pose in mesh space: origin wrist, +Z fingers, +Y back of hand */
  canon: THREE.Matrix4;
  palmN: THREE.Vector3;                       // palm normal, mesh space
}

function buildRig(raw: RawHand, _side: Side, material: THREE.Material): Rig {
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(typed(raw.pos, raw.posT) as Float32Array, 3));
  g.setAttribute('normal', new THREE.BufferAttribute(typed(raw.nrm, raw.nrmT) as Float32Array, 3));
  const j = typed(raw.jnt, raw.jntT);
  g.setAttribute('skinIndex', new THREE.Uint16BufferAttribute(Array.from(j), 4));
  g.setAttribute('skinWeight', new THREE.BufferAttribute(typed(raw.wgt, raw.wgtT) as Float32Array, 4));
  g.setIndex(new THREE.BufferAttribute(typed(raw.idx, raw.idxT) as Uint16Array, 1));

  // bind world matrices from the flat glb joints (all children of the armature)
  const bindW: Record<string, THREE.Matrix4> = {};
  raw.names.forEach((n, i) => {
    bindW[n] = new THREE.Matrix4().compose(
      new THREE.Vector3(...(raw.t[i] as Vec3)), new THREE.Quaternion(...(raw.r[i] as [number, number, number, number])),
      new THREE.Vector3(1, 1, 1));
  });
  // re-parent into chains so finger rotations propagate
  const bones: Record<string, THREE.Bone> = {};
  const bindQ: Record<string, THREE.Quaternion> = {};
  for (const n of raw.names) { bones[n] = new THREE.Bone(); bones[n].name = n; }
  for (const n of raw.names) {
    const p = PARENT[n];
    const local = p ? new THREE.Matrix4().copy(bindW[p]).invert().multiply(bindW[n]) : bindW[n].clone();
    local.decompose(bones[n].position, bones[n].quaternion, bones[n].scale);
    bones[n].scale.set(1, 1, 1);
    bindQ[n] = bones[n].quaternion.clone();
    if (p) bones[p].add(bones[n]);
  }
  const ibm = new Float32Array(b64(raw.ibm));
  const inverses = raw.names.map((_, i) => new THREE.Matrix4().fromArray(ibm, i * 16));
  const skeleton = new THREE.Skeleton(raw.names.map((n) => bones[n]), inverses);
  const mesh = new THREE.SkinnedMesh(g, material);
  mesh.add(bones['wrist']);
  mesh.bind(skeleton, new THREE.Matrix4());
  mesh.frustumCulled = false;
  mesh.castShadow = true;
  mesh.receiveShadow = true;

  // canonical frame from joint positions
  const P = (n: string) => new THREE.Vector3().setFromMatrixPosition(bindW[n]);
  const wrist = P('wrist');
  const z = P('middle-finger-phalanx-proximal').sub(wrist).normalize();
  const across = P('index-finger-metacarpal').sub(P('pinky-finger-metacarpal'));
  across.addScaledVector(z, -across.dot(z)).normalize();          // towards the thumb side
  // back of the hand: away from where the thumb tip curls
  const thumbTip = P('thumb-tip').sub(wrist);
  let y = new THREE.Vector3().crossVectors(z, across).normalize();
  if (thumbTip.dot(y) > 0) y.negate();
  const x = new THREE.Vector3().crossVectors(y, z).normalize();
  const canon = new THREE.Matrix4().makeBasis(x, y, z).setPosition(wrist);
  return { mesh, bones, bindQ, bindW, canon, palmN: y.clone().negate() };
}

function tube(material: THREE.Material, r0: number, r1: number): THREE.Mesh {
  const m = new THREE.Mesh(new THREE.CylinderGeometry(r1, r0, 1, 20, 1, true), material);
  m.castShadow = true;
  return m;
}
function placeTube(m: THREE.Mesh, a: THREE.Vector3, b: THREE.Vector3): void {
  const d = new THREE.Vector3().subVectors(b, a);
  const len = d.length();
  m.visible = len > 1e-4;
  if (!m.visible) return;
  m.position.copy(a).addScaledVector(d, 0.5);
  m.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), d.divideScalar(len));
  m.scale.set(1, len, 1);
}

// ---------------------------------------------------------------------------------------------------------------
export function createLabHand(opts: LabHandOptions): LabHand {
  const side = opts.side;
  const scale = opts.scale ?? 1;
  const glove = opts.glove ?? 'none';
  const handColor = glove === 'none' ? (opts.skinColor ?? SKIN) : GLOVE[glove];
  const handMat = new THREE.MeshStandardMaterial({ color: handColor, roughness: glove === 'none' ? 0.62 : 0.45, metalness: 0 });
  const skinMat = new THREE.MeshStandardMaterial({ color: opts.skinColor ?? SKIN, roughness: 0.62, metalness: 0 });
  const sleeve = opts.sleeve ?? 'labcoat';
  const sleeveMat = new THREE.MeshStandardMaterial({
    color: opts.sleeveColor ?? (sleeve === 'none' ? SKIN : SLEEVE[sleeve]), roughness: 0.9, metalness: 0,
  });
  if (sleeve === 'none' && opts.sleeveColor === undefined) sleeveMat.color.setHex(opts.skinColor ?? SKIN);
  const cuffLen = (opts.cuffLength ?? (glove === 'none' ? 0 : 0.07)) * scale;

  const rig = buildRig(HAND_DATA[side], side, handMat);
  const root = new THREE.Group();
  root.name = `lab-hand-${side}`;
  root.userData.labHand = true;                    // marker for the pre-delivery check
  const handPivot = new THREE.Group();             // world placement of the canonical frame
  handPivot.scale.setScalar(scale);
  const canonInv = rig.canon.clone().invert();
  rig.mesh.applyMatrix4(canonInv);                 // mesh space -> canonical (wrist at origin, +Z fingers, +Y back)
  handPivot.add(rig.mesh);
  root.add(handPivot);
  root.userData.labHandPivot = handPivot;          // lwmKit reports this as the hand's position

  // forearm parts (world space, rebuilt per pose)
  const wristR = 0.026 * scale;
  const cuff = tube(handMat, wristR * 1.12, wristR * 1.25);
  const forearm = tube(skinMat, wristR, wristR * 1.35);
  const sleeveLow = tube(sleeveMat, wristR * 1.45, wristR * 1.62);
  const sleeveUp = tube(sleeveMat, wristR * 1.62, wristR * 1.85);
  const sleeveCap = new THREE.Mesh(new THREE.RingGeometry(wristR * 1.1, wristR * 1.78, 24), sleeveMat);
  root.add(cuff, forearm, sleeveLow, sleeveUp, sleeveCap);
  for (const m of [cuff, forearm, sleeveLow, sleeveUp, sleeveCap]) m.frustumCulled = false;

  // flexion axes per bone, expressed in each bone's local bind frame
  const axes: Record<string, THREE.Vector3> = {};
  const opposeAxis: THREE.Vector3 = new THREE.Vector3();
  let opposeMax = 1;
  {
    const palm = rig.palmN;                                        // mesh space
    const P = (n: string) => new THREE.Vector3().setFromMatrixPosition(rig.bindW[n]);
    const localAxis = (bone: string, worldAxis: THREE.Vector3) => {
      const q = new THREE.Quaternion();
      rig.bindW[bone].decompose(new THREE.Vector3(), q, new THREE.Vector3());
      return worldAxis.clone().applyQuaternion(q.invert()).normalize();
    };
    for (const f of FINGERS) {
      const n = `${f}-finger`;
      const dir = P(`${n}-tip`).sub(P(`${n}-phalanx-proximal`)).normalize();
      const ax = new THREE.Vector3().crossVectors(dir, palm).normalize();
      for (const seg of ['phalanx-proximal', 'phalanx-intermediate', 'phalanx-distal']) axes[`${n}-${seg}`] = localAxis(`${n}-${seg}`, ax);
      // spread: rotate the proximal about the palm normal
      axes[`${n}-spread`] = localAxis(`${n}-phalanx-proximal`, palm);
    }
    // thumb: flex towards the palm; oppose = swing the metacarpal so the tip travels towards the index tip
    const tBase = P('thumb-metacarpal');
    const tdir = P('thumb-tip').sub(P('thumb-phalanx-proximal')).normalize();
    const toIdx = P('index-finger-phalanx-intermediate').sub(tBase).normalize();
    const tax = new THREE.Vector3().crossVectors(tdir, palm).normalize();
    for (const seg of ['thumb-phalanx-proximal', 'thumb-phalanx-distal']) axes[seg] = localAxis(seg, tax);
    const tTip = P('thumb-tip').sub(tBase).normalize();
    const opp = new THREE.Vector3().crossVectors(tTip, toIdx).normalize();
    opposeAxis.copy(localAxis('thumb-metacarpal', opp));
    opposeMax = tTip.angleTo(toIdx);
  }
  const SPLIT = [0.42, 0.36, 0.22];
  const SPREAD = { index: 0.12, middle: 0.0, ring: -0.1, pinky: -0.22 };
  const qTmp = new THREE.Quaternion();
  const qTmp2 = new THREE.Quaternion();

  const cylCache = new Map<string, number>();
  /** Finger flexion that lands the fingertips on a cylinder of radius r whose axis lies across the palm. */
  function solveWrap(r: number, hook: boolean): number {
    const key = `${hook ? 'h' : 'c'}${Math.round(r * 1000)}`;
    const hit = cylCache.get(key);
    if (hit !== undefined) return hit;
    const centre = canonGripCentre(r);
    let best = 0, bestErr = Infinity;
    for (let c = 0; c <= 3.6; c += 0.05) {
      applyCurl({ idx: c, mid: c, ring: c, pinky: c, spread: 0, thOpp: 0, thFlex: 0 });
      let err = 0;
      for (const f of ['index_tip', 'middle_tip'] as const) {
        const p = canonPoint(f);
        const d = Math.hypot(p.y - centre.y, p.z - centre.z);
        err += Math.abs(d - (r + 0.009)) + (p.y > centre.y ? 0.05 : 0);  // tip must reach past the axis line
      }
      if (err < bestErr) { bestErr = err; best = c; }
    }
    cylCache.set(key, best);
    return best;
  }
  function canonGripCentre(r: number): THREE.Vector3 {
    applyCurl({ idx: 0, mid: 0, ring: 0, pinky: 0, spread: 0, thOpp: 0, thFlex: 0 });
    return canonPoint('palm').add(new THREE.Vector3(0, -(r + 0.006), 0.012));
  }
  function curlFor(grip: GripName, radius: number): Curl {
    const base = gripCurl(grip, radius);
    if (grip !== 'cylinder' && grip !== 'hook') return base;
    const c = solveWrap(radius, grip === 'hook');
    return { ...base, idx: c, mid: c, ring: c * 1.03, pinky: c * 1.06 };
  }

  function applyCurl(c: Curl): void {
    const vals = { index: c.idx, middle: c.mid, ring: c.ring, pinky: c.pinky };
    for (const f of FINGERS) {
      const n = `${f}-finger`;
      const segs = ['phalanx-proximal', 'phalanx-intermediate', 'phalanx-distal'];
      segs.forEach((seg, i) => {
        const b = `${n}-${seg}`;
        qTmp.setFromAxisAngle(axes[b], vals[f] * SPLIT[i]);
        rig.bones[b].quaternion.copy(rig.bindQ[b]).multiply(qTmp);
        if (i === 0) {
          qTmp2.setFromAxisAngle(axes[`${n}-spread`], SPREAD[f] * c.spread * (side === 'right' ? 1 : -1));
          rig.bones[b].quaternion.multiply(qTmp2);
        }
      });
    }
    qTmp.setFromAxisAngle(opposeAxis, c.thOpp * opposeMax);
    rig.bones['thumb-metacarpal'].quaternion.copy(rig.bindQ['thumb-metacarpal']).multiply(qTmp);
    rig.bones['thumb-phalanx-proximal'].quaternion.copy(rig.bindQ['thumb-phalanx-proximal'])
      .multiply(qTmp.setFromAxisAngle(axes['thumb-phalanx-proximal'], c.thFlex * 0.6));
    rig.bones['thumb-phalanx-distal'].quaternion.copy(rig.bindQ['thumb-phalanx-distal'])
      .multiply(qTmp.setFromAxisAngle(axes['thumb-phalanx-distal'], c.thFlex * 0.7));
  }

  // canonical-space anchor points for the current curl (computed from the posed skeleton)
  const tmpV = new THREE.Vector3();
  let gripRadius = 0.03;
  function canonPoint(name: Anchor | 'thumb_tip' | 'middle_tip'): THREE.Vector3 {
    rig.mesh.updateMatrixWorld(true);
    const inv = new THREE.Matrix4().copy(handPivot.matrixWorld).invert();
    const bw = (b: string) => new THREE.Vector3().setFromMatrixPosition(rig.bones[b].matrixWorld).applyMatrix4(inv);
    switch (name) {
      case 'wrist': return new THREE.Vector3(0, 0, 0);
      case 'palm': {
        const a = bw('middle-finger-metacarpal'), b = bw('middle-finger-phalanx-proximal');
        return a.lerp(b, 0.55).add(tmpV.set(0, -0.018, 0));
      }
      case 'pinch': return bw('thumb-tip').lerp(bw('index-finger-tip'), 0.5);
      case 'index_tip': return bw('index-finger-tip');
      case 'grip': {
        const a = bw('middle-finger-metacarpal'), b = bw('middle-finger-phalanx-proximal');
        return a.lerp(b, 0.55).add(tmpV.set(0, -0.018 - (gripRadius + 0.006), 0.012));
      }
      case 'thumb_tip': return bw('thumb-tip');
      case 'middle_tip': return bw('middle-finger-tip');
    }
  }

  const v = (a: Vec3) => new THREE.Vector3(a[0], a[1], a[2]);

  function setPose(p: HandPose, curl?: Curl): void {
    root.visible = p.visible ?? true;
    if (!root.visible) return;
    const grip = p.grip ?? 'relaxed';
    const radius = p.radius ?? 0.03;
    const wantCurl = curl ?? mixCurl(gripCurl('relaxed', radius), curlFor(grip, radius), p.amount ?? 1);
    gripRadius = radius;
    applyCurl(wantCurl);

    const z = v(p.fingers).normalize();
    const palm = v(p.palm);
    palm.addScaledVector(z, -palm.dot(z));
    if (palm.lengthSq() < 1e-8) palm.set(0, -1, 0).addScaledVector(z, -z.y);
    palm.normalize();
    const y = palm.clone().negate();                               // back of the hand
    const x = new THREE.Vector3().crossVectors(y, z).normalize();
    const basis = new THREE.Matrix4().makeBasis(x, y, z);
    handPivot.quaternion.setFromRotationMatrix(basis);
    
    // Apply wrist twist: rotate around the fingers axis (z)
    if (p.wristTwist) {
      const twistQ = new THREE.Quaternion().setFromAxisAngle(z, p.wristTwist);
      handPivot.quaternion.premultiply(twistQ);
    }
    
    handPivot.position.set(0, 0, 0);
    handPivot.updateMatrixWorld(true);
    root.updateMatrixWorld(true);
    // place so the requested anchor lands on `at`
    const anchorLocal = canonPoint(p.anchor ?? 'wrist').multiplyScalar(scale).applyQuaternion(handPivot.quaternion);
    const at = v(p.at);
    handPivot.position.copy(at).sub(anchorLocal);
    handPivot.updateMatrixWorld(true);

    // forearm / cuff / sleeve
    const wrist = handPivot.position.clone();
    const back = z.clone().negate();
    const elbow = p.elbow ? v(p.elbow) : wrist.clone().addScaledVector(back, 0.28 * scale);
    const armDir = elbow.clone().sub(wrist).normalize();
    const shoulder = p.shoulder ? v(p.shoulder) : elbow.clone().addScaledVector(armDir, 0.45 * scale);
    const wristIn = wrist.clone().addScaledVector(z, 0.012 * scale);  // tuck into the hand mesh
    const cuffEnd = wrist.clone().addScaledVector(armDir, Math.max(cuffLen, 0.0001));
    const sleeveStart = wrist.clone().addScaledVector(armDir, Math.max(cuffLen + 0.03 * scale, 0.07 * scale));
    cuff.visible = cuffLen > 0;
    if (cuffLen > 0) placeTube(cuff, wristIn, cuffEnd);
    placeTube(forearm, cuffLen > 0 ? cuffEnd : wristIn, sleeve === 'none' ? elbow : sleeveStart.clone().addScaledVector(armDir, 0.02));
    const showSleeve = sleeve !== 'none';
    sleeveLow.visible = sleeveUp.visible = sleeveCap.visible = showSleeve;
    if (showSleeve) {
      placeTube(sleeveLow, sleeveStart, elbow);
      placeTube(sleeveUp, elbow, shoulder);
      sleeveCap.position.copy(sleeveStart);
      sleeveCap.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), armDir.clone().negate());
    } else {
      placeTube(sleeveUp, elbow, shoulder);
      sleeveUp.visible = true;
    }
    root.updateMatrixWorld(true);
    placeHeld();
  }

  function track(keys: PoseKey[]): (t: number) => void {
    const ks = [...keys].sort((a, b) => a.t - b.t);
    if (!ks.length) throw new Error('lab-hand track: no keys');
    return (t: number) => {
      if (t <= ks[0].t) return setPose(ks[0]);
      if (t >= ks[ks.length - 1].t) return setPose(ks[ks.length - 1]);
      let i = 0;
      while (ks[i + 1].t < t) i++;
      const a = ks[i], b = ks[i + 1];
      const s = (t - a.t) / Math.max(1e-6, b.t - a.t);
      const L = (p: Vec3, q: Vec3): Vec3 => [p[0] + (q[0] - p[0]) * s, p[1] + (q[1] - p[1]) * s, p[2] + (q[2] - p[2]) * s];
      const curlOf = (k: PoseKey) => mixCurl(gripCurl('relaxed', k.radius ?? 0.03), curlFor(k.grip ?? 'relaxed', k.radius ?? 0.03), k.amount ?? 1);
      const ca = curlOf(a), cb = curlOf(b);
      const twist = (a.wristTwist ?? 0) + ((b.wristTwist ?? 0) - (a.wristTwist ?? 0)) * s;
      setPose({
        at: L(a.at, b.at), anchor: (s < 0.5 ? a : b).anchor ?? 'wrist',
        fingers: L(a.fingers, b.fingers), palm: L(a.palm, b.palm),
        wristTwist: twist,
        elbow: a.elbow && b.elbow ? L(a.elbow, b.elbow) : (s < 0.5 ? a : b).elbow,
        shoulder: a.shoulder && b.shoulder ? L(a.shoulder, b.shoulder) : (s < 0.5 ? a : b).shoulder,
        visible: (s < 0.5 ? a : b).visible,
        radius: (a.radius ?? 0.03) + ((b.radius ?? 0.03) - (a.radius ?? 0.03)) * s,
      }, mixCurl(ca, cb, s));
    };
  }

  interface Held { tool: THREE.Object3D; at: Anchor; toolPoint: THREE.Vector3; toolAxis: THREE.Vector3; along: 'across' | 'fingers'; roll: number }
  const holds: Held[] = [];
  const _q = new THREE.Quaternion(), _q2 = new THREE.Quaternion(), _m = new THREE.Matrix4();
  function placeHeld(): void {
    if (!holds.length) return;
    handPivot.updateMatrixWorld(true);
    const hq = new THREE.Quaternion(); handPivot.getWorldQuaternion(hq);
    for (const h of holds) {
      // held axis in hand canonical frame: across the palm (x) for cylinder/hook grips, along the fingers (z) for pinch
      const axisCanon = h.along === 'fingers' ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(1, 0, 0);
      const axisW = axisCanon.applyQuaternion(hq).normalize();
      _q.setFromUnitVectors(h.toolAxis, axisW);
      _q2.setFromAxisAngle(axisW, h.roll);
      const qW = _q2.multiply(_q);
      const parent = h.tool.parent;
      const pinW = point(h.at);
      const offW = h.toolPoint.clone().applyQuaternion(qW);
      const posW = new THREE.Vector3().copy(pinW).sub(offW);
      if (parent) {
        parent.updateMatrixWorld(true);
        _m.copy(parent.matrixWorld).invert();
        h.tool.position.copy(posW.applyMatrix4(_m));
        const pq = new THREE.Quaternion(); parent.getWorldQuaternion(pq);
        h.tool.quaternion.copy(pq.invert().multiply(qW));
      } else {
        h.tool.position.copy(posW); h.tool.quaternion.copy(qW);
      }
      h.tool.updateMatrixWorld(true);
    }
  }
  function hold(tool: THREE.Object3D, o: { at?: Anchor; toolPoint?: Vec3; toolAxis?: Vec3; along?: 'across' | 'fingers'; roll?: number } = {}): void {
    release(tool);
    const pinchLike = o.at === 'pinch' || o.at === 'index_tip';
    holds.push({ tool, at: o.at ?? 'grip', toolPoint: v(o.toolPoint ?? [0, 0, 0]), toolAxis: v(o.toolAxis ?? [0, 1, 0]).normalize(),
                 along: o.along ?? (pinchLike ? 'fingers' : 'across'), roll: o.roll ?? 0 });
    tool.userData.heldBy = root.name;
    placeHeld();
  }
  function release(tool?: THREE.Object3D): void {
    for (let i = holds.length - 1; i >= 0; i--) if (!tool || holds[i].tool === tool) { delete holds[i].tool.userData.heldBy; holds.splice(i, 1); }
  }
  function held(): THREE.Object3D[] { return holds.map((h) => h.tool); }

  function point(name: Anchor | 'thumb_tip' | 'middle_tip'): THREE.Vector3 {
    return canonPoint(name).applyMatrix4(handPivot.matrixWorld);
  }

  function dispose(): void {
    rig.mesh.geometry.dispose();
    for (const m of [cuff, forearm, sleeveLow, sleeveUp]) m.geometry.dispose();
    sleeveCap.geometry.dispose();
    handMat.dispose(); skinMat.dispose(); sleeveMat.dispose();
  }

  setPose({ at: [0, 0, 0], fingers: [0, 0, 1], palm: [0, -1, 0] });
  return { root, side, setPose, track, point, hold, release, held, dispose };
}

// ---------------------------------------------------------------------------------------------------------------
// operator body: a plain torso + lab coat + neck/head stand-in for shots where the person's body is in frame
// ---------------------------------------------------------------------------------------------------------------
export interface LabBodyOptions {
  /** Coat colour preset (same as the sleeves): 'labcoat' white, 'dark', 'blue'. */
  coat?: Exclude<Sleeve, 'none'>;
  coatColor?: number;
  /** Include a simple head (sphere) above the neck. Default true. */
  head?: boolean;
  skinColor?: number;
  scale?: number;
}
export interface LabBody {
  root: THREE.Group;
  /** World positions of the two shoulders; pass them as `shoulder` in the hands' poses so the sleeves meet the body. */
  shoulder(side: Side): THREE.Vector3;
  /** Natural two-bone arm for a hand whose wrist will be at `wrist`: returns `elbow` and `shoulder` to pass to
   *  hand.setPose. The elbow is placed by IK (upper arm 0.28 m, forearm 0.26 m) and biased out and down, so the
   *  arm bends like a real arm instead of stretching in a straight line. Always prefer this over a hand-built
   *  elbow: a straight wrist-to-shoulder tube is what makes arms look long and sweeping. */
  arm(side: Side, wrist: Vec3 | THREE.Vector3): { elbow: Vec3; shoulder: Vec3 };
  /** Place the body: `chest` = world centre of the chest surface, `facing` = direction the person faces (towards the bench),
   *  `lean` = forward lean in radians (bowing over the bench). */
  setPose(p: { chest: Vec3; facing: Vec3; lean?: number; visible?: boolean }): void;
}
export function createLabBody(opts: LabBodyOptions = {}): LabBody {
  const s = opts.scale ?? 1;
  const coatMat = new THREE.MeshStandardMaterial({ color: opts.coatColor ?? SLEEVE[opts.coat ?? 'labcoat'], roughness: 0.9 });
  const skinMat = new THREE.MeshStandardMaterial({ color: opts.skinColor ?? SKIN, roughness: 0.62 });
  const root = new THREE.Group(); root.name = 'lab-body'; root.userData.labBody = true;
  const pivot = new THREE.Group(); root.add(pivot);
  // local frame: +Y up the spine, +Z = facing direction, origin at the chest surface centre
  const torso = new THREE.Mesh(new THREE.CapsuleGeometry(0.17 * s, 0.42 * s, 8, 24), coatMat);
  torso.scale.set(1, 1, 0.62); torso.position.set(0, -0.06 * s, -0.11 * s); pivot.add(torso);
  const neck = new THREE.Mesh(new THREE.CylinderGeometry(0.05 * s, 0.055 * s, 0.1 * s, 16), skinMat);
  neck.position.set(0, 0.36 * s, -0.11 * s); pivot.add(neck);
  if (opts.head ?? true) {
    const head = new THREE.Mesh(new THREE.SphereGeometry(0.1 * s, 24, 18), skinMat);
    head.scale.set(0.9, 1.15, 1); head.position.set(0, 0.52 * s, -0.1 * s); pivot.add(head);
  }
  for (const m of pivot.children) { m.castShadow = true; m.receiveShadow = true; }
  const SH: Record<Side, THREE.Vector3> = { right: new THREE.Vector3(-0.19 * s, 0.26 * s, -0.1 * s), left: new THREE.Vector3(0.19 * s, 0.26 * s, -0.1 * s) };
  const UPPER = 0.28 * s, FORE = 0.26 * s;
  function arm(side: Side, wristIn: Vec3 | THREE.Vector3): { elbow: Vec3; shoulder: Vec3 } {
    root.updateMatrixWorld(true);
    const sh = SH[side].clone().applyMatrix4(pivot.matrixWorld);
    const wr = wristIn instanceof THREE.Vector3 ? wristIn.clone() : new THREE.Vector3(...wristIn);
    const d = wr.clone().sub(sh);
    let dist = d.length();
    const dir = dist > 1e-6 ? d.clone().divideScalar(dist) : new THREE.Vector3(0, -1, 0);
    // clamp the reach so IK stays solvable, then solve the elbow angle with the law of cosines
    dist = Math.min(Math.max(dist, Math.abs(UPPER - FORE) + 0.01), UPPER + FORE - 0.005);
    const cosSh = Math.max(-1, Math.min(1, (UPPER * UPPER + dist * dist - FORE * FORE) / (2 * UPPER * dist)));
    const angSh = Math.acos(cosSh);
    // bend the elbow outwards and downwards: the plane containing the arm is spanned by dir and this "down-out" bias
    const bias = new THREE.Vector3(side === 'right' ? -1 : 1, -0.85, -0.25).normalize();
    const perp = bias.clone().addScaledVector(dir, -bias.dot(dir));
    if (perp.lengthSq() < 1e-8) perp.set(0, -1, 0);
    perp.normalize();
    const elbow = sh.clone()
      .addScaledVector(dir, Math.cos(angSh) * UPPER)
      .addScaledVector(perp, Math.sin(angSh) * UPPER);
    return { elbow: elbow.toArray() as Vec3, shoulder: sh.toArray() as Vec3 };
  }
  return {
    root,
    arm,
    shoulder: (side) => { root.updateMatrixWorld(true); return SH[side].clone().applyMatrix4(pivot.matrixWorld); },
    setPose: (p) => {
      root.visible = p.visible ?? true;
      const f = new THREE.Vector3(...p.facing); f.y = 0; f.normalize();
      pivot.position.set(...p.chest);
      pivot.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), f);
      if (p.lean) pivot.quaternion.multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), p.lean));
      root.updateMatrixWorld(true);
    },
  };
}
