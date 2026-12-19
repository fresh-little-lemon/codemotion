/** Editable glass surfaces, fittings and common bench equipment. Dimensions in scene units. */
import * as T from 'three'
import { add, at, ball, box, clamp, collider, cyl, issue, link, mat, mesh, P, part,
    profile, px, ring, solid, vec } from './stage'

export const steel=mat(0xaab4be,.26,.48)
export const rubber=mat(0x423b39,.93)
export const dark=mat(0x29354b,.53,.32)
function translucent(c:number,alpha:number){
 return new T.MeshStandardMaterial({color:c,transparent:true,opacity:alpha,depthWrite:false,
   side:T.DoubleSide,roughness:.21,metalness:.06})
}
const clear=translucent(0xb7dae3,.195),lip=translucent(0xe0f1f9,.66)
const shade=translucent(0x537982,.56)
const enamel=mat(0xe4e8e5,.37)
type Vessel='beaker'|'flask'|'round'|'vial'|'tube'|'testTube'|'cylinder'|'funnel'|'filter'|'pipette'|'dropper'|'bottle'|'dish'
type Options={level?:number,liquid?:number,opacity?:number,ticks?:boolean,cap?:number,bulb?:number,
  radius?:number,sidearm?:boolean,contact?:boolean}
const types:Record<Vessel,string>={beaker:'beaker',flask:'erlenmeyer_flask',round:'round_bottom_flask',
 vial:'vial',tube:'glass_tube',testTube:'test_tube',cylinder:'graduated_cylinder',funnel:'funnel',
 filter:'buchner_funnel',pipette:'pipette',dropper:'dropper',bottle:'reagent_bottle',dish:'petri_dish'}
