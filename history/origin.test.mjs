import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import dns from 'node:dns/promises';
import https from 'node:https';
import { EventEmitter } from 'node:events';
import { Readable } from 'node:stream';
import { mkdtemp, mkdir, readFile, writeFile, readdir, rm, symlink, realpath } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { fetchOriginal } from './origin.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const md5 = data => createHash('md5').update(data).digest('hex');
const mp4 = Buffer.concat([Buffer.from('\x00\x00\x00\x18ftypisom\x00\x00\x00\x00isommp42','latin1'), Buffer.alloc(530000,3)]);
const jpg = Buffer.from('\xff\xd8\xff\xdb\x00\x00\xff\xd9','latin1');

async function fixture(t, type=5, bytes=mp4) {
  const root = await mkdtemp(path.join(here, 'origin-test-'));
  const old = process.env.ASTRBOT_ARCHIVE_INBOX;
  t.after(async () => {
    if (old==null) delete process.env.ASTRBOT_ARCHIVE_INBOX;
    else process.env.ASTRBOT_ARCHIVE_INBOX = old;
    assert.equal(path.dirname(await realpath(root)),await realpath(here));
    assert.match(path.basename(root),/^origin-test-[a-zA-Z0-9]{6}$/);
    await rm(root,{recursive:true});
  });
  const inbox = path.join(root,'inbox');
  process.env.ASTRBOT_ARCHIVE_INBOX = inbox;
  await mkdir(inbox);
  const [folder,field,key] = {5:['Video','videoElement','videoMd5'],2:['Pic','picElement','md5HexStr'],3:['File','fileElement','fileMd5']}[type];
  const media = {fileName:'../../not-the-filename.exe',filePath:'C:/untrusted',fileSize:String(bytes.length),[key]:md5(bytes).toUpperCase()};
  const element = {elementType:type,elementId:'9007199254740997',[field]:media};
  const peer = {chatType:2,peerUid:'31001001',guildId:'0'};
  const message = {...peer,msgId:'9007199254740993',peerUin:peer.peerUid,elements:[element]};
  const uin='21001001';
  const dir=path.join(root,uin,'nt_qq','nt_data',folder,'202611','Ori');
  await mkdir(dir,{recursive:true});
  const source=path.join(dir,'value.data');
  await writeFile(source,bytes);
  const opts={peer,element,message,limit:1048576,guard:()=>true};
  const calls=[];
  const fileApi={downloadMedia:async(...args)=>{calls.push(args);return source}};
  const core={apis:{FileApi:fileApi},selfInfo:{uin},dataPath:root};
  return {run:()=>fetchOriginal(core,opts),opts,core,media,calls,fileApi,inbox,source,dir,root};
}
const error = code => e => e.code === code && e.message === code;

