/**
 * lwm-kit glassware: canonical lab containers, so a scene does not have to invent them.
 *
 * Why this exists: a judge comparing the whitebox with the reference repeatedly reported glassware
 * either missing or reduced to a flat card ("the proxy shows only a flat card", "beaker looks
 * hollow"), and containers that are present but visually empty ("buffer liquid filling the tank:
 * the proxy shows only a thin blue strip").  Container errors plus empty containers are the single
 * largest object-completeness bucket.  Use these builders instead of hand-made cylinders, and give
 * every container that holds something a liquid child via `fill()`.
 *
 * All dimensions are metres.  The origin of every group is the BOTTOM CENTRE of the container, so it
 * can be dropped onto a bench by setting `group.position.y = benchY`.  Glass is a single shared
 * material per call (transparent, low roughness) exactly because a whitebox wants a readable
 * silhouette, not optical accuracy.
 */
import * as THREE from 'three';

const GLASS = () => new THREE.MeshStandardMaterial({
  color: 0xdfe9f0, roughness: 0.12, metalness: 0.0, transparent: true, opacity: 0.28,
  side: THREE.DoubleSide, depthWrite: false,
});

export interface Glassware extends THREE.Group { fill: Fill }

export interface Fill {
  /** 0..1 of the container's inner height */
  setLevel(level: number): void;
  setColor(hex: number): void;
  mesh: THREE.Mesh;
}

/** A liquid volume that sits on the container floor and grows upward with `level`. */
export function createFill(o: {
  radiusBottom: number; radiusTop?: number; height: number;
  level?: number; color?: number; opacity?: number;
}): Fill {
  const rTop = o.radiusTop ?? o.radiusBottom;
  const geo = new THREE.CylinderGeometry(Math.max(0.002, rTop * 0.985), Math.max(0.002, o.radiusBottom * 0.985),
                                        o.height, 32, 1, false);
  geo.translate(0, o.height / 2, 0);                     // y = 0 is the container floor
  const mat = new THREE.MeshStandardMaterial({
    color: o.color ?? 0x9ecae1, roughness: 0.1, metalness: 0, transparent: true,
    opacity: o.opacity ?? 0.8, side: THREE.DoubleSide,
  });
  const mesh = new THREE.Mesh(geo, mat);
  mesh.receiveShadow = true;
  const setLevel = (level: number): void => {
    const l = Math.min(1, Math.max(0, level));
    mesh.scale.y = Math.max(0.001, l);
    mesh.visible = l > 0.004;
  };
  setLevel(o.level ?? 0.5);
  return { mesh, setLevel, setColor: (hex: number) => mat.color.setHex(hex) };
}

function glassGroup(): Glassware { return new THREE.Group() as Glassware; }

/** Straight-walled beaker with a lip.  Typical 100 mL: r=0.032, h=0.070. */
export function createBeaker(o: { radius?: number; height?: number; level?: number; liquidColor?: number } = {}): Glassware {
  const r = o.radius ?? 0.032, h = o.height ?? 0.07, t = 0.0015;
  const g = glassGroup();
  const mat = GLASS();
  const wall = new THREE.Mesh(new THREE.CylinderGeometry(r, r, h, 40, 1, true), mat);
  wall.position.y = h / 2; wall.receiveShadow = true; g.add(wall);
  const floor = new THREE.Mesh(new THREE.CylinderGeometry(r, r, t, 40), mat);
  floor.position.y = t / 2; g.add(floor);
  const lip = new THREE.Mesh(new THREE.TorusGeometry(r, t * 1.4, 8, 40), mat);
  lip.rotation.x = Math.PI / 2; lip.position.y = h; g.add(lip);
  const f = createFill({ radiusBottom: r, height: h - t, level: o.level ?? 0.35, color: o.liquidColor });
  f.mesh.position.y = t; g.add(f.mesh);
  g.fill = f;
  return g;
}

