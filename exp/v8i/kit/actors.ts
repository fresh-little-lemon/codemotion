/** Human motion in screen-aligned 3D. All poses depend only on t. */
import * as T from 'three'
import { createLabHand, type Side, type GripName, type Glove, type Sleeve } from './kit/labHand'
import { add, at, ball, box, clamp, cyl, FPS, H, issue, link, mat, mesh, motion, P, part, profile,
         px, registerHand, registerPerson, sample, segment, unit, vec, W } from './stage'
import head from './head.json'

const right=new T.Vector3(1,0,0),up=new T.Vector3(0,1,0),front=new T.Vector3(0,0,1)
const vec3=(v:T.Vector3)=>v.toArray() as [number,number,number]
const coat=0xedece9,skin=0xcd9070
function ortho(normal:T.Vector3,guide:T.Vector3){
 const d=guide.clone().addScaledVector(normal,-normal.dot(guide))
 if(d.lengthSq()>1e-8)return d.normalize()
 const fallback=Math.abs(normal.y)<.8?up:front
 return unit(fallback.clone().addScaledVector(normal,-normal.dot(fallback)))
}
function aim(direction:T.Vector3,wanted:T.Vector3,maxAngle:number){
 const a=direction.angleTo(wanted)
 if(a<=maxAngle)return wanted.clone()
 return direction.clone().multiplyScalar(Math.cos(maxAngle)).addScaledVector(ortho(direction,wanted),Math.sin(maxAngle))
}
function asPoint(v:T.Vector3|P){return v instanceof T.Vector3?v.clone():vec(v)}
function between(a:T.Vector3,b:T.Vector3,l1:number,l2:number,pole:T.Vector3){
 const d=b.clone().sub(a)
 const length=clamp(d.length(),Math.abs(l1-l2)+.001,l1+l2-.001)
 const ray=unit(d)
 const u=(length*length+l1*l1-l2*l2)/(2*length)
 return a.clone().addScaledVector(ray,u).addScaledVector(ortho(ray,pole),Math.sqrt(Math.max(0,l1*l1-u*u)))
}
function wrap(v:number){return Math.round(v*1e3)/1e3}
const contactCache=new Map<string,{geometry:T.BufferGeometry,center:T.Vector3,residual:number,changed:number}>()

/** Fit the shaft to the actual skinned surface, not just the fingertips.
 * Search in the grasp cross-section; gently displace only remaining contact vertices.
 * The original skinned asset remains untouched and is used for all unheld poses. */
function fitGrip(hand:ReturnType<typeof createLabHand>,side:Side,scale:number,r:number,kind:GripName){
 const key=[side,wrap(r*1000),kind].join('/')
 const saved=contactCache.get(key)
 if(saved)return saved
 const pivot=hand.root.userData.labHandPivot as T.Group
 const src=pivot.children[0] as T.SkinnedMesh
 const v=new T.Vector3(),positions=new Float32Array(src.geometry.attributes.position.count*3)
 const inv=pivot.matrixWorld.clone().invert().multiply(src.matrixWorld)
 const guide=hand.point('grip').applyMatrix4(pivot.matrixWorld.clone().invert())
 const points:T.Vector3[]=[]
 for(let i=0;i<positions.length/3;i++)points.push(src.getVertexPosition(i,v).applyMatrix4(inv).clone())
 const center=guide.clone();let best=Infinity
 for(let iy=-13;iy<=9;iy+=2)for(let iz=-16;iz<=6;iz+=2){
  const y=guide.y+iy/1000,z=guide.z+iz/1000
  let cost=(iy*iy+iz*iz)*.0004
  let near=0
  for(const a of points){
   const d=Math.hypot(a.y-y,a.z-z)-r
   if(d<0)cost+=d*d*1e4
   if(d<.0017&&d>-.002)near++
  }
  cost-=.0005*Math.min(near,42)
  if(cost<best){best=cost;center.set(guide.x,y,z)}
 }
 let changed=0,residual=0
 const margin=.0008
 for(let i=0;i<points.length;i++){
  const a=points[i],y=a.y-center.y,z=a.z-center.z,d=Math.hypot(y,z)
  if(d<r+margin){
   // Limit deformation: a large violation goes to inspection, not a distorted hand.
   const move=Math.min(.010,r+margin-d)
   if(d>.00001){ a.y+=move*y/d;a.z+=move*z/d }
   changed++
   residual=Math.max(residual,r-Math.hypot(a.y-center.y,a.z-center.z))
  }
  a.toArray(positions,i*3)
 }
 const geometry=new T.BufferGeometry()
 geometry.setAttribute('position',new T.BufferAttribute(positions,3));geometry.setIndex(src.geometry.index)
 geometry.computeVertexNormals()
 const result={geometry,center,residual,changed}
 contactCache.set(key,result)
 return result
}

