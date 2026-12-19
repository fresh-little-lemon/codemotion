/** Author in one screen coordinate system. Editable, native Three.js output. */
import * as T from 'three'
import {hand,person} from './actors'
import {add,at,backdrop,ball,box,clamp,cyl,D,FPS,H,issue,link,mat,mesh,part,path,play,px,ring,rod,scene,
        segment,solid,unit,vec,W, type P} from './stage'
import {vessel,hose,stand,platform,dark,rubber,steel,fall} from './lab'
export {T,hand,person,add,at,backdrop,ball,box,clamp,cyl,D,FPS,H,issue,link,mat,mesh,part,path,play,px,ring,rod,scene,
        segment,solid,unit,vec,W,vessel,hose,stand,platform,dark,rubber,steel,fall}
export {camera,sample,motion} from './stage'

type Keys=number[][]
type Track=P|Keys
export const value=(t:number,p:Track):P=>Array.isArray(p[0])?path(t,p as Keys):p as P
export function line(id:string,points:P[],r:number,color:number|T.Material){
 const m=mesh(new T.TubeGeometry(new T.CatmullRomCurve3(points.map(vec)),48,r,14),color)
 return add(m,id)
}
export function block(id:string,xyz:P,size:[number,number,number],color:number|T.Material){
 return add(box(...size,color),id,xyz)
}
const clear=new T.MeshStandardMaterial({color:0xb6dbe9,roughness:.14,metalness:.15,transparent:true,opacity:.39,side:T.DoubleSide,depthWrite:false})
function unitAxis(a:P,b:P){return unit(vec(b).sub(vec(a)))}
function join(a:P,b:P,h:number){return px(vec(a).lerp(vec(b),h))}
type Arm={side:'left'|'right',palm:number,entry?:P,glove?:any,sleeve?:any,color?:number,skin?:number,
          body?:ReturnType<typeof person>,back?:boolean}

/** Grip specified by base and tip rather than an independent wrist animation.
 * The shaft defines a transported grasp frame. Hand and device share one rigid transform. */
export function held(id:string,o:Arm&{kind?:any,r:number,length:number,base:Track,tip:Track,hold:number,
  level?:number,liquid?:number,bulb?:number,tool?:T.Object3D,show?:[number,number],normal?:P,depth?:number,
  approach?:P,ticks?:boolean,cap?:number}){
 const tool=o.tool??vessel(id,o.kind??'testTube',[0,0,0],o.r,o.length,
   {level:o.level,liquid:o.liquid,ticks:o.ticks,bulb:o.bulb,cap:o.cap})
 const gripper=hand(id+'_hand',o)
 const s=o.side==='right'?-1:1
 const update=(t:number)=>{
  const show=!o.show||t>=o.show[0]&&t<=o.show[1]
  tool.visible=show
  if(!show){gripper.pose(t,{visible:false});return}
  const base=value(t,o.base),tip=value(t,o.tip)
  const axis=unitAxis(base,tip),grasp=join(base,tip,o.hold)
  const source=o.entry?value(t,o.entry):(o.body?px(o.body.joints[o.side]):[s<0?-.25*W:1.25*W,grasp[1]-.52*o.palm,-o.palm] as P)
  const approach=o.approach?vec(o.approach):vec(grasp).sub(vec(source))
  approach.z=0
  const perp=new T.Vector3(-axis.y,axis.x,0)
  if(perp.dot(approach)<0)perp.negate()
  unit(perp)
  // A visible dorsum needs foreshortening, not a full fist viewed edge on.
  const toward=(o.depth??.87)*(o.back===false?-1:1)
  const reach=unit(perp.setZ(toward))
  const full=vec(base).distanceTo(vec(tip))
  const ratio=full/o.length
  if(Math.abs(ratio-1)>.18)issue('shaft_span',id,Math.abs(ratio-1),'projection / physical length')
  const pivot=px(vec(base).addScaledVector(axis,full*o.hold))
  gripper.pose(t,{at:pivot,from:source,tool,radius:o.r,offset:o.length*o.hold,axis:px(axis),
   grip:'cylinder',normal:o.normal??[0,0,o.back===false?1:-1],dir:px(reach)})
  const actual=tool.localToWorld(new T.Vector3(0,o.length,0))
  if(actual.distanceTo(vec(tip))>Math.max(2.5*o.r,o.palm*.38))issue('tip_shift',id,actual.distanceTo(vec(tip)),'check hold or reach')
 }
 return Object.assign(update,{hand:gripper,tool})
}
/** One connected stopcock, including both sidetubes and the handle.
 * At contact the fingers follow the moving HANDLE, not the centre of the valve. */
