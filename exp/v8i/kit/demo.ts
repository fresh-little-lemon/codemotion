import {play,backdrop,add,at,box,rod,part,ball,W,H,D} from './stage'
import {person,hand} from './actors'
import {vessel,stand,platform} from './lab'
backdrop(0xb3c3cf)
const chemist=person('chemist',{at:undefined,width:174,head:true,mask:true,glasses:true,legs:true} as any)
const left=hand('left',{side:'left',body:chemist,glove:'purple'})
const right=hand('right',{side:'right',body:chemist,glove:'purple'})
const glass=vessel('device','flask',[234,416,60],49,136,{level:.38,liquid:0x96c8c4,sidearm:true})
const pipette=vessel('pipette','dropper',[0,0,0],11,106,{level:.35,liquid:0xee8672})
const holder=stand('holder',[640,415,8],231);holder.clampAt(145,-70,25)
const vial=vessel('sample','testTube',[570,332,8],21,124,{level:.48,liquid:0xe99c57})
const heat=platform('heat',[234,454,36],199,38,44)
add(box(W,H*.09,450,0xbea695),'bench',[W/2,477,0],'bench')
play(t=>{
 chemist.pose(t,{at:[411,131,-165],headTilt:.42,yaw:-.15})
 right.pose(t,{at:[256+16*Math.cos(t),221+9*Math.sin(t),34],tool:pipette,radius:5,offset:69,axis:[0,-1,0],dir:[-1,0,.2]})
 left.pose(t,{at:[550,298,-48],dir:[-.2,1,1],grip:'relaxed'})
})
