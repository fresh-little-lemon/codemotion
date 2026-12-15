/**
 * lwm-kit: the scene contract LWM's whitebox checks read.
 *
 *   import { registerEntity, installLwmState } from './lwmKit';
 *   registerEntity(beakerGroup, { id: 'beaker_1', type: 'beaker' });          // every physical object, once
 *   registerEntity(rightHand.root, { id: 'hand_right', type: 'hand' });       // lab-hand roots too
 *   installLwmState({ scene, camera, renderer, renderAt: (t) => drawAt(t), duration: DURATION,
 *                     state: (t) => ({ beaker_1: { liquidLevel: level(t), color: '#f5e98a' } }) });
 *
 * installLwmState defines
 *   window.__LWM_STATE__(t)  -> { t, camera, entities: [...], hands: [...] }   (poses the scene at t first)
 *   window.__RENDER_ID__(t)  -> renders an ID image: each entity in its own flat colour, background black,
 *                              and returns { id: [r, g, b] } so a checker can read masks from the canvas.
 * Neither changes what __RENDER_AT__ draws.
 */
import * as THREE from 'three';
import { ENTITY_CATEGORY, ENTITY_TYPES, type EntityType } from './entityTypes';

export interface EntityInfo { id: string; type: EntityType; label?: string }
export { ENTITY_TYPES, type EntityType };
export type EntityState = Record<string, number | string | boolean | null>;

interface Registered { object: THREE.Object3D; info: EntityInfo }
const REGISTRY = new Map<string, Registered>();

export function registerEntity(object: THREE.Object3D, info: EntityInfo): THREE.Object3D {
  if (!ENTITY_TYPES.includes(info.type)) throw new Error(`lwm-kit: unknown entity type '${info.type}' (see entityTypes.ts)`);
  if (!/^[a-z][a-z0-9_]*$/.test(info.id)) throw new Error(`lwm-kit: entity id '${info.id}' must be snake_case like beaker_1`);
  if (REGISTRY.has(info.id) && REGISTRY.get(info.id)!.object !== object) throw new Error(`lwm-kit: duplicate entity id '${info.id}'`);
  object.userData.lwmEntity = info;
  REGISTRY.set(info.id, { object, info });
  return object;
}

export function registeredEntities(): EntityInfo[] {
  return [...REGISTRY.values()].map((r) => r.info);
}

/** Stable distinct colour per entity index (golden-ratio hue walk), never black. */
function idColour(i: number): [number, number, number] {
  const c = new THREE.Color().setHSL((i * 0.6180339887) % 1, 0.9, i % 2 ? 0.45 : 0.6);
  return [Math.round(c.r * 255), Math.round(c.g * 255), Math.round(c.b * 255)];
}

function effectivelyVisible(o: THREE.Object3D): boolean {
  for (let p: THREE.Object3D | null = o; p; p = p.parent) if (!p.visible) return false;
  return true;
}

function bbox2d(o: THREE.Object3D, camera: THREE.Camera): [number, number, number, number] | null {
  const box = new THREE.Box3().setFromObject(o, true);
  if (box.isEmpty()) return null;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity, any = false;
  const v = new THREE.Vector3();
  for (let k = 0; k < 8; k++) {
    v.set(k & 1 ? box.max.x : box.min.x, k & 2 ? box.max.y : box.min.y, k & 4 ? box.max.z : box.min.z).project(camera);
    if (v.z < -1 || v.z > 1) continue;
    any = true;
    x0 = Math.min(x0, v.x); x1 = Math.max(x1, v.x); y0 = Math.min(y0, v.y); y1 = Math.max(y1, v.y);
  }
  if (!any) return null;
  const c = (a: number) => Math.min(1, Math.max(0, a));
  // normalised image coords, origin top-left: [x0, y0, x1, y1]
  const box2 = [c((x0 + 1) / 2), c((1 - y1) / 2), c((x1 + 1) / 2), c((1 - y0) / 2)] as [number, number, number, number];
  return box2[2] > box2[0] && box2[3] > box2[1] ? box2 : null;
}

