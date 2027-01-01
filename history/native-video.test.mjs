import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { mkdir, mkdtemp, readFile, readdir, realpath, rm, writeFile } from 'node:fs/promises';
import dns from 'node:dns/promises';
import https from 'node:https';
import path from 'node:path';
import { Readable } from 'node:stream';
import { fileURLToPath } from 'node:url';
import { fetchOriginal } from './origin.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const md5 = bytes => createHash('md5').update(bytes).digest('hex');
const mp4 = Buffer.concat([Buffer.from('000000186674797069736f6d0000000069736f6d6d703432','hex'), Buffer.alloc(1024,7)]);
const uuid = Buffer.from([10,2,1,2,32,0x87,0x0b,80,0]).toString('base64url');
const host = 'multimedia.nt.qq.com.cn';
const url = 'https://' + host + '/download?appid=1415&fileid=synthetic';

async function fixture(t) {
  const root = await mkdtemp(path.join(here,'native-video-test-'));
  const previous = process.env.ASTRBOT_ARCHIVE_INBOX;
  t.after(async () => {
    if (previous == null) delete process.env.ASTRBOT_ARCHIVE_INBOX;
    else process.env.ASTRBOT_ARCHIVE_INBOX = previous;
    assert.match(path.basename(root),/^native-video-test-[a-zA-Z0-9]{6}$/);
    assert.equal(await realpath(root),path.join(await realpath(here),path.basename(root)));
    await rm(root,{recursive:true});
  });
  const inbox = path.join(root,'inbox');
  await mkdir(inbox);
  process.env.ASTRBOT_ARCHIVE_INBOX = inbox;
  const uin = '22001100';
  const dir = path.join(root,uin,'nt_qq','nt_data','Video','2026-11','Ori');
  await mkdir(dir,{recursive:true});
  const source = path.join(dir,'original.data');
  await writeFile(source,mp4);

  const media = {fileName:'/forwarded/clip.mp4',filePath:'',fileSize:String(mp4.length),videoMd5:md5(mp4),fileUuid:uuid};
  const element = {elementType:5,elementId:'9007199254740997',videoElement:media};
  const peer = {chatType:2,peerUid:'33001100',guildId:'0'};
  const message = {...peer,peerUin:peer.peerUid,msgId:'9007199254740993',elements:[element]};
  const done = {msgId:message.msgId,msgElementId:element.elementId,chatType:2,thumbSize:0,
    fileErrCode:'0',fileSrvErrCode:'0',trasferStatus:4,totalSize:'0',filePath:source};
  const state = {ack:undefined,done,manual:{result:0,urlResult:{domainUrl:[]}},legacy:[],packet:'',
    steps:[],history:[],play:[],dns:[],requests:[]};
  const rich = {async getVideoPlayUrlV2(...args) {
    state.steps.push('manual'); state.play.push(args);
    state.onManual?.();
    return state.manual;
  }};
  const core = {
    selfInfo:{uin},dataPath:root,context:{session:{getRichMediaService:()=>rich}},
    eventWrapper:{async callNormalEventV2(...args) {
      state.steps.push('history'); state.history.push(args);
      state.onHistory?.();
      return [state.ack,state.done];
    }},
    apis:{FileApi:{
      async downloadMedia() { state.steps.push('default'); return ''; },
      async getVideoUrl() { state.steps.push('legacy'); return state.legacy; },
      async getVideoUrlPacket() { state.steps.push('packet'); return state.packet; }
    }}
  };
  // Keep DNS and HTTPS stubbed even for cases where no network call is expected.
  t.mock.method(dns,'lookup',async hostname=>{
    state.dns.push(hostname);
    return {address:'1.2.3.4',family:4};
  });
  t.mock.method(https,'get',(options,cb)=>{
    state.requests.push(options);
    const response = Object.assign(Readable.from([mp4.subarray(0,3),mp4.subarray(3)]),{
      statusCode:200,headers:{'content-length':String(mp4.length)},complete:true
    });
    queueMicrotask(()=>cb(response));
    return Object.assign(new EventEmitter(),{destroy(){}});
  });
  const opts = {peer,element,message,limit:4096,guard:()=>core.selfInfo.uin===uin};
  return {run:()=>fetchOriginal(core,opts),core,state,peer,message,element,media,done,source,dir,inbox,root};
}

