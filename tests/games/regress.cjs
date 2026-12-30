// node tests/games/regress.cjs [path to web directory]
// Reads the repository's real game HTML into a mocked DOM. No browser, device,
// network, or copied HTML is used. Console output is also saved as an artifact.
const vm=require('node:vm'), fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const REPO_ROOT=path.resolve(__dirname,'..','..');
const DEFAULT_WEB=path.join(REPO_ROOT,'app','ros_ws','src','gesture_game_web','gesture_game_web','web');
const root=path.resolve(process.argv[2]||DEFAULT_WEB);
const DEFAULT_ARTIFACTS='/userdata/magicbox-tests/games';
const artifactsRoot=path.resolve(process.env.MAGICBOX_TEST_ARTIFACTS||DEFAULT_ARTIFACTS);
function inside(parent,child){const rel=path.relative(parent,child);return rel===''||(!rel.startsWith('..'+path.sep)&&rel!=='..'&&!path.isAbsolute(rel));}
if(inside(REPO_ROOT,artifactsRoot))throw new Error(`MAGICBOX_TEST_ARTIFACTS must be outside repository: ${artifactsRoot}`);
const transcript=[];
const load=file=>{const full=path.join(root,file);if(!fs.existsSync(full))throw new Error(`Missing game HTML asset: ${full}`);return fs.readFileSync(full,'utf8');};
const index=load('index.html');
let failures=0;
function run(name,play){
 const file=name+'.html', html=load(file), home='http://fixture.invalid:8088/';
 const link=[...index.matchAll(/<a\b([^>]+)>/g)].find(m=>m[1].includes(`href="${file}"`));
 assert(link && !/target=|onclick=/.test(link[1]));
 const history=[home,new URL(file,home).href];
 const elements=Object.fromEntries([...html.matchAll(/id="(\w+)"[^>]*>([^<]*)/g)].map(m=>[m[1],{textContent:m[2]}]));
 const [,w,h]=html.match(/<canvas .*width="(\d+)" height="(\d+)"/);
 const events={}, sockets=[], timers=[], labels=[]; let now=1500, next;
 const canvas=elements.game, on=(type,cb)=>events[type]=cb;
 const ctx={fillText:s=>labels.push(s)};
 for(const method of 'fillRect strokeRect beginPath arc stroke moveTo lineTo save translate rotate restore'.split(' '))ctx[method]=()=>{};
 Object.assign(canvas,{width:+w,height:+h,style:{},parentElement:{clientWidth:840,clientHeight:1240},getContext:()=>ctx,addEventListener:on,getBoundingClientRect:()=>({left:10,top:20,width:2*w,height:2*h})});
 const c=vm.createContext({location:new URL(history[1]),document:{getElementById:id=>elements[id],addEventListener:on},addEventListener:on,performance:{now:()=>now},requestAnimationFrame:f=>next=f,setTimeout:(f,d)=>timers.push({f,t:now+d}),WebSocket:class{constructor(url){assert.equal(url,'ws://fixture.invalid:8765');sockets.push(this)}close(){this.onclose()}}});
 c.window=c;
 const js=code=>vm.runInContext(code,c,{filename:file});
 js('Math.random=()=>0.5'); js(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
 const step=(n=1)=>{while(n--){now+=17; for(const t of timers.filter(x=>x.t<=now)){timers.splice(timers.indexOf(t),1);t.f()} labels.length=0;next(now)}};
 const ws=(name,extra={})=>sockets.at(-1).onmessage({data:JSON.stringify({type:'gesture',name,confidence:.95,...extra})});
 const check=(expr,value)=>assert.equal(js(expr),value,expr+' expected '+value+' got '+js(expr));
 const log=s=>{const line=name+' '+s;console.log(line);transcript.push(line);};
 sockets[0].onopen();check('statusEl.className','ok');sockets[0].onerror();check('statusEl.className','bad');step(58);assert.equal(sockets.length,1);step();assert.equal(sockets.length,2);sockets[1].onopen();check('statusEl.className','ok');
 const before=elements.gesture.textContent;ws('Okay',{type:'other'});assert.equal(elements.gesture.textContent,before);
 log('PASS WS open/error/reconnect at 1000ms; non-gesture ignored');
 play({step,ws,js,check,key:code=>events.keydown({code}),events,labels,log});
 assert(!/history\.|location\.(?:replace|assign)|beforeunload|popstate/.test(html+index));
 history.pop();assert.equal(history.at(-1),home);
 log('STATIC same-frame href, no history intercept; modeled back -> / (not browser verification)');
}
const cases={
 flappy({step,ws,js,check,key,events,labels,log}){
  // First 60 frames with no input already reached the floor.
  check('gameOver',true);key('Space');check('bird.vy',-3.6);step(8);events.pointerdown();check('bird.vy',-3.6);step(8);
  const v=js('bird.vy');ws('Palm');check('bird.vy',v);ws('Okay');check('bird.vy',-3.6);step();key('Space');check('bird.vy > -3.6',true);
  js('pipes=[{x:62,top:20,bottom:220,passed:false}]');step(2);check('score',1);check('+scoreEl.textContent',1);
  js('pipes.push({x:bird.x,top:bird.y+1,bottom:H,passed:false})');step(9);check('gameOver',true);assert(labels.includes('GAME OVER'));ws('Okay');step();check('gameOver',false);check('score',0);check('pipes.length',0);
  log('PASS Space/pointer/Okay, Palm ignored, 120ms debounce, 1 point once, floor/pipe loss, Okay restart');
  if(js('+scoreEl.textContent')!==0){failures++;log('FAIL after restart: score=0 HUD='+js('scoreEl.textContent'))}else log('PASS HUD reset');
 },
 racing({step,ws,js,check,key,labels,log}){
  key('KeyW');key('KeyA');step(16);check('car.x<W/2 && car.speed>0',true);let x=js('car.x');key('ArrowRight');step(16);check('car.x>'+x,true);key('KeyS');step(16);check('car.speed',0);
  ws('ThumbUp');ws('ThumbLeft');step(16);x=js('car.x');ws('Awesome');ws('ThumbRight');step(16);check('car.x>'+x,true);check('car.speed>1 && +scoreEl.textContent>=1',true);const s=js('car.speed');ws('Palm');step(16);check('car.speed<'+s,true);
  const hit=()=>{js('traffic.push({...car})');step();check('crashed',true);assert(labels.includes('CRASH!'))};hit();const pts=js('score');step(20);check('score',pts);ws('Palm');step();check('!crashed && traffic.length===0 && +scoreEl.textContent===0',true);hit();key('KeyW');check('!crashed && score===0',true);
  log('PASS WASD/arrow subset, 5 gestures, score='+pts.toFixed(3)+', crash freeze, Palm/W restart');
 },
 space_lanes({step,ws,js,check,key,labels,log}){
  const names=['Palm','ThumbUp','Okay','ThumbRight','Victory'];names.forEach((n,i)=>{key('Digit'+(i+1));check('ship.lane',i)});names.forEach((n,i)=>{ws(n);check('ship.lane',i);check('laneEl.textContent',n)});ws('Unknown');check('ship.lane',4);step(10);check('ship.x>350 && +scoreEl.textContent===7',true);
  const hit=()=>{js('asteroids.push({x:ship.x+(ship.targetX-ship.x)*0.25,y:ship.y,size:25,spin:0})');step();check('crashed',true);assert(labels.includes('HIT BY ASTEROID!'))};hit();const s=js('score');step(12);check('score',s);ws('Palm');step();check('!crashed && ship.lane===0 && +scoreEl.textContent===0',true);hit();key('Digit3');check('!crashed && ship.lane===2 && score===0',true);
  log('PASS keys 1–5, 5 gesture lanes, 70 frames -> HUD 7, collision freeze, Palm/3 restart');
 },
 fruit_ninja({step,ws,js,check,events,labels,log}){
  check('lives',10);js('objects=[]');events.pointermove({clientX:220,clientY:640});check('blade.x===105 && blade.y===310',true);
  const object=(kind,x,y=310)=>{js(`objects.push({kind:'${kind}',x:${x},y:${y},vx:0,vy:0,g:0,r:17,spin:0,fruit:fruits[0],sliced:false})`);step()};
  object('fruit',155);check('score',1);ws('Palm',{hand_center:{x:160,y:240,width:60,height:40},hand_area:2400});check('blade.x===315 && blade.y===310',true);object('fruit',210);object('fruit',315);check('score===4 && combo===3 && lives===11',true);object('bomb',315);check('score===2 && combo===0 && lives===9',true);object('fruit',20,680);check('lives',8);for(let i=0;i<4;i++)object('bomb',315);check('gameOver && lives===0',true);assert(labels.includes('闯关失败'));step(50);ws('Palm');events.pointermove({clientX:10,clientY:20});check('gameOver',true);ws('Okay',{hand_center:{x:320,y:240,width:60,height:40}});check('!gameOver && +livesEl.textContent===10 && +scoreEl.textContent===0 && combo===0',true);
  log('PASS pointer scale, mirrored WS, 3 cuts -> score 4/lives 11, bomb -> 2/9, miss -> 8, zero freezes, Okay-only restart');
 }
};
for(const [name,test] of Object.entries(cases))try{run(name,test)}catch(e){failures++;const line=name+' '+(e.stack||e);console.error(line);transcript.push(line);}
const footer='FAILURES '+failures;
console.log(footer);transcript.push(footer);
try{fs.mkdirSync(artifactsRoot,{recursive:true});const artifact=path.join(artifactsRoot,'regress.log');fs.writeFileSync(artifact,transcript.join('\n')+'\n');}catch(e){console.error(`ARTIFACT_WRITE_FAILED ${artifactsRoot}: ${e.message}`);}
process.exitCode=failures?1:0;