type ArmOptions={side?:Side,glove?:Glove,sleeve?:Sleeve,color?:number,skin?:number,palm?:number,
  track?:string,entry?:P,body?:ReturnType<typeof person>,reach?:number}
type GripOptions={at?:P,from?:P,dir?:P,normal?:P,axis?:P,tool?:T.Object3D,grip?:GripName,
  radius?:number,offset?:number,roll?:number,twist?:number,amount?:number,visible?:boolean,
  z?:number,anchor?:'wrist'|'palm'|'grip'|'pinch'|'index_tip'}
export function hand(id:string,o:ArmOptions={}){
 const side=o.side??'right',sideSign=side==='right'?-1:1
 const track=o.track||'', body=o.body
 const size=o.palm??(body?body.width*.24:motion[track]?.size||W*.095)
 const s=size/.089
 const raw=createLabHand({side,glove:o.glove||'none',sleeve:o.sleeve||'labcoat',scale:s,
  sleeveColor:o.color??body?.color,skinColor:o.skin??skin})
 add(raw.root,id,[0,0,0],'hand')
 const pivot=raw.root.userData.labHandPivot as T.Group,src=pivot.children[0] as T.SkinnedMesh
 const shaped=new T.Mesh(src.geometry,src.material);shaped.visible=false;shaped.frustumCulled=false;pivot.add(shaped)
 const m=mat(o.sleeve==='none'?o.skin??skin:o.color??body?.color??coat)
 const elbowCover=part(raw.root,ball(.043*s,.043*s,.043*s,m))
 const gloveMat=src.material as T.Material
 const cuff=part(raw.root,ball(.027*s,.026*s,.027*s,gloveMat))
 const shoulderCover=part(raw.root,ball(.048*s,.05*s,.048*s,m))
 const upperBare=part(raw.root,cyl(.033*s,1,m,.046*s))
 const reach=(o.reach&&o.reach>size*3)?o.reach:body?body.width*1.53:.57*s
 function pose(t:number,g:GripOptions={}){
  const z=g.z??(body?body.joints[side].z+.24*s:0)
  const obs=sample(track,'palm',t,z)
  const tgt=g.at??(body?px(body.joints[side==='right'?'rw':'lw']):obs)
  if(!tgt&&g.visible!==false)throw Error(id+' needs at:[x,y,z] or a body/track')
  raw.root.visible=g.visible!==false
  if(!raw.root.visible){return}
  const target=vec(tgt!);if(tgt![2]===undefined)target.z=z
  const anchor=g.anchor??(g.tool?'grip':body&&!g.at?'wrist':'palm')
  const sh=body?body.joints[side]:undefined
  const from=g.from??(o.entry&&Array.isArray(o.entry[0])?undefined:o.entry)
  const prev=sample(track,'wrist',t,z)
  const fallback=sideSign<0?new T.Vector3(-.9,.25,-.35):new T.Vector3(.9,.25,-.35)
  const base=sh|| (from?vec(from):prev?vec(prev):target.clone().addScaledVector(fallback,.35*s))
  const fwd=unit(target.clone().sub(base),fallback.clone().negate())
  const axis=g.axis?unit(vec(g.axis)):undefined
  const first=g.dir?unit(vec(g.dir),fwd):fwd
  if(g.tool&&!g.dir&&Math.abs(first.z)<.3)unit(first.addScaledVector(front,.48))
  let dir=axis?ortho(axis,first):first
  let palm=g.normal?ortho(dir,vec(g.normal)):ortho(dir,new T.Vector3(0,-.58,-.9))
  if(axis){
   const normal=unit(dir.clone().cross(axis)).negate()
   if(normal.dot(palm)<0)normal.negate()
   palm=normal
  }
  const grip=g.grip??(g.tool?'cylinder':'relaxed')
  const rad=clamp((g.radius??size*.13)/s,.002,.058)
  const angle=g.twist||0
  const make=(direction:T.Vector3,normal:T.Vector3,elbow?:T.Vector3,wrist?:T.Vector3)=>{
   const at=wrist??target
   raw.setPose({at:vec3(at),anchor:wrist?'wrist':anchor,
    fingers:vec3(direction),palm:vec3(normal),grip,radius:rad,amount:clamp(g.amount??1,0,1),wristTwist:angle,
    elbow:elbow?vec3(elbow):undefined,shoulder:sh?vec3(sh):undefined})
   raw.root.updateMatrixWorld(true)
  }
  src.visible=true;shaped.visible=false
  make(dir,palm)
  const fit=anchor==='grip' && (grip==='cylinder'||grip==='hook') && (g.amount??1)===1
             ?fitGrip(raw,side,s,rad,grip):null
  let local=fit?.center??raw.point(anchor).applyMatrix4(pivot.matrixWorld.clone().invert())
  const wristAt=()=>target.clone().sub(local.clone().multiplyScalar(s).applyQuaternion(pivot.quaternion))
  let wrist=wristAt()
  const pole=body?body.joints[side==='right'?'re':'le'].clone().sub(base):new T.Vector3(sideSign,-.7,-.45)
  const l1=.512*reach,l2=reach-l1
  let elbow=new T.Vector3()
  for(let iter=0;iter<3;iter++){
   if(sh){
    // Single-view depth is least constrained. Keep observed XY and solve for
    // the feasible z interval before shortening the visible motion.
    const dz=wrist.z-sh.z,xy=Math.hypot(wrist.x-sh.x,wrist.y-sh.y)
    const depth=Math.sqrt(Math.max(0,(reach*.996)**2-xy*xy))
    if(Math.abs(dz)>depth&&xy<reach) wrist.z=sh.z+Math.sign(dz)*depth
    const dist=sh.distanceTo(wrist)
    if(dist>reach*.998 || dist<reach*.235){
     if(iter===0 && Math.abs(dist-clamp(dist,reach*.235,reach*.998))>.12*reach)
       issue('reach_clipped',id,dist/reach,'shift the shoulder or adjust depth')
     wrist=sh.clone().addScaledVector(unit(wrist.clone().sub(sh),fwd),clamp(dist,reach*.235,reach*.998))
    }
    const elbowHint=unit(pole.clone(),new T.Vector3(sideSign,-1,-.2)).addScaledVector(new T.Vector3(sideSign,-.45,-.48),.7)
    elbow=between(sh,wrist,l1,l2,elbowHint)
   }else{
    const e=from?vec(from):prev?vec(prev):base.clone()
    const towards=from?unit(e.sub(wrist),fwd.clone().negate()):fwd.clone().negate()
    elbow=wrist.clone().addScaledVector(towards,Math.max(l2,from?Math.min(l2*1.25,vec(from).distanceTo(wrist)):0))
   }
   const arm=unit(wrist.clone().sub(elbow),dir)
   const angle=dir.angleTo(arm)
   if(angle<1.0||iter===2)break
   // Preserve tool axis where compatible with the wrist cone.
   const candidate=axis?ortho(axis,arm):arm
   dir=aim(arm,candidate,.90)
   if(axis&&Math.abs(dir.dot(axis))<.02){
    const n=unit(dir.clone().cross(axis)).negate()
    palm=n.dot(palm)<0?n.negate():n
   }else palm=ortho(dir,palm)
   make(dir,palm)
   wrist=wristAt()
  }
  let arm=unit(wrist.clone().sub(elbow),dir)
  if(dir.angleTo(arm)>1.08){dir=aim(arm,dir,1.04);palm=ortho(dir,palm)}
  make(dir,palm,elbow,wrist)
  if(fit){
   src.visible=false;shaped.geometry=fit.geometry;shaped.visible=true
   if(fit.residual>.0015)issue('shaft_depth_mm',id,fit.residual*1000)
  }
  const actual=local.clone().applyMatrix4(pivot.matrixWorld)
  const gap=Math.hypot(actual.x-target.x,actual.y-target.y)
  if(gap>size*.25)issue('contact_shift',id,gap,'grasp target outside reach')
  if(g.tool){
   const tool=g.tool
   const along=anchor==='pinch'?front:right
   const shaft=along.clone().applyQuaternion(pivot.quaternion)
   if(axis&&shaft.dot(axis)<0)shaft.negate()
   if(axis&&Math.abs(axis.dot(shaft))<.94)issue('shaft_angle',id,axis.angleTo(shaft)*180/Math.PI)
   const ref=ortho(shaft,front.clone().applyQuaternion(pivot.quaternion))
   const q=new T.Quaternion().setFromRotationMatrix(new T.Matrix4().makeBasis(
    new T.Vector3().crossVectors(shaft,ref),shaft,ref))
   q.multiply(new T.Quaternion().setFromAxisAngle(up,g.roll??0))
   const origin=actual.clone().addScaledVector(shaft,-(g.offset??0)*tool.scale.y)
   if(tool.parent){
    tool.parent.updateWorldMatrix(true,false)
    tool.position.copy(tool.parent.worldToLocal(origin))
    tool.quaternion.copy(tool.parent.getWorldQuaternion(new T.Quaternion()).invert().multiply(q))
   }else{tool.position.copy(origin);tool.quaternion.copy(q)}
   tool.userData.holder=id
  }
  elbowCover.position.copy(elbow)
  cuff.position.copy(wrist).addScaledVector(arm,-.006*s)
  cuff.scale.set(.026*s,.024*s,.026*s)
  shoulderCover.visible=!!sh
  upperBare.visible=!!sh&&o.sleeve==='none'
  if(sh){shoulderCover.position.copy(sh);if(upperBare.visible)link(upperBare,elbow,sh)}
  const palmCenter=raw.point('palm')
  registerHand(id,wrist,palmCenter,elbow,dir.angleTo(arm)*180/Math.PI,g.tool?.name)
  segment(id,'palm',wrist,palmCenter,s*.023,body?.id)
  for(const key of ['index_tip','thumb_tip','middle_tip'] as const){
   const tip=raw.point(key)
   segment(id,'finger',tip,tip,s*.0075,body?.id)
  }
  segment(id,'forearm',wrist,elbow,s*.028,body?.id)
  if(sh)segment(id,'upper_arm',elbow,sh,s*.035,body?.id)
  return px(actual)
 }
 return {root:raw.root,pose,point:(k:any)=>px(raw.point(k)),size}
}

