import test from 'node:test'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import {readFileSync} from 'node:fs'
import {EventEmitter} from 'node:events'
import {setTimeout as sleep} from 'node:timers/promises'
import {resolve} from 'node:path'
const root=resolve(new URL('../..', import.meta.url).pathname)
const harness=readFileSync(root+'/frontend/e2e/sessionRaceHarness.mjs','utf8')
const runner=readFileSync(root+'/frontend/e2e/run-browser-race.mjs','utf8').replace(/^import .*\n/gm,'')
const codes=[...harness.matchAll(/checkpoint = '(C42_[A-Z_]+)'/g)].map(x=>x[1])
const marker=(code,result='FAIL',text=result+': SECRET_SENTINEL')=>({tagName:'PRE',dataset:{result,...(code===undefined?{}:{checkpoint:code})},textContent:text})
async function execute(markers,mode='normal',cleanupFailures=[],rmOutcomes=[]) {
 const boom=()=>{throw new Error('SECRET_SENTINEL')}
 const breakCleanup=name=>{if(cleanupFailures.includes(name))boom()}
 const browser=new EventEmitter(); browser.exitCode=null;browser.signalCode=null
 const output=new EventEmitter();output.setEncoding=()=>{};output.destroy=()=>{breakCleanup('pipes-output')}
 const input=new EventEmitter();input.destroy=()=>{breakCleanup('pipes')}
 const logs=[],errors=[],spawned=[];let cleaned=0,closed=0,evals=0
 // Models Node's documented retry contract only; no real filesystem retries.
 const rmAttempts=[];const retryWaits=[]
 const fakeRm=async(path,options)=>{
  cleaned++
  assert.equal(path,'/synthetic/profile')
  assert.equal(JSON.stringify(options),JSON.stringify({recursive:true,force:true,maxRetries:10,retryDelay:100}))
  breakCleanup('profile')
  for(let attempt=0;;attempt++){
   rmAttempts.push(attempt)
   const error=rmOutcomes[attempt]
   if(!error)return
   const code=Object.getOwnPropertyDescriptor(error,'code')?.value
   if(['EBUSY','EMFILE','ENFILE','ENOTEMPTY','EPERM'].includes(code)&&attempt<options.maxRetries){retryWaits.push((attempt+1)*options.retryDelay);continue}
   throw error
  }
 }
 const document={querySelectorAll:()=>markers}
 input.write=frame=>{
  if(mode==='timeout')return
  if(mode==='write')boom()
  const m=JSON.parse(frame.slice(0,-1))
  queueMicrotask(()=>{
   if(mode==='spawn-event'){browser.emit('error',new Error('SECRET_SENTINEL'));return}
   if(mode==='exit'){browser.emit('exit');return}
   if(mode==='supervisor-x'){browser.stdout.emit('data','X');return}
   if(mode==='supervisor-e'){browser.stdout.emit('data','E');return}
   if(mode==='null-frame'){output.emit('data','null\0');return}
   if(mode==='cdp'){output.emit('data',JSON.stringify({id:m.id,error:{message:'SECRET_SENTINEL'}})+'\0');return}
   if(mode==='pipe'){output.emit('error',new Error('SECRET_SENTINEL'));return}
   if(mode==='invalid-json'){output.emit('data','SECRET_SENTINEL\0');return}
   if(mode==='oversize'){output.emit('data','x'.repeat(1024*1024+1));return}
   let result={}
   if(m.method==='Target.createTarget')result=mode==='malformed-result'?null:{targetId:'synthetic'}
   if(m.method==='Target.attachToTarget')result={sessionId:'synthetic'}
   if(m.method==='Page.navigate' && mode==='navigation') result={errorText:'SECRET_SENTINEL'}
   if(m.method==='Page.navigate' && ['egress','interception'].includes(mode)){
    output.emit('data',JSON.stringify({method:'Fetch.requestPaused',sessionId:'synthetic',params:{requestId:'synthetic',request:{url:mode==='egress'?'https://invalid.example/SECRET_SENTINEL':'http://127.0.0.1:34567/fixed'}}})+'\0'); return
   }
   if(m.method==='Fetch.continueRequest'){output.emit('data',JSON.stringify({id:m.id,error:{message:'SECRET_SENTINEL'}})+'\0');return}
   if(m.method==='Runtime.evaluate') {
    evals++
    if(mode==='pending'&&evals===1)result={result:{value:'PENDING'}}
    else if(mode==='exception')result={exceptionDetails:{text:'SECRET_SENTINEL'}}
    else if(mode==='hostile-transport')result={result:{value:'FAIL:SECRET_SENTINEL'}}
    else result={result:{value:vm.runInNewContext(m.params.expression,{document})}}
   }
   output.emit('data',JSON.stringify({id:m.id,result})+'\0')
  })
 }
 browser.stdio=[null,null,null,input,output]
 const stdinEvents=new EventEmitter()
 const release=()=>{breakCleanup('terminate')
  if(mode==='release-epipe'){queueMicrotask(()=>stdinEvents.emit('error',Object.assign(new Error('SECRET_SENTINEL'),{code:'EPIPE'})))}
  if(cleanupFailures.includes('close'))return  // supervisor ignores release and stays alive
  const ends={'supervisor-exit-70':70,'supervisor-exit-3':3,'supervisor-exit-4':4}
  if(mode==='supervisor-killed'){browser.signalCode='SIGKILL'}else{browser.exitCode=ends[mode]??0}
  browser.emit('exit');browser.emit('close')}
 browser.stdin={end:release,on:(e,f)=>stdinEvents.on(e,f)};browser.stdout=new EventEmitter()
 browser.kills=0;browser.kill=()=>{browser.kills++;browser.signalCode='SIGKILL';browser.emit('exit');browser.emit('close')}
 const context={process:{env:{},exitCode:undefined,execPath:'/synthetic/node',platform:'linux',cwd:()=>root+'/frontend',
  kill:()=>{throw new Error('runner must never signal a process by number')}},
  createServer:async()=>({listen:async()=>{if(mode==='listen')boom()},httpServer:{address:()=>({address:mode==='loopback'?'0.0.0.0':'127.0.0.1',port:34567})},close:async()=>{closed++;breakCleanup('server')}}),react:()=>{},resolve,join:(...x)=>x.join('/'),tmpdir:()=>'/synthetic',mkdtemp:async()=>{if(mode==='setup')boom();return '/synthetic/profile'},rm:fakeRm,spawn:(command,args,options)=>{if(mode==='spawn')boom();spawned.push({command,args,options});return browser},sleep:(ms,value,options)=>sleep(ms===5000&&cleanupFailures.includes('close')?1:ms,value,options),setTimeout:(fn,ms)=>setTimeout(fn,mode==='timeout'?1:ms),clearTimeout,AbortController,URL,console:{log:x=>logs.push(x),error:x=>errors.push(x)}}
 await vm.runInNewContext('(async()=>{'+runner+'})()',context)
 assert.equal(cleaned,mode==='setup'?0:1);assert.equal(closed,mode==='setup'?0:1)
 assert.ok(![...logs,...errors].join('').includes('SECRET_SENTINEL'))
 const diagnostics=errors.slice(1)
 for(const code of diagnostics)assert.match(code,/^C42_(STAGE_(SETUP|LISTEN|LOOPBACK|SPAWN|EARLY_EXIT|PIPE|FRAME_LIMIT|FRAME_PARSE|CDP_COMMAND|INTERCEPTION|EGRESS|NAVIGATION|EVALUATION|MARKER|TIMEOUT|FIXTURE_FAIL|CLEANUP|UNKNOWN)|PROFILE_ERROR_(EBUSY|EMFILE|ENFILE|ENOTEMPTY|EPERM|EACCES|EROFS|EIO|UNKNOWN)|FIXTURE_(NOT_OBSERVED|PENDING|PASS|FAIL|INVALID)|CLEANUP_(TERMINATE|PIPES|CLOSE|TREE|SERVER|PROFILE)_(NOT_REQUIRED|OK|FAILED|NOT_COMPLETED))$/)
 return {logs,errors:errors.slice(0,1),diagnostics,exit:context.process.exitCode,rmAttempts,retryWaits,spawned,browser}
}
for(const code of codes) test('known '+code,async()=>{
 const r=await execute([marker(code)]);assert.deepEqual(r.errors,[code]);assert.equal(r.logs.length,0);assert.equal(r.exit,1)
})
for(const code of [undefined,'','C42_MOUNT\nSECRET_SENTINEL','<html>SECRET_SENTINEL</html>','https://SECRET_SENTINEL',42,{},'toString'])test('unknown '+JSON.stringify(code),async()=>{
 const r=await execute([marker(code)]);assert.deepEqual(r.errors,['C42_UNKNOWN']);assert.equal(r.exit,1)
})
test('PASS unchanged',async()=>{const r=await execute([marker('SECRET_SENTINEL','PASS')]);assert.equal(r.errors.length,0);assert.equal(r.logs[0],'PASS: headless Chromium account-switch, stale request, revoked URL, logout race');assert.equal(r.exit,undefined)})
test('pending then PASS',async()=>{const r=await execute([marker(undefined,'PASS')],'pending');assert.equal(r.errors.length,0)})
for(const markers of [[marker('C42_MOUNT'),marker('C42_MOUNT')],[{...marker('C42_MOUNT'),tagName:'DIV'}],[marker('C42_MOUNT','FAIL','PASS: SECRET_SENTINEL')],[marker('C42_MOUNT','OTHER')]])test('invalid marker '+JSON.stringify(markers),async()=>{const r=await execute(markers);assert.deepEqual(r.errors,['C42_RUNNER_FAILURE']);assert.equal(r.exit,1)})
for(const mode of ['pipe','invalid-json','oversize','exception','hostile-transport','timeout'])test(mode,async()=>{const r=await execute([marker('C42_MOUNT')],mode);assert.deepEqual(r.errors,['C42_RUNNER_FAILURE']);assert.equal(r.exit,1)})
for(const code of ['C42_MOUNT','SECRET_SENTINEL',undefined])test('fixture producer sanitizes '+code,()=>{
 const appended=[];const context=vm.createContext({setTimeout,document:{createElement:()=>({dataset:{}}),body:{append:x=>appended.push(x)}}})
 vm.runInContext(harness.slice(0,harness.indexOf('async function run()')),context)
 context.value=code;vm.runInContext('checkpoint=value;result(false)',context)
 assert.equal(appended[0].textContent,'FAIL: '+(code==='C42_MOUNT'?code:'C42_UNKNOWN'))
 assert.ok(!JSON.stringify(appended).includes('SECRET_SENTINEL'))
})