export function tap(id:string,p:P,k=1,color=0xefd450){
 const root=add(new T.Group(),id,p,'burette');root.scale.setScalar(k)
 const hub=part(root,cyl(11,57,clear));hub.rotation.z=Math.PI/2
 part(root,cyl(7,40,clear),0,27)
 part(root,cyl(6.3,141,clear),0,-76)
 part(root,cyl(7,61,clear),-29,-72).rotation.z=Math.PI/2
 for(const x of [-20,17])part(root,ring(11.4,1.45,steel),x,0).rotation.z=Math.PI/2
 part(root,cyl(13,10,color),31,0).rotation.z=Math.PI/2
 const control=part(root,new T.Group(),-25,0,0)
 part(control,box(23,15,14,clear),-8)
 part(control,cyl(5,29,clear),-3)
 part(control,box(13,13,11,0xe8eef0),-16)
 function turn(a:number){
  control.rotation.x=a
  root.updateMatrixWorld(true)
  return px(control.localToWorld(new T.Vector3(-11,0,6)))
 }
 return {root,turn}
}

export function operator(id:string,o:{track?:string,width?:number,z?:number,color?:number,hair?:number,
 skin?:number,mask?:boolean,glasses?:boolean,legs?:boolean,head?:boolean,glove?:any,sleeve?:any,sleeveColor?:number,
 center?:Track,yaw?:number,lean?:number,headTilt?:number}){
 const body=person(id,o)
 const limb=(side:'left'|'right')=>hand(id+'_'+side,{side,body,glove:o.glove,sleeve:o.sleeve,skin:o.skin,color:o.sleeveColor})
 const left=limb('left'),right=limb('right')
 function pose(t:number,a:any={}){
  const z=a.z??o.z??-body.width
  body.pose(t,{at:o.center?value(t,o.center):undefined,yaw:o.yaw,lean:o.lean,headTilt:o.headTilt,...a.body,z})
  for(const [side,arm]of [['left',left],['right',right]]as const){
   const g=a[side]||{}
   const opt=Array.isArray(g)?{at:g}:g
   const target=opt.at?value(t,opt.at):px(body.joints[side==='left'?'lw':'rw'])
   if(target[2]==null)target[2]=z+body.width*.70
   const dir=unit(vec(target).sub(body.joints[side]))
   arm.pose(t,{dir:px(dir),grip:'relaxed',...opt,anchor:opt.anchor??(opt.tool?'grip':'wrist'),at:target,visible:a.body?.visible===false?false:opt.visible})
  }
 }
 return {body,left,right,pose}
}
export function joint(id:string,a:P,b:P,r:number,color=0x77848b){
 const obj=add(rod(a,b,r,color),id)
 return (x:P,y:P)=>link(obj,vec(x),vec(y))
}
export function fixed(id:string,center:P,dim:P,color:number){
 return block(id,center,[dim[0],dim[1],dim[2]??4],color)
}
export function contact(id:string,o:Arm&{target:Track,approach:Track,enter:number,grasp:number,release:number,leave:number,
                                        normal?:P,dir?:P,grip?:any}){
 const actor=hand(id,o)
 return (t:number,tip?:P,twist=0)=>{
  const show=t>=o.enter&&t<=o.leave
  if(!show){actor.pose(t,{visible:false});return}
  const d=clamp(Math.min((t-o.enter)/Math.max(.001,o.grasp-o.enter),(o.leave-t)/Math.max(.001,o.leave-o.release)),0,1)
  const a=value(t,o.approach),b=tip??value(t,o.target)
  const entry=o.entry?value(t,o.entry):a
  const between=Math.hypot(a[0]-b[0],a[1]-b[1])
  const origin=between<1.5*o.palm?entry:a
  const point=join(origin,b,d*d*(3-2*d))
  const v=unit(vec(b).sub(vec(entry)))
  actor.pose(t,{at:point,from:entry,dir:o.dir??px(v),normal:o.normal??[0,0,-1],grip:o.grip??'pinch',twist,anchor:'pinch',amount:clamp(.4+d*.60,.4,1)})
 }
}
export function clampRing(id:string,c:P,r:number,pole:P){
 const g=add(new T.Group(),id,c,'clamp')
 const delta=vec(pole).sub(vec(c))
 part(g,ring(r,Math.max(2,r*.083),steel))
 link(part(g,cyl(.092*r,1,steel)),unit(delta.clone()).multiplyScalar(r),delta)
 part(g,box(.48*r,.59*r,.49*r,dark),...delta.toArray())
 part(g,cyl(.075*r,.94*r,rubber),delta.x,delta.y,delta.z+.32*r).rotation.x=Math.PI/2
 part(g,box(.59*r,.092*r,.12*r,steel),delta.x,delta.y,delta.z+.76*r)
 return g
}