type BodyOptions={track?:string,width?:number,color?:number,skin?:number,hair?:number,pants?:number,
  mask?:boolean,glasses?:boolean,head?:boolean,legs?:boolean,buttons?:boolean,floor?:number}
type Pose={at?:P,z?:number,lean?:number,tilt?:number,yaw?:number,look?:number,
  visible?:boolean,lf?:P,rf?:P,headTilt?:number,headYaw?:number}
function headMesh(c:number,hair:number,mask:boolean,glasses:boolean){
 const group=new T.Group()
 const g=new T.BufferGeometry()
 g.setAttribute('position',new T.Float32BufferAttribute(head.v,3));g.setIndex(head.f);g.computeVertexNormals()
 const face=part(group,mesh(g,c));face.scale.setScalar(.245)
 const dark=mat(hair,.85)
 const hairCap=mesh(new T.SphereGeometry(1,32,18,0,Math.PI*2,0,1.18),dark)
 hairCap.scale.set(.093,.114,.111);part(group,hairCap,0,.026,-.011)
 const back=part(group,ball(.089,.097,.058,dark),0,.006,-.057)
 for(const side of [-1,1]){
  part(group,ball(.010,.005,.006,0x403633),.029*side,.016,.061)
  part(group,ball(.019,.0035,.006,dark),.03*side,.03,.064)
  if(glasses){
   const r=mesh(new T.TorusGeometry(.026,.0024,7,26),0x333841);r.scale.y=.74
   part(group,r,.032*side,.015,.086)
   part(group,box(.003,.004,.092,0x42454c),.064*side,.018,.044)
  }
 }
 if(glasses)part(group,box(.016,.004,.004,0x333841),0,.018,.086)
 if(mask){
  part(group,ball(.069,.05,.035,0xdde9ed),0,-.043,.066)
  for(const s of [-1,1]){
   const band=part(group,cyl(.0025,1,0xe4f1f5))
   link(band,new T.Vector3(.056*s,-.038,.074),new T.Vector3(.074*s,.005,-.013))
  }
 }
 return group
}
export function person(id:string,o:BodyOptions={}){
 const tr=o.track??''
 const reference=motion[tr]
 const legHeight=reference?.lf&&reference?.rf&&reference?.ls&&reference?.rs?
   reference.lf.map((v:P,i:number)=>.5*(v[1]+reference.rf[i][1]-reference.ls[i][1]-reference.rs[i][1])).sort((a:number,b:number)=>a-b):[]
 const lowerScale=legHeight.length?legHeight[Math.floor(.8*legHeight.length)]/3.49:0
 const width=o.legs?Math.max(o.width??reference?.size??0,lowerScale||0)||.18*W:o.width??reference?.size??.23*W
 const s=width/.39,color=o.color??coat
 const root=add(new T.Group(),id,[0,0,0],'body'),pivot=part(root,new T.Group())
 const m=mat(color,.82)
 const bottom=o.legs?-.55:-.91
 const torso=part(pivot,profile([[0,bottom],[.196,bottom],[.176,-.46],[.154,-.27],[.17,-.16],[.185,-.04],[.16,.013],[.104,.026],[.06,.039],[.004,.031]],m))
 torso.scale.z=.63
 const neck=part(pivot,cyl(.052,.156,o.skin??skin,.049),0,.071,.002)
 const skull=part(pivot,headMesh(o.skin??skin,o.hair??0x322a27,!!o.mask,!!o.glasses),0,.19,.02)
 skull.visible=o.head!==false
 neck.visible=skull.visible
 for(const sign of [-1,1]){
  const ep=part(pivot,ball(.071,.061,.076,m),sign*.145,-.029,0)
  const fold=part(pivot,box(.045,.161,.012,color),sign*.037,-.053,.108)
  fold.rotation.z=-sign*.40
  const collar=part(pivot,box(.067,.033,.018,color),sign*.053,.017,.086)
  collar.rotation.z=-sign*.34
 }
 if(o.buttons!==false){
  part(pivot,box(.003,.53,.009,0xb8babb),0,-.34,.111)
  for(let i=0;i<5;i++)part(pivot,ball(.005,.005,.004,0xd2d5d5),.013,-.12-.097*i,.115)
  part(pivot,box(.078,.085,.007,color),.097,-.14,.094).rotation.y=.29
 }
 pivot.scale.setScalar(s)
 const legColor=mat(o.pants??0x344052)
 const legs=[-1,1].map(sign=>({sign,thigh:part(root,cyl(.068*s,1,legColor,.086*s)),
       calf:part(root,cyl(.042*s,1,legColor,.066*s)),knee:part(root,ball(.068*s,.064*s,.068*s,legColor)),
       shoe:part(root,ball(.056*s,.046*s,.132*s,0x292833))}))
 const joints:Record<string,T.Vector3>={}
 function pose(t:number,a:Pose={}){
  root.visible=a.visible!==false
  const z=a.z??a.at?.[2]??-width
  const get=(k:string,dz:number)=>sample(tr,k,t,z+dz*s)
  const r=get('rs',0),l=get('ls',0),n=get('nose',.12)
  const center=a.at?vec(a.at):r&&l?vec(r).lerp(vec(l),.5):new T.Vector3(W*.5,-H*.32,z)
  if(a.at&&a.at[2]===undefined)center.z=z
  const bound=o.legs?.08:.22
  const tilt=a.tilt??(r&&l?clamp(Math.atan2(r[1]-l[1],Math.abs(l[0]-r[0])),-bound,bound):0)
  const yaw=a.yaw??(r&&l&&l[0]<r[0]?Math.PI:0)
  const floor=o.floor
  if(o.legs&&floor!==undefined){
   const expected=(.514+.86+.075)*s
   center.y=clamp(center.y,-floor+expected*.935,-floor+expected*.993)
  }
  pivot.position.copy(center);pivot.rotation.set(a.lean??.08,yaw,tilt,'YXZ')
  const dx=n?(n[0]-center.x)/width:0
  const dy=n?(n[1]+center.y)/width:0
  skull.rotation.set(a.headTilt??a.look??clamp(.20+dy*.20,.04,.54),a.headYaw??clamp(dx*.73,-.63,.63),0,'YXZ')
  pivot.updateWorldMatrix(true,true)
  joints.nose=skull.localToWorld(new T.Vector3(0,0,.087))
  joints.left=pivot.localToWorld(new T.Vector3(.19,-.019,0))
  joints.right=pivot.localToWorld(new T.Vector3(-.19,-.019,0))
  for(const leg of legs){
   const sign=leg.sign,key=sign>0?'l':'r'
   const sh=joints[sign>0?'left':'right']
   const wr=get(key+'w',.32),el=get(key+'e',.045)
   joints[key+'w']=wr?vec(wr):sh.clone().add(new T.Vector3(-sign*.065,-.47,.18).multiplyScalar(s))
   joints[key+'e']=el?vec(el):sh.clone().add(new T.Vector3(sign*.068,-.255,.02).multiplyScalar(s))
   const show=!!o.legs
   leg.thigh.visible=leg.calf.visible=leg.shoe.visible=leg.knee.visible=show
   if(show){
    const hip=pivot.localToWorld(new T.Vector3(sign*.101,-.514,0))
    const goal=(key==='l'?a.lf:a.rf)??get(key+'f',.06)
    const to=goal?vec(goal):hip.clone().add(new T.Vector3(sign*.034,-.864,.01).multiplyScalar(s).applyAxisAngle(up,yaw))
    if(floor!==undefined){
     to.y=-floor+.078*s
     to.z=hip.z+clamp(to.z-hip.z,-.16*s,.16*s)
    }
    const d=to.clone().sub(hip),reach=clamp(d.length(),.287*s,.879*s)
    if(Math.abs(reach-d.length())>.092*s)issue('leg_reach',id,Math.abs(reach-d.length()))
    const foot=hip.clone().addScaledVector(unit(d,up.clone().negate()),reach)
    const knee=between(hip,foot,.452*s,.432*s,new T.Vector3(.08*sign,0,1).applyQuaternion(pivot.quaternion))
    link(leg.thigh,hip,knee);link(leg.calf,knee,foot);leg.knee.position.copy(knee)
    leg.shoe.position.copy(foot).add(new T.Vector3(0,-.032,.048).multiplyScalar(s).applyQuaternion(pivot.quaternion))
    leg.shoe.rotation.y=yaw
    if(floor!==undefined&&Math.abs(foot.y+floor-.078*s)>.026*s)
       issue('foot_clearance',id+'_'+key,Math.abs(foot.y+floor-.078*s),'distance to support in px')
    joints[key+'f']=foot;joints[key+'k']=knee
    segment(id,'leg',hip,knee,.061*s);segment(id,'calf',knee,foot,.041*s)
   }
  }
  segment(id,'torso',center,pivot.localToWorld(new T.Vector3(0,-.54,0)),.096*s)
  registerPerson(id,joints)
 }
 pose(0)
 return {id,root,width,color,joints,pose}
}