test('fixture PASS text preserved',()=>{
 const appended=[];const context=vm.createContext({setTimeout,document:{createElement:()=>({dataset:{}}),body:{append:x=>appended.push(x)}}})
 vm.runInContext(harness.slice(0,harness.indexOf('async function run()')),context)
 vm.runInContext('result(true)',context)
 assert.equal(appended[0].dataset.result,'PASS')
 assert.equal(appended[0].dataset.checkpoint,undefined)
 assert.equal(appended[0].textContent,'PASS: Explicit immutable same-ID recovery and one known-ID queue; denied retry held; unknown creation held without resubmit; cancelled terminal state; bounded polling/resume; Account A->B late submit, project switch, B->C MP4 URL revocation, C logout in-flight')
})
test('actual catch never serializes exception',async()=>{
 const appended=[];const context=vm.createContext({setTimeout,document:{createElement:()=>({dataset:{}}),body:{append:x=>appended.push(x)}}})
 await vm.runInContext(harness.slice(0,harness.indexOf('async function run()'))+"async function run(){throw new Error('SECRET_SENTINEL')}\n"+harness.slice(harness.indexOf('run().catch')),context)
 assert.equal(appended[0].textContent,'FAIL: C42_UNKNOWN')
})

const stageCases={setup:'SETUP',listen:'LISTEN',loopback:'LOOPBACK',spawn:'SPAWN','spawn-event':'SPAWN',exit:'EARLY_EXIT',write:'PIPE',pipe:'PIPE','invalid-json':'FRAME_PARSE','null-frame':'FRAME_PARSE',oversize:'FRAME_LIMIT',cdp:'CDP_COMMAND',navigation:'NAVIGATION',exception:'EVALUATION','hostile-transport':'MARKER',timeout:'TIMEOUT',egress:'EGRESS',interception:'INTERCEPTION'}
for(const [mode,stage] of Object.entries(stageCases))test('actual branch '+mode,async()=>{
 const r=await execute([marker(undefined,'PASS')],mode)
 assert.equal(r.exit,1);assert.equal(r.logs.length,0)
 assert.equal(r.diagnostics[0],'C42_STAGE_'+stage)
 assert.equal(r.diagnostics[1],'C42_FIXTURE_'+(mode==='hostile-transport'?'INVALID':'NOT_OBSERVED'))
})
for(const failure of ['terminate','pipes','pipes-output','close','server','profile'])for(const verdict of ['PASS','FAIL'])test(verdict+' then cleanup '+failure,async()=>{
 const r=await execute([marker('C42_MOUNT',verdict)],'normal',[failure])
 assert.equal(r.exit,1);assert.equal(r.logs.length,0)
 assert.equal(r.errors[0],verdict==='FAIL'?'C42_MOUNT':'C42_RUNNER_FAILURE')
 assert.equal(r.diagnostics[0],'C42_STAGE_'+(verdict==='FAIL'?'FIXTURE_FAIL':'CLEANUP'))
 assert.equal(r.diagnostics[1],'C42_FIXTURE_'+verdict)
 assert.ok(r.diagnostics.includes('C42_CLEANUP_'+(failure==='pipes-output'?'PIPES':failure.toUpperCase())+'_FAILED'))
 if(['terminate','pipes','pipes-output'].includes(failure))assert.ok(r.diagnostics.includes('C42_CLEANUP_CLOSE_NOT_COMPLETED'))
})
test('multiple cleanup failures preserve first fixture cause',async()=>{
 const r=await execute([marker('C42_FOCUS')],'normal',['terminate','server','profile'])
 assert.equal(r.errors[0],'C42_FOCUS');assert.equal(r.diagnostics[0],'C42_STAGE_FIXTURE_FAIL')
 for(const name of ['TERMINATE','SERVER','PROFILE'])assert.ok(r.diagnostics.includes('C42_CLEANUP_'+name+'_FAILED'))
})
test('early failure with cleanup failures stays primary',async()=>{
 const r=await execute([],'listen',['server','profile'])
 assert.equal(r.diagnostics[0],'C42_STAGE_LISTEN');assert.equal(r.diagnostics[1],'C42_FIXTURE_NOT_OBSERVED')
})

