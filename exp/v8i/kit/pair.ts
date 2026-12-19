import {held,play,backdrop} from './studio'
backdrop(0xd8d6e8)
const a=held('left_tube',{side:'right',palm:182,entry:[-154,64,-140],r:22,length:555,level:.15,
    base:[[0,96,564,0],[4,112,515,0],[5.2,184,463,0],[6.58,391,374,0]],
    tip:[[0,480,155,0],[4,498,115,0],[5.2,520,28,0],[6.58,484,-86,0]],hold:.68,depth:.86})
const b=held('right_tube',{side:'left',palm:162,entry:[896,-221,-176],r:22,length:464,level:.13,
    base:[[0,977,263,-1],[4,963,150,-1],[5.2,766,435,-1],[6.58,565,393,-1]],
    tip:[[0,518,158,-1],[4,527,117,-1],[5.2,524,4,-1],[6.58,551,-57,-1]],hold:.66,depth:.78})
play(t=>{a(t);b(t)})
