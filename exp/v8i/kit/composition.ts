/** A compact, inspectable shot description. Converting pose estimates to a scene is deterministic. */
import {T,W,H,scene,play,FPS,backdrop,held,operator,contact,stand,platform,tap,clampRing,
        line,block,vessel,add,at,ball,cyl,rod,mat,ring,hand,part,fall,value,path,clamp,px,vec,link} from './studio'
import { registerEntity } from './kit/lwmKit'
import { issue, sample, motion } from './stage'
const n=(x:any,f:number)=>Number.isFinite(+x)?+x:f
const col=(x:any,alt:number)=>typeof x==='string'&&/^(?:#|0x)?[\da-f]{6}$/i.test(x)?
 parseInt(x.replace(/^(?:#|0x)/,''),16):typeof x==='number'?x:alt
function pos(x:any,t:number){
 if(Array.isArray(x))return value(t,x)
 throw Error('Expected [x,y,z] or [[seconds,x,y,z],...] instead of '+JSON.stringify(x)?.slice(0,110))
}
function number(x:any,t:number,d=0):number{
 if(Array.isArray(x)&&Array.isArray(x[0]))return path(t,x)[0]
 return n(x,d)
}
const seen=(o:any,t:number)=>!o.show||(t>=o.show[0]&&t<=o.show[1])
const isPath=(x:any)=>Array.isArray(x)&&Array.isArray(x[0])
const kinds=['beaker','flask','round','vial','tube','testTube','cylinder','funnel','filter','pipette','dropper','bottle','dish']
function style(row:any){
 const a={...row}
 for(const k of ['liquid','cap','bulb','skin','hair','color','pants','sleeveColor'])if(a[k]!=null)a[k]=col(a[k],0xbbbec1)
 return a
}
function personOptions(o:any){
 const tr=motion[o.track]
 const measured=tr?.size
 const width=o.width??measured??W*.2
 const z=o.z??(!isPath(o.at)?o.at?.[2]:undefined)??-width
 return {...style(o),width,center:o.center??o.at,z,legs:!!o.legs}
}

export function compose(spec:any){
 backdrop(col(spec.background,0xdbdad5))
 const tasks:((t:number)=>void)[]=[], holders:((t:number)=>void)[]=[], refs:any={},taps:any={}
 const lit=new T.DirectionalLight(0xffffff,.38);lit.position.set(-.7,.4,-.85);scene.add(lit)
 const steelMat=mat(0xbfc5cd,.29,.37)
 const rows=(Array.isArray(spec)?spec:(spec.objects??[])).map((x:any)=>({...x}))
 const clean=(o:any,i:number)=>String(o.id??'part_'+i).replace(/[^a-z0-9_]/gi,'_').toLowerCase().replace(/^([^a-z])/,'s_$1')
 // A held part already named by an operator must NOT create a second sleeve.
 const roles=rows.filter((q:any)=>['person','operator'].includes(q.kind||q.type))
 for(const tool of rows.filter((q:any)=>q.kind==='held')){
  const owner=roles.find((a:any)=>a.left?.tool===tool.id||a.right?.tool===tool.id||a.id===tool.actor) ??
    (roles.length===1 && !roles[0][tool.side] && !tool.independent ? roles[0] : null)
  if(!owner)continue
  const side=owner.left?.tool===tool.id?'left':owner.right?.tool===tool.id?'right':tool.side||'right'
  const r=tool.r??tool.radius??6
  const length=tool.length??vec(pos(tool.base,0)).distanceTo(vec(pos(tool.tip,0)))
  const hold=tool.hold??.68
  owner[side]={...owner[side],tool:tool.id,radius:r,offset:hold*length,grip:'cylinder',shaft:tool}
  // Preserve a private copy of the kinematic intent before converting to an accessory.
  owner[side].shaft={base:tool.base,tip:tool.tip,hold}
  tool.kind=tool.shape??'testTube';tool.h=length;tool.at=pos(tool.base,0)
 }
 for(const [i,source]of rows.entries()){
  const o=style(source), k=o.kind??o.type,id=clean(o,i)
  if(refs[id])throw Error('Duplicate ID '+id)
  const color=col(o.color,0xa2a7ae),r=o.r??o.radius??7,h=o.h??o.height??80
  const m=mat(color,o.rough??.47,o.metal??0)
  if(o.alpha!=null){m.opacity=o.alpha;m.transparent=true;m.depthWrite=false;m.side=T.DoubleSide}
  const center=o.at??o.center??o.p??[0,0,0],p=pos(center,0)
  if(k==='box'||k==='block'){
   const size=o.size??[o.w,h,o.d??4]
   // Never let a wide wall or the front face of an excessively deep tabletop cover the cast.
   if(size[0]>.78*W&&size[1]>.44*H&&!isPath(center)&&o.foreground!==true)
    p[2]=Math.min(p[2]||0,-W-size[2]*.5)
   if(size[0]>.65*W&&size[2]>.20*W&&size[1]<.3*H)
    p[2]=Math.min(p[2]||0,-size[2]*.5-20)
  }
  let g:any, own=false
  if(k==='held'){
    if(!o.base||!o.tip||!o.entry)throw Error(id+' held requires base, tip, entry')
   const grip=held(id,{...o,kind:o.shape??'testTube',r,length:o.length??vec(pos(o.base,0)).distanceTo(vec(pos(o.tip,0))),
          hold:o.hold??.7,palm:o.palm??W*.103,side:o.side??(pos(o.entry,0)[0]<W/2?'right':'left'),level:number(o.level,0)})
    g=grip.tool;tasks.push(grip);own=true
  }else if(k==='operator'||k==='person'){
    const person=operator(id,personOptions(o));g=person.body.root;own=true
    holders.push(t=>{
     const opt=(side:string)=>{
      const b=o[side]
      if(b===false)return {visible:false}
      if(!b)return {}
      if(Array.isArray(b))return {at:pos(b,t)}
      const a={...b,visible:seen(b,t)}
      if(b.tool){a.tool=refs[clean({id:b.tool},0)];if(!a.tool)throw Error(id+' unknown held object '+b.tool)}
      for(const key of ['at','dir','axis','normal'])if(b[key])a[key]=pos(b[key],t)
      if(b.shaft){
       const s=vec(pos(b.shaft.base,t)),e=vec(pos(b.shaft.tip,t))
       a.at=px(s.clone().lerp(e,b.shaft.hold));a.axis=px(e.sub(s).normalize())
      }
      if(b.twist!=null)a.twist=number(b.twist,t)
      return a
     }
     person.pose(t,{body:{visible:seen(o,t),lean:number(o.lean,t,.1),headTilt:number(o.headTilt,t,.22),
                yaw:number(o.yaw,t,0),headYaw:number(o.headYaw,t,0),lf:o.lf?pos(o.lf,t):undefined,rf:o.rf?pos(o.rf,t):undefined},left:opt('left'),right:opt('right')})
    })
  }else if(k==='wheel'){
   g=add(new T.Group(),id,p)
   const rim=part(g,ring(r,o.t??Math.max(2,r*.105),m))
   part(g,cyl(r*.108,r*.35,steelMat),0,0,0)
   for(let j=0;j<(o.spokes??10);j++){
    const a=j*2*Math.PI/(o.spokes??10)
    link(part(g,cyl(Math.max(.65,r*.018),1,steelMat)),new T.Vector3(),
         new T.Vector3(r*Math.cos(a),0,r*Math.sin(a)))
   }
   const shaft=part(g,cyl(r*.048,r*1.45,steelMat))
  }else if(k==='tap'){
   const sp=tap(id,p,o.scale??1,color===0xa2a7ae?0xecd338:color)
   g=sp.root
   tasks.push(t=>{taps[id]=sp.turn(number(o.angle,t))})
  }else if(k==='contact'){
   const c=contact(id,{...o,target:o.target??[0,0,0],side:o.side??'right',
      palm:o.palm??W*.11,entry:o.entry,approach:o.approach??o.entry,enter:o.enter??0,grasp:o.grasp??.5,
      release:o.release??999,leave:o.leave??1000})
   holders.push(t=>{const key=clean({id:o.tap},0);if(o.tap&&!taps[key])throw Error('Unknown tap '+o.tap)
    c(t,taps[key],number(o.twist,t))})
   continue
  }else if(k==='hand'){
   const actor=hand(id,{...o,side:o.side??'right'})
   holders.push(t=>actor.pose(t,{...o,at:o.at?pos(o.at,t):undefined,tool:o.tool?refs[clean({id:o.tool},0)]:undefined,
          from:o.entry?pos(o.entry,t):undefined,dir:o.dir?pos(o.dir,t):undefined,axis:o.axis?pos(o.axis,t):undefined,twist:number(o.twist,t),
          normal:o.normal?pos(o.normal,t):[0,0,-1],visible:seen(o,t)}))
   continue
  }else if(k==='stand'){
   const standObj=stand(id,p,h,o.w??o.width)
   for(const a of o.clamps??[])standObj.clampAt(a[0],a[1],a[2])
   g=standObj
  }else if(k==='clamp') g=clampRing(id,p,r,o.pole)
  else if(k==='platform') g=platform(id,p,o.w,h,o.d??o.w*.4,color)
  else if(k==='rod'||k==='line'){
   const a=o.a??o.points?.[0],b=o.b??o.points?.[1]
   if(k==='line'&&o.points.length>2)g=line(id,o.points,r,m)
   else{
    g=add(rod(pos(a,0),pos(b,0),r,m),id)
    tasks.push(t=>link(g,vec(pos(a,t)),vec(pos(b,t))))
   }
   own=true
  }else if(k==='ring')g=add(ring(r,o.t??2,m),id,p)
  else if(k==='ball')g=add(ball(o.size?.[0]??r,o.size?.[1]??r,o.size?.[2]??r,m),id,p)
  else if(k==='box'||k==='block')g=block(id,p,o.size??[o.w,h,o.d??4],m)
  else if(k==='cyl')g=add(cyl(r,h,m,o.top??r),id,p)
  else if(k==='drop'){
   g=add(ball(r,1.34*r,r,m),id,p,'liquid');own=true
   const times=o.times??[o.start??0]
   tasks.push(t=>{
    g.visible=false
    for(const start of times){
     const f=fall(t,start,pos(o.from,start),pos(o.to,start),o.g??2.5*H)
     if(f.visible){at(g,f.p);g.visible=true;break}
    }
   })
  }else if(k==='stream'){
   const segments=22
   const curve=Array.from({length:segments},(_,i)=>add(cyl(r,1,m),id+'_'+i))
   const events=o.windows??[o.show??[0,1e9]]
   tasks.push(t=>{
    let active=events.find((x:number[])=>t>=x[0]&&t<x[1]+1)
    if(!active){for(const e of curve)e.visible=false;return}
    const [t0,t1]=active
    const start=pos(o.from,t),end=pos(o.to,t),g=n(o.g,H*3)
    const dur=Math.sqrt(2*Math.max(1,end[1]-start[1])/g)
    for(let i=0;i<segments;i++){
     const u=Math.max(i/segments,(t-t1)/dur),v=Math.min((i+1)/segments,(t-t0)/dur)
     const point=(s:number)=>{
       const p=pos(o.from,Math.max(t0,t-s*dur)),q=pos(o.to,t)
       return vec(p).lerp(vec(q),s).setY(-(p[1]+(q[1]-p[1])*s*s))
     }
     curve[i].visible=v>u&&seen({...o,show:null},t)
     if(v>u)link(curve[i],point(u),point(v))
    }
   });continue
  }else if(k==='pendulum'){
   const theta=n(o.angle,.45), arm=n(o.length,150)
   const pivot=vec(pos(o.pivot??p,0)),direction=new T.Vector3()
   const bob=add(ball(r,r,r,m),id),cord=add(cyl(o.t??1,1,0x5f6466),id+'_cord')
   tasks.push(t=>{
    const a=isPath(o.angle)?number(o.angle,t):theta*Math.cos(Math.max(0,t-(o.start??0))*Math.sqrt(n(o.g,H*2.5)/arm)+n(o.phase,0))
    direction.set(arm*Math.sin(a),-arm*Math.cos(a),0).add(pivot)
    link(cord,pivot,direction);bob.position.copy(direction)
   });continue
  }else if(kinds.includes(k))g=vessel(id,k as any,p,r,h,{...o,level:number(o.level,0)})
  else throw Error(id+': unknown kind '+k)
  refs[id]=g
  if(!own&&isPath(center))tasks.push(t=>at(g,pos(center,t)))
  if(!own&&o.rot)tasks.push(t=>g.rotation.set(...pos(o.rot,t),'XYZ'))
  if(!own&&o.show)tasks.push(t=>{g.visible=seen(o,t)})
  if(g.level&&isPath(o.level))tasks.push(t=>g.level(number(o.level,t)))
 }
 play(t=>{for(const update of tasks)update(t);for(const attach of holders)attach(t)})
 return refs
}