test('unclassified unexpected shape uses fixed unknown without invented observation',async()=>{
 const r=await execute([],'malformed-result')
 assert.equal(r.exit,1);assert.equal(r.logs.length,0)
 assert.equal(r.diagnostics[0],'C42_STAGE_UNKNOWN');assert.equal(r.diagnostics[1],'C42_FIXTURE_NOT_OBSERVED')
})

const removalError=code=>Object.assign(new Error('SECRET_SENTINEL'),{code,path:'SECRET_SENTINEL',syscall:'SECRET_SENTINEL'})
for(const code of ['EBUSY','EMFILE','ENFILE','ENOTEMPTY','EPERM'])for(const verdict of ['PASS','FAIL']){
 test('stubbed transient removal '+code+' fixture '+verdict,async()=>{
  const r=await execute([marker('C42_FOCUS',verdict)],'normal',[],[removalError(code),removalError(code),removalError(code)])
  assert.equal(r.rmAttempts.length,4);assert.deepEqual(r.retryWaits,[100,200,300])
  assert.equal(r.exit,verdict==='PASS'?undefined:1)
  if(verdict==='PASS')assert.equal(r.logs.length,1)
  else {assert.equal(r.logs.length,0);assert.equal(r.errors[0],'C42_FOCUS');assert.equal(r.diagnostics[0],'C42_STAGE_FIXTURE_FAIL')}
  assert.ok(!r.diagnostics.some(x=>x.startsWith('C42_PROFILE_ERROR_')))
 })
 test('stubbed exhausted removal '+code+' fixture '+verdict,async()=>{
  const r=await execute([marker('C42_FOCUS',verdict)],'normal',[],Array(11).fill(removalError(code)))
  assert.equal(r.rmAttempts.length,11);assert.deepEqual(r.retryWaits,[100,200,300,400,500,600,700,800,900,1000]);assert.equal(r.exit,1);assert.equal(r.logs.length,0)
  assert.equal(r.diagnostics[0],'C42_STAGE_'+(verdict==='PASS'?'CLEANUP':'FIXTURE_FAIL'))
  assert.ok(r.diagnostics.includes('C42_PROFILE_ERROR_'+code))
 })
}
for(const code of ['EACCES','EROFS','EIO',undefined,'SECRET_SENTINEL','EPERM\nSECRET_SENTINEL',17,{}])for(const verdict of ['PASS','FAIL'])test('stubbed nonretryable removal '+String(code)+' fixture '+verdict,async()=>{
 const r=await execute([marker('C42_FOCUS',verdict)],'normal',[],[removalError(code)])
 assert.equal(r.rmAttempts.length,1);assert.deepEqual(r.retryWaits,[]);assert.equal(r.exit,1);assert.equal(r.logs.length,0)
 assert.equal(r.diagnostics[0],'C42_STAGE_'+(verdict==='PASS'?'CLEANUP':'FIXTURE_FAIL'))
 assert.ok(r.diagnostics.includes('C42_PROFILE_ERROR_'+(['EACCES','EROFS','EIO'].includes(code)?code:'UNKNOWN')))
})
test('error accessor is not read or printed',async()=>{
 const error=Object.defineProperty(new Error('SECRET_SENTINEL'),'code',{get(){throw new Error('SECRET_SENTINEL')}})
 const r=await execute([marker(undefined,'PASS')],'normal',[],[error])
 assert.equal(r.exit,1);assert.equal(r.logs.length,0);assert.ok(r.diagnostics.includes('C42_PROFILE_ERROR_UNKNOWN'))
})