/** Conical (Erlenmeyer) flask: cone body with a short neck.  250 mL: r=0.042, h=0.095. */
export function createFlask(o: { radius?: number; height?: number; neck?: number; level?: number; liquidColor?: number } = {}): Glassware {
  const r = o.radius ?? 0.042, h = o.height ?? 0.095, neckH = o.neck ?? 0.030, neckR = r * 0.32, t = 0.0015;
  const g = glassGroup();
  const mat = GLASS();
  const body = new THREE.Mesh(new THREE.CylinderGeometry(neckR, r, h, 40, 1, true), mat);
  body.position.y = h / 2; g.add(body);
  const neck = new THREE.Mesh(new THREE.CylinderGeometry(neckR, neckR, neckH, 32, 1, true), mat);
  neck.position.y = h + neckH / 2; g.add(neck);
  const floor = new THREE.Mesh(new THREE.CylinderGeometry(r, r, t, 40), mat);
  floor.position.y = t / 2; g.add(floor);
  const f = createFill({ radiusBottom: r, radiusTop: neckR, height: h - t, level: o.level ?? 0.4, color: o.liquidColor });
  f.mesh.position.y = t; g.add(f.mesh);
  g.fill = f;
  return g;
}

/** Graduated cylinder with a foot.  100 mL: r=0.014, h=0.19. */
export function createGraduatedCylinder(o: { radius?: number; height?: number; level?: number; liquidColor?: number } = {}): Glassware {
  const r = o.radius ?? 0.014, h = o.height ?? 0.19, t = 0.0012;
  const g = glassGroup();
  const mat = GLASS();
  const wall = new THREE.Mesh(new THREE.CylinderGeometry(r, r, h, 28, 1, true), mat);
  wall.position.y = h / 2; g.add(wall);
  const base = new THREE.Mesh(new THREE.CylinderGeometry(r * 2.1, r * 2.1, t * 2, 28), mat);
  base.position.y = t; g.add(base);
  // graduation ticks so the judge can read it as a measuring cylinder
  const tickMat = new THREE.MeshStandardMaterial({ color: 0x3b4a55, roughness: 0.9 });
  for (let i = 1; i <= 9; i++) {
    const tick = new THREE.Mesh(new THREE.BoxGeometry(r * 0.9, 0.0004, 0.0006), tickMat);
    tick.position.set(r * 0.45, t + (h - t) * i / 10, r * 0.97);
    g.add(tick);
  }
  const f = createFill({ radiusBottom: r, height: h - t * 2, level: o.level ?? 0.45, color: o.liquidColor });
  f.mesh.position.y = t * 2; g.add(f.mesh);
  g.fill = f;
  return g;
}

/** Petri dish: shallow floor + rim, optionally with medium.  r=0.045, h=0.012. */
export function createPetriDish(o: { radius?: number; height?: number; level?: number; liquidColor?: number } = {}): Glassware {
  const r = o.radius ?? 0.045, h = o.height ?? 0.012, t = 0.0009;
  const g = glassGroup();
  const mat = GLASS();
  const floor = new THREE.Mesh(new THREE.CylinderGeometry(r, r, t, 48), mat);
  floor.position.y = t / 2; g.add(floor);
  const rim = new THREE.Mesh(new THREE.CylinderGeometry(r, r, h, 48, 1, true), mat);
  rim.position.y = h / 2; g.add(rim);
  const f = createFill({ radiusBottom: r * 0.97, height: h - t, level: o.level ?? 0.6, color: o.liquidColor });
  f.mesh.position.y = t; g.add(f.mesh);
  g.fill = f;
  return g;
}

/** Round-bottom flask: spherical bulb + straight neck. 250 mL: r=0.043, neck 0.035. */
export function createRoundFlask(o: { radius?: number; neck?: number; level?: number; liquidColor?: number } = {}): Glassware {
  const r = o.radius ?? 0.043, neckH = o.neck ?? 0.035, neckR = r * 0.30;
  const g = glassGroup();
  const mat = GLASS();
  const bulb = new THREE.Mesh(new THREE.SphereGeometry(r, 40, 28), mat);
  bulb.position.y = r; g.add(bulb);
  const neck = new THREE.Mesh(new THREE.CylinderGeometry(neckR, neckR, neckH, 28, 1, true), mat);
  neck.position.y = r * 2 + neckH / 2; g.add(neck);
  // the liquid inside a sphere: a cylinder clipped by the bulb radius, level measured over the bulb
  const f = createFill({ radiusBottom: r * 0.98, radiusTop: r * 0.55, height: r * 1.9, level: o.level ?? 0.4, color: o.liquidColor });
  f.mesh.position.y = r * 0.05; g.add(f.mesh);
  g.fill = f;
  return g;
}