export function vessel(id:string,kind:Vessel,p:P,r:number,h:number,o:Options={}){
 const g=add(new T.Group(),id,p,types[kind])
 const isStem=['pipette','dropper','funnel','filter'].includes(kind)
 const rr=o.radius??(kind==='flask'||kind==='round'?.29:kind==='bottle'?.57:1)*r
 const pipe=kind==='tube',lit=kind==='filter',hasBase=!pipe&&!isStem
 const tube=(kind==='pipette'||kind==='dropper')
 const t=Math.max(.28,Math.min(r*.066,h*.022))
 const slices:Record<string,number[][]>={
  flask:[[r*.9,0],[r,.035*h],[r,.085*h],[rr*1.07,.657*h],[rr,.732*h],[rr,h]],
  round:[[.05*r,0],...Array.from({length:18},(_,i)=>{const a=-1.51+i*2.775/17;return [r*Math.cos(a),.357*h*(1+Math.sin(a))]}),[rr,.736*h],[rr,h]],
  vial:[[.92*r,0],[r,.02*h],[r,.85*h],[r*.86,.91*h],[r*.86,h]],
  bottle:[[.93*r,0],[r,.04*h],[r,.74*h],[.95*r,.78*h],[rr,.85*h],[rr,h]],
  funnel:[[.075*r,0],[.075*r,.42*h],[r,h]],
  filter:[[.11*r,0],[.11*r,.4*h],[.865*r,.57*h],[r,.61*h],[r,h]],
  testTube:Array.from({length:9},(_,i)=>[r*Math.sin(i*Math.PI/16),r*(1-Math.cos(i*Math.PI/16))]).concat([[r,h]]),
  dropper:[[.085*r,0],[.12*r,.14*h],[r*.36,.19*h],[r*.36,.68*h]],
  pipette:[[.25*r,0],[r,.12*h],[r,.41*h],[r*1.7,.46*h],[r*1.7,.59*h],[r,.65*h],[r,h]]
 }
 const pts=slices[kind]??[[r,0],[r,h]]
 const neck=pts[pts.length-1]
 const shell=part(g,profile(pts,lit?enamel:clear))
 shell.material.side=T.DoubleSide
 const accent=(y:number,rad:number)=>{
  part(g,ring(rad,t,lip),0,y,0)
  part(g,ring(Math.max(t,rad-t),.51*t,shade),0,y-.9*t,0)
 }
 accent(neck[1],neck[0]);if(kind!=='testTube')accent(0,pts[0][0])
 if(hasBase)part(g,cyl(pts[0][0],t,lip),0,t*.52)
 if(kind==='cylinder')part(g,cyl(1.47*r,t*2,clear),0,t)
 if(kind==='flask'||kind==='round')accent(.735*h,rr)
 if(o.sidearm){
  const arm=part(g,cyl(.115*r,1,clear))
  link(arm,new T.Vector3(rr,.8*h,0),new T.Vector3(1.23*r,.92*h,0))
  part(g,ring(.117*r,t*.64,lip),1.21*r,.92*h).rotation.z=1.2
 }
 if(kind==='dropper') {
  const c=o.bulb??0xb74539
  part(g,cyl(.71*r,.044*h,c),0,h*.688)
  part(g,ball(r,.156*h,r,c),0,.84*h)
  for(let i=0;i<3;i++)part(g,ring(.68*r,.075*r,c),0,(.69+i*.015)*h)
 }
 if(o.cap!==undefined){
  part(g,cyl(neck[0]*1.09,.11*h,o.cap),0,.98*h)
  for(let i=0;i<18;i++){
   const a=i*Math.PI/9;part(g,cyl(.045*neck[0],.09*h,o.cap),1.08*neck[0]*Math.cos(a),.98*h,1.08*neck[0]*Math.sin(a))
  }
 }
 if(o.ticks??['beaker','cylinder','pipette'].includes(kind)){
  const steps=kind==='cylinder'?21:11
  for(let i=0;i<steps;i++){
   const len=i%5===0?.48:.23
   const tick=part(g,box(len*r,t*.7,t*.68,lip),-.39*r+len*r/2,(.145+.72*i/steps)*h,r*.948)
   tick.rotation.y=-.27
  }
 }
 if(kind==='beaker'){
  const pour=part(g,mesh(new T.TorusGeometry(r*.17,t,8,16,Math.PI),lip),r,h,0)
  pour.rotation.set(Math.PI/2,0,-Math.PI/2)
 }
 const fillMat=translucent(o.liquid??0x9fbfcd,o.opacity??.71)
 let fill:T.Mesh|undefined,top:T.Mesh|undefined,last=-1
 function level(value:number){
  const a=clamp(value,0,1)
  if(a===last)return
  last=a
  if(!a){if(fill)fill.visible=false;if(top)top.visible=false;return}
  const y=a*neck[1]*.986
  const j=Math.max(1,pts.findIndex(x=>x[1]>=y))
  const a0=pts[j-1],a1=pts[j]
  const radius=(a0[0]+(a1[0]-a0[0])*(y-a0[1])/Math.max(.001,a1[1]-a0[1]))*.958
  const floor=hasBase?t:0
  const outline=[[0,floor],...pts.filter(z=>z[1]<y).map(z=>[z[0]*.958,Math.max(floor,z[1])]),[radius,y]]
  const geo=new T.LatheGeometry(outline.map(v=>new T.Vector2(v[0],v[1])),40)
  if(!fill)fill=part(g,mesh(geo,fillMat))
  else {fill.geometry.dispose();fill.geometry=geo}
  if(!top)top=part(g,cyl(1,t*.65,translucent(o.liquid??0xb5d5e4,.84)))
  top.scale.set(radius,1,radius);top.position.y=y;fill.visible=top.visible=y>floor
 }
 if(o.contact!==false)collider(g,tube?r*.36:kind==='flask'?.66*r:r,h,h/2)
 level(o.level??0)
 return Object.assign(g,{level,fluid:fillMat,mouth:()=>px(g.localToWorld(new T.Vector3(0,neck[1],0)))})
}
export function hose(id:string,points:P[],r:number,color=0x995237){
 function geo(ps:P[]){
  return new T.TubeGeometry(new T.CatmullRomCurve3(ps.map(vec),false,'centripetal'),Math.max(18,ps.length*6),r,14,false)
 }
 const m=add(mesh(geo(points),color),id,[0,0,0],'other')
 return Object.assign(m,{bend(ps:P[]){m.geometry.dispose();m.geometry=geo(ps)}})
}
export function stand(id:string,p:P,height:number,width=height*.44){
 const g=add(new T.Group(),id,p,'iron_stand')
 const r=.012*height
 part(g,box(width,.05*height,.7*width,dark),0,.025*height)
 part(g,cyl(r,height,steel),0,height*.5)
 part(g,cyl(2.05*r,.071*height,rubber),0,height*.077)
 solid(id,[p[0],p[1],p[2]??0],[p[0],p[1]-height,p[2]??0],r)
 function clampAt(y:number,dx:number,rad:number){
  const bar=part(g,cyl(.81*r,Math.abs(dx),steel),dx/2,y);bar.rotation.z=Math.PI/2
  part(g,box(4*r,4.5*r,4*r,dark),0,y)
  const screw=part(g,cyl(.85*r,r*8,steel),0,y,3*r);screw.rotation.x=Math.PI/2
  part(g,box(4.9*r,r,1.6*r,rubber),0,y,6.8*r)
  const holder=part(g,ring(rad,r*.75,steel),dx,y)
  for(const s of [-1,1])part(g,box(1.36*r,2*r,3.2*r,rubber),dx+s*rad,y)
  return holder
 }
 return Object.assign(g,{clampAt})
}
export function platform(id:string,p:P,w:number,h:number,d:number,color=0x314362){
 const g=add(new T.Group(),id,p,'hot_plate')
 for(const a of [-1,1])for(const b of [-1,1])part(g,cyl(.022*w,.11*h,rubber),a*.4*w,.055*h,b*.37*d)
 part(g,box(w,h*.76,d,color),0,.47*h)
 part(g,box(.96*w,.12*h,.97*d,steel),0,h*.94)
 for(const s of [-1,1]){
  part(g,cyl(.18*h,.068*w,rubber),s*.32*w,.48*h,d*.51).rotation.x=Math.PI/2
  part(g,box(.035*h,.14*h,.011*w,0xe6e6df),s*.32*w,.56*h,d*.51+.036*w)
 }
 part(g,box(.245*w,.33*h,.021*w,0x213136),0,.48*h,d*.51)
 part(g,ball(.045*h,.045*h,.045*h,0x84c294),.16*w,.5*h,d*.51)
 return g
}
export function fall(t:number,start:number,src:P,dst:P,g=980){
 const dt=t-start,dy=dst[1]-src[1]
 if(dy<=0||g<=0)throw Error('fall needs a lower destination and positive gravity')
 const frac=clamp(dt/Math.sqrt(2*dy/g),0,1)
 const p=vec(src).lerp(vec(dst),frac);p.y=-src[1]-dy*frac*frac
 return {p:px(p),u:frac,visible:dt>=0&&frac<1}
}