test('raw download requests movie bytes for the verified group and ships an independent random copy',async t=>{
 const f=await fixture(t);
 const out=await f.run();
 assert.deepEqual(f.calls,[['9007199254740993',2,'31001001','9007199254740997','','',60000,false]]);
 assert.equal(path.dirname(out.path),f.inbox);
 assert.match(out.name,/^[a-f0-9]{32}\.mp4$/);
 assert.equal(out.name,path.basename(out.path));
 assert.equal(out.size,mp4.length);
 assert.deepEqual(await readFile(out.path),mp4);
 await writeFile(out.path,'changed copy');
 assert.deepEqual(await readFile(f.source),mp4);
 const other=await f.run();
 assert.notEqual(other.name,out.name);
});
test('JPEG uses a data-derived name, never the sender-provided path',async t=>{
 const f=await fixture(t,2,jpg);
 const out=await f.run();
 assert.match(out.name,/^[a-f0-9]{32}\.jpg$/);
 assert.deepEqual(await readFile(out.path),jpg);
});
test('arbitrary file is kept opaque',async t=>{
 const f=await fixture(t,3,Buffer.from('opaque'));
 const out=await f.run();
 assert.match(out.name,/^[a-f0-9]{32}\.bin$/);
});
test('group mismatch, wrong attachment and duplicate native ID are rejected before I/O',async t=>{
 const {opts,run,calls}=await fixture(t);
 opts.message.peerUin='32002002';await assert.rejects(run,error('not_found'));
 opts.message.peerUin=opts.peer.peerUid;opts.message.chatType=1;await assert.rejects(run,error('not_found'));
 opts.message.chatType=2;opts.message.elements=[{...opts.element}];await assert.rejects(run,error('not_found'));
 opts.message.elements.push(opts.element);await assert.rejects(run,error('not_found'));
 assert.equal(calls.length,0);
});
test('recalled, guild and flash messages are unavailable before download',async t=>{
 const {opts,run,calls}=await fixture(t);
 opts.message.guildId='19';await assert.rejects(run,error('not_found'));
 opts.message.guildId='0';opts.message.recallTime='10';await assert.rejects(run,error('not_found'));
 opts.message.recallTime=0;opts.element.isFlashPic=true;await assert.rejects(run,error('unsupported'));
 assert.equal(calls.length,0);
});
test('original handoff integrates with the history adapter and revalidates the original group',async t=>{
 const {createHistory}=await import('./index.mjs');
 const f=await fixture(t);
 const m=f.opts.message;m.msgSeq='200';m.msgTime='1725000000';
 const svc={getSingleMsg:async()=>({result:0,msgList:[m]})};
 f.core.context={session:{getMsgService:()=>svc}};
 f.core.apis.GroupApi={getGroups:async()=>[{groupCode:m.peerUid},{groupCode:'41004004'}]};
 const h=createHistory(f.core);
 try {
  const b={self_id:f.core.selfInfo.uin,group_id:m.peerUid,msg_id:m.msgId,seq:m.msgSeq,index:0};
  const r=await h.original(b);
  assert.equal(r.ok,true);
  assert.deepEqual(await readFile(r.path),mp4);
  const mismatch=await h.original({...b,group_id:'41004004'});
  assert.equal(mismatch.ok,false);assert.equal(f.calls.length,1);
 } finally {h.close()}
});
test('over-limit metadata and over-limit real file both fail closed',async t=>{
 const f=await fixture(t);
 f.opts.limit=1024;await assert.rejects(f.run,error('too_large'));assert.equal(f.calls.length,0);
 f.media.fileSize='40';await assert.rejects(f.run,error('too_large'));
 assert.deepEqual(await readdir(f.inbox),[]);
});
test('rejects thumbnail disguised as video even when MD5 and size match',async t=>{
 const f=await fixture(t,5,jpg);
 await assert.rejects(f.run,error('invalid_media'));
 assert.deepEqual(await readdir(f.inbox),[]);
});
test('MD5 and size mismatch leave no output',async t=>{
 const f=await fixture(t);
 f.media.fileSize='40';await assert.rejects(f.run,error('size_mismatch'));
 f.media.fileSize=String(mp4.length);f.media.videoMd5='b'.repeat(32);
 await assert.rejects(f.run,error('checksum_mismatch'));
 f.media.videoMd5=md5(mp4);f.media.thumbMd5=md5(mp4);
 await assert.rejects(f.run,error('invalid_media'));
 assert.deepEqual(await readdir(f.inbox),[]);
});
test('rejects URLs, relative paths and paths outside the account media directory',async t=>{
 const f=await fixture(t);
 for(const pathValue of ['https://example.invalid/file','../relative',path.join(f.root,'outside'),path.join(f.root,'21001002','nt_qq','nt_data','Video','c.mp4')]){
  f.fileApi.downloadMedia=async()=>pathValue;
  await assert.rejects(f.run,error('invalid_path'));
 }
});
test('a directory link cannot redirect the handoff',async t=>{
 const f=await fixture(t);
 const link=path.join(f.root,'link');
 await symlink(f.inbox,link,process.platform==='win32'?'junction':'dir');
 process.env.ASTRBOT_ARCHIVE_INBOX=link;
 await assert.rejects(f.run,error('invalid_path'));assert.equal(f.calls.length,0);
});
test('a session switch during delivery removes the failed handoff',async t=>{
 const f=await fixture(t);
 let visited=0;f.opts.guard=()=>++visited<5;
 await assert.rejects(f.run,error('session_changed'));
 assert.deepEqual(await readdir(f.inbox),[]);
 assert.deepEqual(await readFile(f.source),mp4);
});
test('failure details and paths never leak, timeouts remain distinct from confirmed expiry',async t=>{
 const f=await fixture(t);
 for(const [message,code] of [['文件已过期','expired'],['timeout','timeout'],['No source','download_failed']]){
  f.fileApi.downloadMedia=async()=>{throw Error(message+' PRIVATE_TEST_PATH')};
  await assert.rejects(f.run,error(code));
 }
 f.fileApi.downloadMedia=async()=>'';
 await assert.rejects(f.run,error('download_failed'));
 assert.deepEqual(await readdir(f.inbox),[]);
});

