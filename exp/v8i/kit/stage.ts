/** CodeMotion shot space: public points are [px-right, px-down, px-toward-camera].
 *  Object local coordinates and rotations use normal Three.js (x right, y up). */
import * as T from 'three'
import {registerEntity, installLwmState, ENTITY_TYPES} from './kit/lwmKit'
import data from './data.json'

export type P=[number,number,number?]
export const W=data.width,H=data.height,D=data.duration,FPS=data.fps,N=data.frames
export const motion:any=data.tracks
export const vec=(p:P)=>new T.Vector3(p[0],-p[1],p[2]||0)
export const px=(v:T.Vector3):P=>[v.x,-v.y,v.z]
export const scene=new T.Scene()
export const camera=new T.OrthographicCamera(0,W,0,-H,.1,12*W)
camera.position.z=5*W
const renderer=new T.WebGLRenderer({antialias:true,preserveDrawingBuffer:true})
renderer.setSize(W,H);renderer.setPixelRatio(1)
renderer.outputColorSpace=T.SRGBColorSpace
document.body.appendChild(renderer.domElement)
export function backdrop(hex:number){scene.background=new T.Color(hex)}
backdrop(0xdadbd8)
scene.add(new T.HemisphereLight(0xfffaff,0xd1cbd1,1.66))
for(const [x,y,z,s] of [[-.55,1,1.4,1.78],[1,.25,-.4,.8]]){
 const l=new T.DirectionalLight(0xffffff,s);l.position.set(x,y,z);scene.add(l)
}
export function at<TObj extends T.Object3D>(o:TObj,p:P){o.position.copy(vec(p));return o}
export function add<TObj extends T.Object3D>(o:TObj,id:string,p:P=[0,0,0],type='other'){
 scene.add(o);at(o,p);o.name=id
 registerEntity(o,{id,type:(ENTITY_TYPES.includes(type as any)?type:'other') as any,label:type})
 return o
}
export const clamp=(v:number,a:number,b:number)=>Math.max(a,Math.min(v,b))
export const unit=(a:T.Vector3,f=new T.Vector3(1,0,0))=>a.lengthSq()>1e-9?a.normalize():f.clone().normalize()
export function sample(key:string,part:string,t:number,z=0):P|undefined{
 const a=motion[key], frames=a?.[part]
 if(!frames?.length)return
 const u=clamp(t*FPS-a.begin,0,frames.length-1),i=Math.floor(u),j=Math.min(i+1,frames.length-1)
 return [T.MathUtils.lerp(frames[i][0],frames[j][0],u-i),T.MathUtils.lerp(frames[i][1],frames[j][1],u-i),z]
}
export function path(t:number, keys:number[][]):[number,number,number]{
 if(!keys.length)throw Error('empty path')
 if(keys.some((row,i)=>!Array.isArray(row)||!row.every(Number.isFinite)||row[0]<0||row[0]>D+.5||i>0&&row[0]<keys[i-1][0])){
  throw Error('Use increasing seconds in every [time,x,y,z] key, between 0 and '+D.toFixed(3)+'s. Example offending track '+JSON.stringify(keys.slice(0,2)))
 }
 const i=keys.findIndex(row=>row[0]>=t)
 const a=keys[i<0?keys.length-1:Math.max(0,i-1)],b=i<0?a:keys[i]
 const u=a===b?0:clamp((t-a[0])/(b[0]-a[0]),0,1)
 return [1,2,3].map(j=>T.MathUtils.lerp(a[j]??0,b[j]??0,u)) as [number,number,number]
}
export const mat=(color:number,roughness=.58,metalness=0)=>new T.MeshStandardMaterial({color,roughness,metalness})
export function mesh(geometry:T.BufferGeometry,m:number|T.Material){
 return new T.Mesh(geometry,typeof m==='number'?mat(m):m)
}
export function box(w:number,h:number,d:number,m:number|T.Material){return mesh(new T.BoxGeometry(w,h,d),m)}
export function ball(x:number,y:number,z:number,m:number|T.Material){
 const o=mesh(new T.SphereGeometry(1,24,16),m);o.scale.set(x,y,z);return o
}
export function cyl(r:number,h:number,m:number|T.Material,rTop=r){return mesh(new T.CylinderGeometry(rTop,r,h,32),m)}
export function link(o:T.Object3D,a:T.Vector3,b:T.Vector3){
 const d=b.clone().sub(a)
 o.position.copy(a).lerp(b,.5)
 o.scale.y=Math.max(.0001,d.length())
 o.quaternion.setFromUnitVectors(new T.Vector3(0,1,0),unit(d))
 return o
}
export function rod(a:P,b:P,r:number,m:number|T.Material){return link(cyl(r,1,m),vec(a),vec(b))}
export function profile(points:number[][],m:number|T.Material,segments=48){
 return mesh(new T.LatheGeometry(points.map(([r,y])=>new T.Vector2(Math.max(r,.00001),y)),segments),m)
}
export function ring(r:number,minor:number,m:number|T.Material){
 const o=mesh(new T.TorusGeometry(r,minor,8,48),m);o.rotation.x=Math.PI/2;return o
}
export function part<TObj extends T.Object3D>(parent:T.Object3D,o:TObj,x=0,y=0,z=0){
 parent.add(o);o.position.set(x,y,z);return o
}
type Capsule={id:string,kind:string,a:T.Vector3,b:T.Vector3,r:number,owner?:string}
let segments:Capsule[]=[], defects:any[]=[],hands:any={},subjects:any={}
const statics:(()=>void)[]=[]
export function solid(id:string,a:P,b:P,r:number,kind='obstacle'){
 statics.push(()=>segment(id,kind,vec(a),vec(b),r))
}
export function collider(obj:T.Object3D,r:number,h:number,center=0){
 statics.push(()=>{
  if(!obj.visible)return
  obj.updateWorldMatrix(true,false)
  const a=obj.localToWorld(new T.Vector3(0,center-h/2,0))
  const b=obj.localToWorld(new T.Vector3(0,center+h/2,0))
  segment(obj.name,'tool',a,b,r*obj.getWorldScale(new T.Vector3()).x,obj.userData.holder)
 })
}
export function segment(id:string,kind:string,a:T.Vector3,b:T.Vector3,r:number,owner?:string){
 segments.push({id,kind,a:a.clone(),b:b.clone(),r,owner})
}
export function issue(code:string,id:string,value:number,detail=''){
 defects.push({code,id,value:+value.toFixed(3),detail})
}
export function registerHand(id:string,wrist:T.Vector3,palm:T.Vector3,elbow:T.Vector3,angle:number,holder?:string){
 hands[id]={wrist:px(wrist),palm:px(palm),elbow:px(elbow),bend:angle,held:holder||null}
}
export function registerPerson(id:string,points:Record<string,T.Vector3>){
 subjects[id]=Object.fromEntries(Object.entries(points).map(([k,v])=>[k,px(v)]))
}
function distance(a:Capsule,b:Capsule){
 const u=a.b.clone().sub(a.a),v=b.b.clone().sub(b.a),w=a.a.clone().sub(b.a)
 const uu=u.dot(u),vv=v.dot(v),uv=u.dot(v),wu=w.dot(u),wv=w.dot(v),den=uu*vv-uv*uv
 let s=den>1e-9?clamp((uv*wv-wu*vv)/den,0,1):0
 const t=vv>1e-9?clamp((uv*s+wv)/vv,0,1):0
 if(uu>1e-9)s=clamp((uv*t-wu)/uu,0,1)
 return w.addScaledVector(u,s).addScaledVector(v,-t).length()
}
function validate(){
 for(const fn of statics)fn()
 for(let i=0;i<segments.length;i++)for(let j=0;j<i;j++){
  const a=segments[i],b=segments[j]
  if(a.id===b.id||a.owner===b.id||b.owner===a.id)continue
  if(a.kind==='tool'&&b.kind==='tool'||a.kind==='obstacle'&&b.kind==='obstacle')continue
  if([a.kind,b.kind].includes('torso') && (a.owner===b.owner&&a.owner))continue
  if(a.kind==='tool'&&b.kind==='obstacle'||b.kind==='tool'&&a.kind==='obstacle')continue
  const overlap=a.r+b.r-distance(a,b)
  if(overlap>Math.max(1.3,Math.min(a.r,b.r)*.45))
   issue('proxy_overlap',a.id+' / '+b.id,overlap,a.kind+' / '+b.kind)
 }
 for(const o of scene.children){
  if(o.visible&&!o.matrixWorld.elements.every(Number.isFinite))issue('invalid_transform',o.name,1)
 }
}
export function play(animate:(t:number)=>void){
 const w=window as any
 function pose(t:number){
  defects=[];hands={};subjects={};segments=[]
  for(const obj of scene.children)delete obj.userData.holder
  animate(t);scene.updateMatrixWorld(true);camera.updateMatrixWorld(true);camera.updateProjectionMatrix()
 }
 function draw(t:number){pose(t);renderer.render(scene,camera)}
 w.__MOTION__=(t:number)=>{
  pose(t);validate()
  const objects:any={}
  for(const o of scene.children)if(o.name&&o.visible&&o.userData.lwmEntity){
   let meshes=0,triangles=0
   o.traverseVisible((m:any)=>{if(m.isMesh){meshes++;triangles+=(m.geometry.index?.count??m.geometry.attributes.position.count)/3}})
   objects[o.name]={p:px(o.position),q:o.quaternion.toArray(),type:o.userData.lwmEntity.label,meshes,triangles}
  }
  return {defects,hands,subjects,objects,frame:Math.round(t*FPS),segments:segments.length}
 }
 w.__MEDIA2THREEJS_DURATION__=D
 w.__RENDER_AT__=draw
 installLwmState({scene,camera:camera as any,renderer,renderAt:draw,duration:D,holding:()=>Object.fromEntries(Object.entries(hands).map(([id,h]:any)=>[id,h.held]))})
 draw(0);w.__IMG2THREEJS_READY__=true
}