/** Filter funnel with a long stem, optionally holding folded filter paper. r=0.035, cone 0.045, stem 0.075. */
export function createFunnel(o: { radius?: number; height?: number; stem?: number; paper?: boolean } = {}): Glassware {
  const r = o.radius ?? 0.035, h = o.height ?? 0.045, stemH = o.stem ?? 0.075, stemR = r * 0.16;
  const g = glassGroup();
  const mat = GLASS();
  // origin at the BOTTOM of the stem, like every other builder — a stem below the origin would sink
  // into the bench when the group is placed at bench height
  const stem = new THREE.Mesh(new THREE.CylinderGeometry(stemR, stemR, stemH, 20, 1, true), mat);
  stem.position.y = stemH / 2; g.add(stem);
  const cone = new THREE.Mesh(new THREE.CylinderGeometry(r, stemR, h, 36, 1, true), mat);
  cone.position.y = stemH + h / 2; g.add(cone);
  if (o.paper ?? true) {
    const paperMat = new THREE.MeshStandardMaterial({ color: 0xf3f1e8, roughness: 0.95, side: THREE.DoubleSide });
    const paper = new THREE.Mesh(new THREE.CylinderGeometry(r * 0.93, stemR * 1.4, h * 0.82, 28, 1, true), paperMat);
    paper.position.y = stemH + h / 2 + h * 0.06; g.add(paper);
  }
  // a funnel holds no standing liquid; expose a no-op fill so callers can treat all glassware alike
  const f = createFill({ radiusBottom: stemR, height: stemH, level: 0.0 });
  g.fill = f;
  return g;
}

/* ==================================================================================================
 * v6d additions.
 *
 * The v6c audit found that 58% of losing clips failed by substituting the WRONG container: a test
 * tube became a funnel, a separatory funnel became a round-bottom flask. The caption names these
 * objects explicitly ("glass test tube", "conical glass separatory vessel"), so the fix is not better
 * guessing — it is to give the kit the missing shapes and then require the named one.
 *
 * Demand measured over all 251 training captions:
 *   test tube 133 entities / 98 clips   vial 26 / 23   volumetric flask 7 / 7
 *   separatory 7 / 7                    plain glass tube 73 / 66
 * ================================================================================================== */

/** Test tube: thin straight wall with a rounded bottom and a slight lip. 16x150 mm: r=0.008, h=0.075. */
export function createTestTube(o: { radius?: number; height?: number; level?: number; liquidColor?: number; rim?: boolean } = {}): Glassware {
  const r = o.radius ?? 0.008, h = o.height ?? 0.075, t = 0.0012;
  const g = glassGroup();
  const mat = GLASS();
  const wall = new THREE.Mesh(new THREE.CylinderGeometry(r, r, h - r, 24, 1, true), mat);
  wall.position.y = r + (h - r) / 2; g.add(wall);
  // rounded bottom: half sphere
  const bottom = new THREE.Mesh(new THREE.SphereGeometry(r, 24, 12, 0, Math.PI * 2, Math.PI / 2, Math.PI / 2), mat);
  bottom.position.y = r; g.add(bottom);
  if (o.rim ?? true) {
    const lip = new THREE.Mesh(new THREE.TorusGeometry(r, t, 8, 24), mat);
    lip.rotation.x = Math.PI / 2; lip.position.y = h; g.add(lip);
  }
  const f = createFill({ radiusBottom: r * 0.94, height: h * 0.72, level: o.level ?? 0.4, color: o.liquidColor });
  f.mesh.position.y = r * 0.5; g.add(f.mesh);
  g.fill = f;
  return g;
}

/** Small sample vial with a screw cap. 2 mL: r=0.011, h=0.045. */
export function createVial(o: { radius?: number; height?: number; level?: number; liquidColor?: number; capColor?: number } = {}): Glassware {
  const r = o.radius ?? 0.011, h = o.height ?? 0.045, t = 0.0012, capH = h * 0.22;
  const g = glassGroup();
  const mat = GLASS();
  const wall = new THREE.Mesh(new THREE.CylinderGeometry(r, r, h, 28, 1, true), mat);
  wall.position.y = h / 2; g.add(wall);
  const floor = new THREE.Mesh(new THREE.CylinderGeometry(r, r, t, 28), mat);
  floor.position.y = t / 2; g.add(floor);
  const capMat = new THREE.MeshStandardMaterial({ color: o.capColor ?? 0x2b2b33, roughness: 0.55 });
  const cap = new THREE.Mesh(new THREE.CylinderGeometry(r * 1.12, r * 1.12, capH, 28), capMat);
  cap.position.y = h + capH / 2; g.add(cap);
  const f = createFill({ radiusBottom: r * 0.93, height: h - t, level: o.level ?? 0.55, color: o.liquidColor });
  f.mesh.position.y = t; g.add(f.mesh);
  g.fill = f;
  return g;
}