test('Chromium is started detached under the owning subreaper supervisor',async()=>{
 const r=await execute([marker(undefined,'PASS','PASS: done')])
 assert.equal(r.exit,undefined);assert.equal(r.spawned.length,1)
 const {command,args,options}=r.spawned[0]
 assert.equal(command,'python3');assert.equal(args[0],'-I');assert.equal(args[1],'-c')
 assert.match(args[2],/PR_SET_CHILD_SUBREAPER = 36/);assert.match(args[2],/except ChildProcessError:\n\s+return True/)
 assert.equal(args[3],'google-chrome');assert.ok(args.includes('--remote-debugging-pipe'))
 assert.equal(options.detached,true)
 assert.equal(JSON.stringify(options.stdio),JSON.stringify(['pipe','pipe','ignore','pipe','pipe']))
 assert.equal(r.browser.kills,0)  // released through stdin, not signalled
})
test('supervisor status bytes map to the existing failure stages without browser text',async()=>{
 const x=await execute([marker(undefined,'PASS','PASS: done')],'supervisor-x')
 assert.equal(x.exit,1);assert.equal(x.diagnostics[0],'C42_STAGE_EARLY_EXIT')
 const e=await execute([marker(undefined,'PASS','PASS: done')],'supervisor-e')
 assert.equal(e.exit,1);assert.equal(e.diagnostics[0],'C42_STAGE_SPAWN')
})
test('a supervisor that ignores release is killed directly, once, while still unreaped',async()=>{
 const r=await execute([marker(undefined,'PASS','PASS: done')],'normal',['close'])
 assert.equal(r.exit,1);assert.ok(r.diagnostics.includes('C42_CLEANUP_CLOSE_FAILED'))
 assert.equal(r.browser.kills,1)
})