// No real network, credentials or account files are used in these tests.
const mockUrl = 'https://multimedia.nt.qq.com.cn/download?appid=1415&fileid=fake';
const groupUuid = Buffer.from([10,2,1,2,32,0x87,0x0b,80,0]).toString('base64url');
async function onlineFixture(t) {
 const f = await fixture(t);
 const state = {address:'1.2.3.4',headers:{'content-length':String(mp4.length)},statusCode:200,
    complete:true,body:[mp4.subarray(0,3),mp4.subarray(3)],dns:[],requests:[],lookups:[]};
 t.mock.method(dns,'lookup',async (hostname,opts)=>{
   state.dns.push([hostname,opts]);return {address:state.address,family:4};
 });
 t.mock.method(https,'get',(options,cb)=>{
   state.requests.push(options);
   const response=Object.assign(Readable.from(state.body),{
     statusCode:state.statusCode,headers:state.headers,complete:state.complete
   });
   const request=Object.assign(new EventEmitter(),{destroy(){}});
   queueMicrotask(()=>cb(response));
   return request;
 });
 f.fileApi.downloadMedia=async()=>{ throw Error('2006021 / 170019015'); };
 f.fileApi.getVideoUrl=async(...args)=>{state.lookups.push(args);return [{url:mockUrl}]};
 return {...f,state};
}