/** Volumetric flask: flat-bottomed bulb, long thin neck, one graduation ring. 100 mL: r=0.038, neck 0.055. */
export function createVolumetricFlask(o: { radius?: number; neck?: number; level?: number; liquidColor?: number } = {}): Glassware {
  const r = o.radius ?? 0.038, neckH = o.neck ?? 0.055, neckR = r * 0.26, bodyH = r * 1.5, t = 0.0015;
  const g = glassGroup();
  const mat = GLASS();
  const body = new THREE.Mesh(new THREE.SphereGeometry(r, 36, 24), mat);
  body.scale.y = bodyH / (2 * r); body.position.y = bodyH / 2; g.add(body);
  const neck = new THREE.Mesh(new THREE.CylinderGeometry(neckR, neckR, neckH, 28, 1, true), mat);
  neck.position.y = bodyH + neckH / 2; g.add(neck);
  const floor = new THREE.Mesh(new THREE.CylinderGeometry(r * 0.75, r * 0.75, t, 32), mat);
  floor.position.y = t / 2; g.add(floor);
  // single graduation ring — the visual signature of a volumetric flask
  const ringMat = new THREE.MeshStandardMaterial({ color: 0x33404a, roughness: 0.9 });
  const ring = new THREE.Mesh(new THREE.TorusGeometry(neckR * 1.06, 0.0004, 6, 24), ringMat);
  ring.rotation.x = Math.PI / 2; ring.position.y = bodyH + neckH * 0.62; g.add(ring);
  const f = createFill({ radiusBottom: r * 0.72, radiusTop: neckR * 0.95, height: bodyH * 0.8, level: o.level ?? 0.5, color: o.liquidColor });
  f.mesh.position.y = t; g.add(f.mesh);
  g.fill = f;
  return g;
}

/** Separatory / dropping funnel: pear-shaped body, stopcock, long stem. r=0.033, stem 0.075. */
export function createSeparatoryFunnel(o: { radius?: number; height?: number; stem?: number; level?: number; liquidColor?: number } = {}): Glassware {
  const r = o.radius ?? 0.033, h = o.height ?? 0.052, stemH = o.stem ?? 0.075, stemR = r * 0.09;
  const g = glassGroup();
  const mat = GLASS();
  // origin at the bottom of the stem: stem (0..stemH), stopcock at the top of the stem, body above
  const stem = new THREE.Mesh(new THREE.CylinderGeometry(stemR, stemR, stemH, 16, 1, true), mat);
  stem.position.y = stemH / 2; g.add(stem);
  const stopY = stemH + r * 0.10;
  const barrel = new THREE.Mesh(new THREE.CylinderGeometry(r * 0.15, r * 0.15, r * 0.72, 20), mat);
  barrel.rotation.z = Math.PI / 2; barrel.position.y = stopY; g.add(barrel);
  const plug = new THREE.Mesh(new THREE.CylinderGeometry(r * 0.045, r * 0.045, r * 0.46, 12),
                              new THREE.MeshStandardMaterial({ color: 0xd9d9de, roughness: 0.35 }));
  plug.position.set(r * 0.42, stopY, 0); plug.rotation.z = Math.PI / 2; g.add(plug);
  const body = new THREE.Mesh(new THREE.SphereGeometry(r, 32, 20), mat);
  body.scale.y = (h / (2 * r)) * 1.5; body.position.y = stopY + h * 0.62; g.add(body);
  const f = createFill({ radiusBottom: r * 0.28, radiusTop: r * 0.60, height: h * 0.40, level: o.level ?? 0.6, color: o.liquidColor });
  f.mesh.position.y = stopY + h * 0.22; g.add(f.mesh);
  g.fill = f;
  return g;
}

/** Plain glass tube / conduit: thin straight cylinder, no bottom. r=0.004, h=0.12. */
export function createGlassTube(o: { radius?: number; height?: number } = {}): Glassware {
  const r = o.radius ?? 0.004, h = o.height ?? 0.12;
  const g = glassGroup();
  const mat = GLASS();
  const wall = new THREE.Mesh(new THREE.CylinderGeometry(r, r, h, 16, 1, true), mat);
  wall.position.y = h / 2; g.add(wall);
  const f = createFill({ radiusBottom: r * 0.8, height: h, level: 0.0 });
  f.mesh.position.y = 0; g.add(f.mesh);
  g.fill = f;
  return g;
}