async function expectCopy(f) {
  const out = await f.run();
  assert.match(out.name,/^[a-f0-9]{32}\.mp4$/);
  assert.equal(out.path,path.join(f.inbox,out.name));
  assert.equal(out.size,mp4.length);
  assert.deepEqual(await readFile(out.path),mp4);
}

test('verified cache wins and a stale same-size cache falls through to history',async t=>{
  const f = await fixture(t);
  f.media.filePath = f.source;
  await expectCopy(f);
  assert.deepEqual(f.state.steps,[]);
  const stale = Buffer.from(mp4);
  stale[70]++;
  f.media.filePath = path.join(f.dir,'stale.mp4');
  await writeFile(f.media.filePath,stale);
  await expectCopy(f);
  assert.deepEqual(f.state.steps,['history']);
  assert.deepEqual(await readFile(f.media.filePath),stale);
  assert.equal((await readdir(f.inbox)).length,2);
});

test('history requests the original for this group and matches both full string IDs',async t=>{
  const f = await fixture(t);
  await expectCopy(f); // QQNT can omit the acknowledgement and report zero totalSize.
  const [service,listener,args,,matches] = f.state.history[0];
  assert.equal(service,'NodeIKernelMsgService/downloadRichMedia');
  assert.equal(listener,'NodeIKernelMsgListener/onRichMediaDownloadComplete');
  assert.deepEqual(args,[{fileModelId:'0',downSourceType:3,downloadSourceType:3,triggerType:0,
    chatType:2,peerUid:f.peer.peerUid,msgId:f.message.msgId,elementId:f.element.elementId,
    thumbSize:0,downloadType:1,filePath:''}]);
  assert.ok(matches(f.done));
  assert.ok(!matches({...f.done,msgId:'9007199254740992'}));
  assert.ok(!matches({...f.done,msgElementId:'9007199254740996'}));
  f.state.ack = {result:0};
  Object.assign(f.done,{fileErrCode:0,fileSrvErrCode:0,totalSize:0});
  await expectCopy(f);
  assert.deepEqual(f.state.steps,['history','history']);
  assert.deepEqual(f.state.dns,[]);
});

test('wrong group, recalled message and duplicate element stop before cache or native calls',async t=>{
  const f = await fixture(t);
  f.media.filePath = f.source;
  for (const change of [{peerUid:'44001100'},{chatType:1},{recallTime:'123'},{elements:[f.element,{...f.element}]}]) {
    const saved = {...f.message};
    Object.assign(f.message,change);
    await assert.rejects(f.run,{code:'not_found'});
    delete f.message.recallTime;
    Object.assign(f.message,saved);
  }
  assert.deepEqual(f.state.steps,[]);
  assert.deepEqual(await readdir(f.inbox),[]);
});

test('failed acknowledgements and either QQNT error code invalidate even a readable matching file',async t=>{
  const f = await fixture(t);
  for (const [ack,errors] of [[{result:1},{}],[undefined,{fileErrCode:'2006021'}],[{result:0},{fileSrvErrCode:170019015}]]) {
    f.state.ack = ack;
    f.state.done = {...f.done,...errors,clientMsg:'PRIVATE_TEST_PATH'};
    await assert.rejects(f.run,e=>e.code==='download_failed' && e.message===e.code);
  }
  assert.equal(f.state.history.length,3);
  assert.deepEqual(f.state.dns,[]);
  assert.deepEqual(await readdir(f.inbox),[]);
});