test('the verified local original needs no download or URL, an unrelated local path is ignored',async t=>{
 const f=await fixture(t);
 f.media.filePath=f.source;
 const out=await f.run();
 assert.deepEqual(await readFile(out.path),mp4);assert.notEqual(out.path,f.source);
 assert.equal(f.calls.length,0);
 f.media.filePath=out.path;
 await f.run();
 assert.equal(f.calls.length,1);
 f.media.filePath=f.source;
 f.media.videoMd5='a'.repeat(32);
 await assert.rejects(f.run,error('checksum_mismatch'));
 assert.equal(f.calls.length,2);
});
test('a video requires both original size and MD5 before using any route',async t=>{
 const f=await onlineFixture(t);
 f.media.filePath=f.source;
 for(const key of ['fileSize','videoMd5']){
   const previous=f.media[key];delete f.media[key];
   await assert.rejects(f.run,error('invalid_media'));f.media[key]=previous;
 }
 assert.deepEqual(f.state.lookups,[]);assert.deepEqual(f.state.dns,[]);
});
test('HTTPS fallback binds the original group, message, element, TLS name and single resolved address',async t=>{
 const f=await onlineFixture(t);
 const out=await f.run();
 assert.deepEqual(await readFile(out.path),mp4);
 assert.deepEqual(f.state.lookups,[[f.opts.peer,f.opts.message.msgId,f.opts.element.elementId]]);
 const host='multimedia.nt.qq.com.cn';
 assert.deepEqual(f.state.dns,[[host,{family:4}]]);
 const [req]=f.state.requests;
 assert.equal(req.hostname,'1.2.3.4');assert.equal(req.servername,host);assert.equal(req.port,443);
 assert.equal(req.rejectUnauthorized,true);assert.equal(req.agent,false);
 assert.deepEqual(req.headers,{Host:host,'Accept-Encoding':'identity'});
 assert.deepEqual(Object.keys(out).sort(),['name','path','size']);
});
test('only a parsed group video UUID can be passed to the packet fallback',async t=>{
 const f=await onlineFixture(t), packet=[];
 f.fileApi.getVideoUrl=async()=>[];
 f.fileApi.getVideoUrlPacket=async(...args)=>{packet.push(args);return mockUrl};
 for(const bytes of [[32,1],[32,0x87,0x0b,32,1],[10,3,32,0x87,0x0b],[10,5,32,0x87,0x0b],[32,0x87]]){
   f.media.fileUuid=Buffer.from(bytes).toString('base64url');
   await assert.rejects(f.run,error('download_failed'));
 }
 assert.deepEqual(packet,[]);assert.deepEqual(f.state.requests,[]);
 f.media.fileUuid=groupUuid;
 const out=await f.run();
 assert.deepEqual(packet,[[f.opts.peer.peerUid,groupUuid,4000]]);
 assert.deepEqual(await readFile(out.path),mp4);
});
test('empty QQ URL and numeric errors do not prove expiration',async t=>{
 const f=await onlineFixture(t);
 f.media.fileUuid=groupUuid;
 f.fileApi.getVideoUrl=async()=>[];
 f.fileApi.getVideoUrlPacket=async()=>{throw Error('170019015 PRIVATE_TEST_PATH')};
 await assert.rejects(f.run,error('download_failed'));
 assert.deepEqual(f.state.requests,[]);
});
test('rejects plaintext, credentials, other hosts, wrong appid and nonpublic addresses before connecting',async t=>{
 const f=await onlineFixture(t);
 const original=f.fileApi.getVideoUrl;
 const urls=['http://multimedia.nt.qq.com.cn/private','https://localhost/test','https://127.0.0.1/',
   mockUrl.replace('.cn/','.cn.invalid/'),mockUrl.replace('//','//u:secret@'),mockUrl.replace('.cn/','.cn:444/'),
   mockUrl+'#test',mockUrl.replace('1415','1400')];
 f.fileApi.getVideoUrl=async()=>urls.map(url=>({url}));
 await assert.rejects(f.run,error('download_failed'));
 assert.deepEqual(f.state.dns,[]);
 f.fileApi.getVideoUrl=original;
 for(const ip of ['127.0.0.1','10.1.2.3','100.64.1.2','172.31.0.1','169.254.169.254','192.168.1.1','::1','224.1.1.1']){
   f.state.address=ip;await assert.rejects(f.run,error('download_failed'));
 }
 assert.deepEqual(f.state.requests,[]);
});
test('never follows redirects or accepts incomplete, oversized or mismatched original content',async t=>{
 const f=await onlineFixture(t);
 const state=f.state;
 state.statusCode=302;state.headers.location=mockUrl;
 await assert.rejects(f.run,error('download_failed'));assert.equal(state.requests.length,1);
 state.statusCode=200;state.headers={'content-length':'20'};
 await assert.rejects(f.run,error('size_mismatch'));
 state.headers={'content-encoding':'gzip'};
 await assert.rejects(f.run,error('download_failed'));
 state.headers={};state.complete=false;
 await assert.rejects(f.run,error('download_failed'));
 state.complete=true;state.body=[mp4,Buffer.from([1])];
 await assert.rejects(f.run,error('size_mismatch'));
 state.body=[mp4.subarray(0,100)];
 await assert.rejects(f.run,error('size_mismatch'));
 state.body=[Buffer.from(mp4)];state.body[0][100]++;
 await assert.rejects(f.run,error('checksum_mismatch'));
 assert.deepEqual(await readdir(f.inbox),[]);
});
test('a changed session in the native fallback prevents DNS or content transfer',async t=>{
 const f=await onlineFixture(t);
 f.fileApi.getVideoUrl=async()=>{f.opts.peer.peerUid='41004004';return [{url:mockUrl}]};
 f.opts.guard=()=>f.opts.peer.peerUid===f.opts.message.peerUid;
 await assert.rejects(f.run,error('session_changed'));
 assert.deepEqual(f.state.dns,[]);assert.deepEqual(await readdir(f.inbox),[]);
});
