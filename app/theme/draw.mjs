// Build-time vector artwork for the Tk interface. Only the PNGs and icons.json are needed to run it.
import {writeFileSync,unlinkSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
process.chdir(fileURLToPath(new URL('.',import.meta.url)));
const shapes={
 search:'M17.5 10.5A7.5 7.5 0 1 1 2.5 10.5A7.5 7.5 0 1 1 17.5 10.5M15.5 16L21 21.5',
 folder:'M2.5 18V6a2 2 0 0 1 2-2h5l2.5 3h7.5a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2z',
 folders:'M3 16V6a2 2 0 0 1 2-2h5l2.5 3H20a1.5 1.5 0 0 1 1.5 1.5v1M3 18l2-6q.4-1.2 1.8-1.2H21q1.5 0 1 1.5L20 19q-.3 1-1.5 1H4.4Q2.7 20 3 18Z',
 file:'M6 2.5h8l5 5V20a1.5 1.5 0 0 1-1.5 1.5H6A1.5 1.5 0 0 1 4.5 20V4A1.5 1.5 0 0 1 6 2.5ZM14 2.5V8h5M8 12h7M8 16h6',
 add:'M5 12h14M12 5v14',
 reload:'M20 5v5h-5M4 19v-5h5M20 10a8.3 8.3 0 0 0-15-3M4 14a8.3 8.3 0 0 0 15 3',
 help:'M21.5 12a9.5 9.5 0 1 1-19 0a9.5 9.5 0 1 1 19 0M9 9.5q0-3 3-3t3 2.7c0 2.3-3 2.3-3 4.7M12 17.2h.01',
 close:'M6 6l12 12M6 18L18 6',
 sliders:'M3 7h3m5 0h10M3 17h10m5 0h3M11 7a2.5 2.5 0 1 1-5 0a2.5 2.5 0 1 1 5 0M18 17a2.5 2.5 0 1 1-5 0a2.5 2.5 0 1 1 5 0',
 down:'M6 9l6 6 6-6', prev:'M15 5l-7 7 7 7', next:'M9 5l7 7-7 7',
 enter:'M20 6v8H4m5-5-5 5 5 5',
 download:'M12 3v12m-5-5 5 5 5-5M3 15v4q0 2 2 2h14q2 0 2-2v-4',
 copy:'M9 10q0-2 2-2h8q2 0 2 2v9q0 2-2 2h-8q-2 0-2-2zM15 5V4q0-1-2-1H5q-2 0-2 2v9q0 2 2 2h1',
 fields:'M3 5q0-2 2-2h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2zM3 9h18M3 15h18M9 3v18',
 code:'M7 6L1.8 12 7 18M17 6l5.2 6-5.2 6M14 4l-4 16',
 spark:'M10 4Q11 12 19 13Q11 14 10 22Q9 14 1 13Q9 12 10 4ZM19 1v6m-3-3h6',
 chip:'M5 7q0-2 2-2h10q2 0 2 2v10q0 2-2 2H7q-2 0-2-2zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3',
 arrow:'M4 12h15m-6-6 6 6-6 6',
 check:'M4 12l5 5L20 6',
 shield:'M12 2l8.4 3v6Q20 18 12 22Q4 18 3.6 11V5zM8 11.6l3 3 5-5',
 db:'M20 6c0 4.7-16 4.7-16 0s16-4.7 16 0v12c0 4.7-16 4.7-16 0V6M4 12c0 4.7 16 4.7 16 0',
 image:'M3 5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 17l5-5 5 5 3-3 5 5M17 8a2 2 0 1 1-4 0a2 2 0 1 1 4 0',
 word:'M2 5l5 14 5-11 5 11 5-14',
 play:'M7 4L20 12 7 20z',
 send:'M3 3l19 9-19 9 3-9zM6 12h8'
};
const tones={ink:'#52617B',blue:'#355FE2',white:'#FFFFFF',pale:'#AAB6CB',iris:'#7653D6',good:'#158660'};
const tile={xml:['#FFF1E4','#D96A17','code'],code:['#E8F0FF','#3866DA','code'],doc:['#EAF1FF','#3C69DE','file'],sheet:['#E0F5EE','#0C9267','fields'],pdf:['#FFEBED','#E4535D','file'],sql:['#F0EAFE','#7157CD','db'],file:['#EEF2F7','#596D87','file'],image:['#F1EAFE','#7956D3','image'],slides:['#FFF0E8','#D86439','play'],folder:['#EAF1FF','#4265DE','folder'],ai:['#F2EDFF','#7954D6','spark']};
const cells=[],index={};
function drawing(d,col,w=1.8){return '<path d="'+d+'" stroke="'+col+'" fill="none" stroke-width="'+w+'" stroke-linecap="round" stroke-linejoin="round"/>'}
function add(key,markup){index[key]=cells.length;cells.push(markup)}
for(const [n,d] of Object.entries(shapes))for(const [k,col] of Object.entries(tones))add(n+'-'+k,drawing(d,col))
for(const [k,[bg,fg,shape]] of Object.entries(tile)){
 add('tile-'+k,'<rect x=".3" y=".3" width="23.4" height="23.4" rx="6" fill="'+bg+'"/><g transform="translate(5,5) scale(.5833)">'+drawing(shapes[shape],fg,2)+'</g>')
}
writeFileSync('icons.json',JSON.stringify(index));
const grid=cells.map((v,i)=>'<g transform="translate('+(i%16)*24+','+Math.floor(i/16)*24+')">'+v+'</g>').join('');
const height=Math.ceil(cells.length/16);
const src='<svg xmlns="http://www.w3.org/2000/svg" width="384" height="'+height*24+'" viewBox="0 0 384 '+height*24+'">'+grid+'</svg>';
function png(f,w,dest){execFileSync('inkscape',[f,'--export-width='+w,'--export-filename='+dest],{stdio:['ignore','ignore','pipe']})}
writeFileSync('atlas.svg',src);
for(const n of [16,18,20,22,24,28,30,32,36,40,44,48,54,60,64,72,80,96])png('atlas.svg',16*n,'icons'+n+'.png')
unlinkSync('atlas.svg')
for(const n of [240,300,360,480,600])png('start.svg',n,'start'+n+'.png')