export interface LwmStateOptions {
  scene: THREE.Scene;
  camera: THREE.PerspectiveCamera;
  renderer: THREE.WebGLRenderer;
  /** The scene's own pose+render function (the body of __RENDER_AT__). */
  renderAt: (t: number) => void;
  duration: number;
  /** Optional per-entity state at time t (liquid level 0..1, colour, precipitate, bubbles, open/closed ...). */
  state?: (t: number) => Record<string, EntityState>;
  /** Which entity each hand holds at time t, if any: { hand_right: 'beaker_1' }. */
  holding?: (t: number) => Record<string, string | null>;
}

export function installLwmState(o: LwmStateOptions): void {
  const w = window as unknown as Record<string, unknown>;
  const ids = () => [...REGISTRY.keys()].sort();

  w.__LWM_STATE__ = (t: number) => {
    o.renderAt(t);
    o.camera.updateMatrixWorld(true);
    const st = o.state ? o.state(t) : {};
    const hold = o.holding ? o.holding(t) : {};
    const entities = ids().map((id) => {
      const { object, info } = REGISTRY.get(id)!;
      object.updateMatrixWorld(true);
      const p = new THREE.Vector3();
      // a lab hand's root group stays at the origin; report the posed wrist instead
      const tracked = (object.userData.labHandPivot as THREE.Object3D | undefined) ?? object;
      tracked.updateMatrixWorld(true); tracked.getWorldPosition(p);
      const vis = effectivelyVisible(object);
      return { id, type: info.type, category: ENTITY_CATEGORY[info.type], label: info.label ?? null, visible: vis, position: p.toArray(), bbox2d: vis ? bbox2d(object, o.camera) : null,
               state: st[id] ?? {}, holding: info.type === 'hand' ? (hold[id] ?? null) : undefined,
               heldBy: (object.userData.heldBy as string | undefined) ?? null, handRoot: object.name || null };
    });
    return {
      t, duration: o.duration,
      camera: { position: o.camera.position.toArray(), quaternion: o.camera.quaternion.toArray(), fov: o.camera.fov,
                aspect: o.camera.aspect },
      entities,
    };
  };

  w.__RENDER_ID__ = (t: number) => {
    o.renderAt(t);
    const palette: Record<string, [number, number, number]> = {};
    const saved: Array<[THREE.Mesh, THREE.Material | THREE.Material[]]> = [];
    const bg = o.scene.background, fog = o.scene.fog;
    const flat = new Map<string, THREE.MeshBasicMaterial>();
    ids().forEach((id, i) => {
      palette[id] = idColour(i);
      flat.set(id, new THREE.MeshBasicMaterial({ color: new THREE.Color(...palette[id].map((x) => x / 255) as [number, number, number]),
                                                  side: THREE.DoubleSide }));
    });
    const black = new THREE.MeshBasicMaterial({ color: 0x000000, side: THREE.DoubleSide });
    const hiddenLights: THREE.Object3D[] = [];
    o.scene.traverse((obj) => {
      if ((obj as THREE.Light).isLight && obj.visible) { hiddenLights.push(obj); obj.visible = false; }
      const m = obj as THREE.Mesh;
      if (!m.isMesh && !(obj as THREE.Points).isPoints && !(obj as THREE.Line).isLine) return;
      let owner: string | null = null;
      for (let p: THREE.Object3D | null = obj; p; p = p.parent) if (p.userData.lwmEntity) { owner = p.userData.lwmEntity.id; break; }
      saved.push([m, m.material]);
      m.material = owner ? flat.get(owner)! : black;      // unregistered geometry renders black (= background)
    });
    o.scene.background = new THREE.Color(0x000000);
    o.scene.fog = null;
    const tm = o.renderer.toneMapping, cs = o.renderer.outputColorSpace;
    o.renderer.toneMapping = THREE.NoToneMapping;
    o.renderer.outputColorSpace = THREE.LinearSRGBColorSpace;
    o.renderer.setRenderTarget(null);
    o.renderer.render(o.scene, o.camera);
    for (const [m, mat] of saved) m.material = mat;
    for (const l of hiddenLights) l.visible = true;
    o.scene.background = bg; o.scene.fog = fog;
    o.renderer.toneMapping = tm; o.renderer.outputColorSpace = cs;
    for (const f of flat.values()) f.dispose();
    black.dispose();
    return palette;
  };
  w.__LWM_KIT__ = { version: '20261120', entities: () => registeredEntities() };
}
