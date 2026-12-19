import {play,add,box,backdrop,W,H,D} from './stage'
import {hand} from './actors'
import {vessel} from './lab'
backdrop(0xede8f1)
const a=hand('a',{palm:188,side:'right',entry:[-246,42,-20]})
const b=hand('b',{palm:164,side:'left',entry:[1110,-230,-2]})
const tube=vessel('t1','tube',[0,0],21,521)
const tube2=vessel('t2','tube',[0,0],20,502)
play(t=>{
 const u=t/D
 a.pose(t,{tool:tube,radius:21,at:[304,204-125*u,3],dir:[.72,.72,.98],axis:[.68,-.72,0],normal:[.1,.15,-1],offset:266})
 b.pose(t,{tool:tube2,radius:20,at:[675,154-100*u,-7],dir:[-.17,1,1.1],axis:[-1,-.26+u*.24,0],normal:[.1,.1,-1],offset:344})
})