test('manual V2 recovers after a failed history callback and precedes old URL resolvers',async t=>{
  const f = await fixture(t);
  Object.assign(f.done,{fileErrCode:'2006021',fileSrvErrCode:'170019015'});
  f.state.manual.urlResult.domainUrl = [{url:'https://other.invalid/clip'},{url}];
  await expectCopy(f);
  assert.equal(f.state.steps[0],'history');
  assert.deepEqual(f.state.steps.filter(step=>step!=='default'),['history','manual']);
  assert.deepEqual(f.state.play,[[f.peer,f.message.msgId,f.element.elementId,0,{downSourceType:1,triggerType:0}]]);
  assert.deepEqual(f.state.dns,[host]);
  assert.equal(f.state.requests.length,1);
  assert.equal(f.state.requests[0].servername,host);
  assert.equal(f.state.requests[0].path,new URL(url).pathname+new URL(url).search);
});

test('a failed V2 result cannot supply a URL, and the group packet is last',async t=>{
  const f = await fixture(t);
  f.done.filePath = '';
  f.state.manual = {result:1,urlResult:{domainUrl:[{url}]}};
  f.state.packet = url+'&via=packet';
  await expectCopy(f);
  assert.deepEqual(f.state.steps.filter(step=>step!=='default'),['history','manual','legacy','packet']);
  assert.equal(f.state.requests.length,1);
  assert.ok(f.state.requests[0].path.endsWith('&via=packet'));
});

test('account changes during history or manual playback stop all subsequent transfers',async t=>{
  const f = await fixture(t);
  f.state.onHistory = ()=>{ f.core.selfInfo.uin = '99001100'; };
  const first = f.core.selfInfo.uin;
  await assert.rejects(f.run,{code:'session_changed'});
  assert.deepEqual(f.state.steps,['history']);
  f.core.selfInfo.uin = first;
  f.state.onManual = f.state.onHistory;
  delete f.state.onHistory;
  f.done.filePath = '';
  f.state.manual.urlResult.domainUrl = [{url}];
  await assert.rejects(f.run,{code:'session_changed'});
  assert.equal(f.state.steps.at(-1),'manual');
  assert.deepEqual(f.state.dns,[]);
  assert.deepEqual(await readdir(f.inbox),[]);
});

test('history callbacks cannot hand off another account, thumbnails, corrupt bytes or a disguised JPEG',async t=>{
  const f = await fixture(t);
  for (const dir of [path.join(f.root,'99001100','nt_qq','nt_data','Video'),path.join(f.dir,'Thumb')]) {
    await mkdir(dir,{recursive:true});
    f.done.filePath = path.join(dir,'movie.mp4');
    await writeFile(f.done.filePath,mp4);
    await assert.rejects(f.run);
  }
  f.done.filePath = f.source;
  const damaged = Buffer.from(mp4);
  damaged[100]++;
  await writeFile(f.source,damaged);
  await assert.rejects(f.run);
  const jpeg = Buffer.from('ffd8ffdb0000ffd9','hex');
  await writeFile(f.source,jpeg);
  Object.assign(f.media,{fileSize:String(jpeg.length),videoMd5:md5(jpeg)});
  await assert.rejects(f.run);
  assert.equal(f.state.history.length,4);
  assert.deepEqual(f.state.dns,[]);
  assert.deepEqual(await readdir(f.inbox),[]);
});