const PASSM=()=>[marker(undefined,'PASS','PASS: done')]
for(const [mode,why] of [['supervisor-exit-3','teardown never reached an empty boundary'],['supervisor-exit-4','no subreaper support'],
                         ['supervisor-exit-70','unexpected exit status'],['supervisor-killed','owner killed externally']])
 test('PASS requires the owner\'s exit-0 proof of an empty boundary: '+why,async()=>{
  const r=await execute(PASSM(),mode)
  assert.equal(r.exit,1);assert.equal(r.logs.length,0)
  assert.ok(r.diagnostics.includes('C42_CLEANUP_TREE_FAILED'));assert.equal(r.diagnostics[0],'C42_STAGE_CLEANUP')
 })
test('a verified empty boundary (exit 0) allows PASS and records the tree check',async()=>{
 const r=await execute(PASSM())
 assert.equal(r.exit,undefined);assert.equal(r.logs.length,1)
})
test('an asynchronous EPIPE on the release pipe becomes a fixed cleanup failure, not an uncaught error',async()=>{
 let uncaught=null;const onUncaught=e=>{uncaught=e};process.on('uncaughtException',onUncaught)
 try{
  const r=await execute(PASSM(),'release-epipe')
  assert.equal(r.exit,1);assert.ok(r.diagnostics.includes('C42_CLEANUP_TERMINATE_FAILED'))
  assert.ok(![...r.logs,...r.errors,...r.diagnostics].join('').includes('SECRET_SENTINEL'))
 }finally{process.off('uncaughtException',onUncaught)}
 assert.equal(uncaught,null)
})
test('the runner contains no process signal by number and no /proc scan',()=>{
 const src=readFileSync(root+'/frontend/e2e/run-browser-race.mjs','utf8').replace(/const SUPERVISOR = String\.raw`[\s\S]*?`\n/,'')
 assert.ok(!/process\.kill\(/.test(src));assert.ok(!/\/proc/.test(src))
})

// Real processes (Linux): the Python subreaper supervisor owns the whole subtree.
import {spawn as realSpawn} from 'node:child_process'
import {readFileSync as readProc, writeFileSync, mkdtempSync, rmSync} from 'node:fs'
import {tmpdir as realTmp} from 'node:os'
const supervisorSource=readFileSync(root+'/frontend/e2e/run-browser-race.mjs','utf8').match(/const SUPERVISOR = String\.raw`([\s\S]*?)`\n/)[1]
const alive=pid=>{try{return readProc('/proc/'+pid+'/stat','utf8').split(') ').at(-1)[0]!=='Z'}catch{return false}}
const scratch=[];test.after(()=>{for(const d of scratch)rmSync(d,{recursive:true,force:true})})
const until=async(check,ms=8000)=>{const end=Date.now()+ms;while(Date.now()<end){if(check())return true;await sleep(25)}return check()}
const linux={skip:process.platform!=='linux',timeout:20000}
// Fake Chromium. Writes one PID per line to fd 4: itself, then one helper. Helper kinds:
// 'child' same group; 'session' its own session (setsid); 'daemon' double-forked orphan.
function fakeChrome({exitEarly=false,helper='child'}={}){
 const dir=mkdtempSync(realTmp()+'/c42-supervisor-test-');scratch.push(dir);const file=dir+'/fake-chrome.cjs'
 writeFileSync(file,`const {spawn}=require('node:child_process');const fs=require('node:fs')
fs.writeSync(4,process.pid+'\\n')
const loop=['-e','setInterval(()=>{},1000)']
if(${JSON.stringify(helper)}==='daemon'){
 spawn(process.execPath,['-e',"const {spawn}=require('node:child_process');const fs=require('node:fs');const g=spawn(process.execPath,['-e','setInterval(()=>{},1000)'],{detached:true,stdio:'ignore'});fs.writeSync(4,g.pid+'\\\\n');g.unref();process.exit(0)"],{stdio:['ignore','ignore','ignore',3,4]})
}else{
 const h=spawn(process.execPath,loop,{stdio:'ignore',detached:${JSON.stringify(helper)}==='session'});fs.writeSync(4,h.pid+'\\n')
}
${exitEarly?'setTimeout(()=>process.exit(0),300)':'setInterval(()=>{},1000)'}`)
 return file
}
function startSupervisor(chrome,args=[]){
 const s=realSpawn('python3',['-I','-c',supervisorSource,chrome,...args],{stdio:['pipe','pipe','ignore','pipe','pipe'],detached:true})
 const exited=new Promise(r=>s.once('exit',r));let status='';s.stdout.on('data',c=>{status+=c})
 let pids='';s.stdio[4].on('data',c=>{pids+=c})
 return {s,exited,status:()=>status,pids:()=>pids.trim().split(/\s+/).map(Number).filter(Boolean)}
}
const cleanupSup=sup=>{if(sup.s.exitCode===null&&sup.s.signalCode===null){try{sup.s.stdin.end()}catch{}}}
for(const helper of ['child','session','daemon'])
 test('real: release tears down Chromium and a '+helper+' helper, then exits 0 (verified empty)',linux,async()=>{
  const sup=startSupervisor(process.execPath,[fakeChrome({helper})])
  try{
   assert.ok(await until(()=>sup.pids().length===2));const [chrome,h]=sup.pids()
   assert.ok(alive(chrome)&&alive(h))
   sup.s.stdin.end();await sup.exited
   assert.equal(sup.s.exitCode,0)
   assert.ok(await until(()=>!alive(chrome)&&!alive(h)))
  }finally{cleanupSup(sup)}
 })
test('real: after Chromium exits, a session-escaped helper is still owned and killed on release',linux,async()=>{
 const sup=startSupervisor(process.execPath,[fakeChrome({exitEarly:true,helper:'session'})])
 try{
  assert.ok(await until(()=>sup.pids().length===2));const [chrome,h]=sup.pids()
  assert.ok(await until(()=>sup.status().includes('X')));assert.ok(await until(()=>!alive(chrome)))
  await sleep(300);assert.equal(sup.s.exitCode,null);assert.ok(alive(h))
  sup.s.stdin.end();await sup.exited;assert.equal(sup.s.exitCode,0)
  assert.ok(await until(()=>!alive(h)))
 }finally{cleanupSup(sup)}
})
test('real: a Chromium spawn failure reports E and the empty boundary still exits 0',linux,async()=>{
 const sup=startSupervisor('/nonexistent/chrome-binary')
 try{
  assert.ok(await until(()=>sup.status().includes('E')));assert.equal(sup.s.exitCode,null)
  sup.s.stdin.end();await sup.exited;assert.equal(sup.s.exitCode,0)
 }finally{cleanupSup(sup)}
})
test('real: runner death (stdin EOF) tears the whole subtree down',linux,async()=>{
 const sup=startSupervisor(process.execPath,[fakeChrome({helper:'daemon'})])
 assert.ok(await until(()=>sup.pids().length===2));const [chrome,h]=sup.pids()
 sup.s.stdin.destroy();await sup.exited;assert.equal(sup.s.exitCode,0)
 assert.ok(await until(()=>!alive(chrome)&&!alive(h)))
})
test('real: SIGTERM to the supervisor is a release, not an escape',linux,async()=>{
 const sup=startSupervisor(process.execPath,[fakeChrome({helper:'session'})])
 assert.ok(await until(()=>sup.pids().length===2));const [chrome,h]=sup.pids()
 sup.s.kill('SIGTERM');await sup.exited;assert.equal(sup.s.exitCode,0)
 assert.ok(await until(()=>!alive(chrome)&&!alive(h)))
})
test('real: a broken status pipe does not end ownership',linux,async()=>{
 const sup=startSupervisor(process.execPath,[fakeChrome({exitEarly:true,helper:'session'})])
 try{
  assert.ok(await until(()=>sup.pids().length===2));const [,h]=sup.pids()
  sup.s.stdout.destroy();await sleep(800)
  assert.equal(sup.s.exitCode,null);assert.ok(alive(h))
  sup.s.stdin.end();await sup.exited;assert.equal(sup.s.exitCode,0);assert.ok(await until(()=>!alive(h)))
 }finally{cleanupSup(sup)}
})
test('real: a supervisor killed externally loses the boundary, and the runner rule treats that as failure',linux,async()=>{
 const sup=startSupervisor(process.execPath,[fakeChrome({helper:'session'})])
 let pids=[]
 try{
  assert.ok(await until(()=>sup.pids().length===2));pids=sup.pids()
  sup.s.kill('SIGKILL');await sup.exited
  assert.equal(sup.s.signalCode,'SIGKILL')   // never exit 0: no proof, so the runner cannot PASS (see sandbox test)
 }finally{for(const pid of pids)try{process.kill(pid,'SIGKILL')}catch{}}  // test-only cleanup of the fixture's own processes
})