test('an unrelated peer or preview cannot settle a waiting original',async t=>{
  const f=await fixture(t);
  await expectCopy(f);
  const matches=f.state.history[0][4];
  for(const change of [{peerUid:'88008800'},{chatType:1},{commonFileInfo:{peerUid:'88008800'}},{commonFileInfo:{msgId:'42'}},{commonFileInfo:{elemId:'43'}},{thumbSize:1}]){
    assert.equal(matches({...f.done,...change}),false);
  }
  assert.equal(matches({...f.done,fileErrCode:2006043}),true);
});
test('when history explicitly fails with no URL the previous ordinary route still works',async t=>{
  const f=await fixture(t);
  f.done.fileErrCode=2006043;f.done.fileSrvErrCode=170013002;
  let fallback=0;
  f.core.apis.FileApi.downloadMedia=async()=>{fallback++;return f.source};
  await expectCopy(f);
  assert.equal(fallback,1);
  assert.deepEqual(f.state.steps,['history','manual','legacy','packet']);
  f.core.eventWrapper.callNormalEventV2=async()=>{throw Error('timeout')};
  await assert.rejects(f.run,{code:'timeout'});
  assert.equal(fallback,1);
});
test('a positive contradictory size cannot be replaced by a valid looking path',async t=>{
  const f=await fixture(t);
  f.done.totalSize='999999';
  await assert.rejects(f.run,{code:'size_mismatch'});
  assert.deepEqual(await readdir(f.inbox),[]);
});
test('concurrent lookups share only one download and never share delivered files',async t=>{
  const f=await fixture(t);
  let release,requests=0;
  const pause=new Promise(done=>{release=done});
  f.core.eventWrapper.callNormalEventV2=async()=>{requests++; await pause;return [undefined,f.done]};
  const both=Promise.all([f.run(),f.run()]);
  await new Promise(done=>setTimeout(done,160));
  release();
  const [a,b]=await both;
  assert.equal(requests,1);
  assert.notEqual(a.path,b.path);
  assert.deepEqual(await readFile(a.path),mp4);
  assert.deepEqual(await readFile(b.path),mp4);
  await f.run();
  assert.equal(requests,2);
});

test('unreachable manual domains cannot exhaust the legacy resolver',async t=>{
  const f=await fixture(t);
  f.done.fileErrCode=2006043;
  f.state.manual.urlResult.domainUrl=[1,2,3].map(i=>({url:'https://grouptalk.c2c.qq.com/track?n='+i}));
  f.state.legacy=[{url}];
  dns.lookup.mock.mockImplementation(async hostname=>{if(hostname==='grouptalk.c2c.qq.com')throw Error(); return {address:'1.2.3.4',family:4}});
  await expectCopy(f);
  assert.deepEqual(f.state.steps,['history','manual','legacy']);
  assert.equal(f.state.requests.length,1);
});

test('timed-out OS lookup uses system DNS for the same host and still enforces public IPv4 and TLS',async t=>{
  const f=await fixture(t);
  f.done.fileErrCode=2006043;
  f.state.manual.urlResult.domainUrl=[{url}];
  dns.lookup.mock.mockImplementation(async()=>{throw Object.assign(Error(),{code:'timeout'})});
  let replies=['43.22.44.51'];
  const resolver=t.mock.method(dns,'resolve4',async name=>{assert.equal(name,host);return replies});
  await expectCopy(f);
  assert.equal(f.state.requests[0].hostname,replies[0]);
  assert.equal(f.state.requests[0].servername,host);
  assert.equal(f.state.requests[0].rejectUnauthorized,true);
  replies=['43.22.44.51','127.0.0.1'];
  await assert.rejects(f.run);
  assert.equal(f.state.requests.length,1);
  dns.lookup.mock.mockImplementation(async()=>({address:'10.0.0.1',family:4}));
  await assert.rejects(f.run);
  assert.equal(f.state.requests.length,1);
  assert.equal(resolver.mock.callCount(),2);
});

test('an HTTP client silent after abort cannot hang the history tool',async t=>{
  const f=await fixture(t);
  f.done.fileErrCode=2006043;
  f.state.manual.urlResult.domainUrl=[{url}];
  let destroyed=false;
  https.get.mock.mockImplementation(()=>Object.assign(new EventEmitter(),{destroy(){destroyed=true}}));
  const schedule=globalThis.setTimeout;
  t.mock.method(globalThis,'setTimeout',(fn,ms,...rest)=>schedule(fn,ms===24000?12:ms,...rest));
  await assert.rejects(f.run,{code:'timeout'});
  assert.equal(destroyed,true);
  assert.deepEqual(await readdir(f.inbox),[]);
});
