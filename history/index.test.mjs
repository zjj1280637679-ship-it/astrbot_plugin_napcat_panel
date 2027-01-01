import test from 'node:test';
import assert from 'node:assert/strict';
import {createHistory, plugin_init, plugin_cleanup} from './index.mjs';

const self_id='21001001',group_id='31001001',ids={self_id,group_id},date='2026-11-07';
const day=Date.parse(date+'T00:00:00+08:00')/1000;
const query={...ids,date};
const image={elementId:'66',elementType:2,picElement:{fileName:'drawing.jpg',fileSize:'888',picSubType:1}};
const video={elementId:'77',elementType:5,videoElement:{fileName:'C:\\QQ\\private\\cloud.mp4?signature=hidden',filePath:'C:\\QQ\\private\\orig.mp4',fileSize:'801'}};
const text=content=>({elementType:1,textElement:{content}});
function record(seq,el,over={}){
  return {peerUid:group_id,peerUin:group_id,chatType:2,senderUin:'26001000',sendMemberName:'Synthetic',
    msgTime:String(day+seq),msgSeq:String(seq),msgId:'9007199254740'+String(seq).padStart(4,'0'),
    elements:el,...over};
}
const first=record(100,[text('paper boat')]);
const movie=record(101,[text('看云'),video]);
const custom=record(102,[image]);
const other=record(103,[text('must-not-return')],{peerUid:'31001002',peerUin:'31001002'});
const stale=record(101,[video],{msgId:'80004'});
const download={...ids,seq:'101',msg_id:movie.msgId,index:1};
const list=msgList=>({result:0,msgList});
const noData=()=>list([]);
function fake(override={},opts={}){
  const calls=[],sender={uid:'sample',uin:self_id,online:true};
  const service={
    queryRoamCalendar:()=>({result:0,calendar:[1<<6,1]}),
    queryFirstRoamMsg:()=>({result:0,roamDatemsg:{msgTime:String(day),msgSeq:'100'}}),
    queryMsgsWithFilterEx:noData,
    queryPicOrVideoMsgs:noData,
    getMsgsIncludeSelf:noData,
    getSingleMsg:(_,s)=>list([s==='100'?first:movie]),
    getMsgsBySeqAndCount:()=>list([first,movie,custom]),
    ...override,
  };
  for(const name of Object.keys(service)){
    const fn=service[name];
    if(fn)service[name]=(...args)=>{calls.push({name,args});return fn(...args)};
  }
  const core={selfInfo:sender,apis:{GroupApi:{getGroups:()=>[{groupCode:group_id}]}},
    context:{session:{getMsgService:()=>service}}};
  const fetches=[];
  const h=createHistory(core,{fetchOriginal:async(c,p)=>{
    fetches.push(p);
    assert.equal(core,c);
    return {path:'trusted-copy',size:801};
  },...opts});
  return {calls,service,h,core,fetches};
}
test('Roaming calendar honours the requested China month and ignores bits past its end',async()=>{
  const {calls,h}=fake({queryRoamCalendar:()=>({result:0,calendar:[(1<<30)+(1<<29)+1]})});
  const result=await h.calendar({...ids,month:'2026-11'});
  assert.deepEqual(result.days,['2026-11-01','2026-11-30']);
  assert.equal(calls[0].args[0].chatType,2);
  assert.equal(+calls[0].args[1],Date.parse('2026-12-01T00:00:00+08:00')/1000-1);
  assert.equal(result.source,'roam');
});
test('Full QQ page crossing into tomorrow does not advertise another video page',async()=>{
  const next=Array.from({length:58},(_,i)=>record(102+i,[video],{msgTime:String(day+86400+i)}));
  const {h}=fake({getMsgsBySeqAndCount:()=>list([first,movie,...next])});
  const r=await h.search({...query,kind:'video'});
  assert.deepEqual(r.items.map(m=>m.seq),['101']);
  assert.equal(r.more,false);assert.equal(r.next_before_seq,null);
});
test('Use the actual video checksum to validate OneBot cache and ignore thumbnail metadata',async()=>{
  const movieWithHash=record(101,[{...video,videoElement:{...video.videoElement,
    videoMd5:'A'.repeat(32),thumbMd5:'B'.repeat(32)}}]);
  const {h}=fake({getMsgsBySeqAndCount:()=>list([first,movieWithHash])});
  const r=await h.search({...query,kind:'video'});
  assert.equal(r.items[0].attachments[0].md5,'a'.repeat(32));
  assert.equal(r.items[0].attachments[0].size,801);
});
test('A local-only calendar is explicitly partial',async()=>{
  const {h}=fake({queryRoamCalendar:undefined,queryCalendar:()=>({result:0,calendar:[1]})});
  const result=await h.calendar({...ids,month:'2026-11'});
  assert.equal(result.partial,true);
  assert.equal(result.source,'local');
});
test('Cold video beyond first text comes from the group range. Native paths and links stay private',async()=>{
  const {h,calls}=fake();
  const out=await h.search({...query,kind:'video'});
  assert.equal(out.ok,true);
  assert.equal(out.local_before,0);
  assert.deepEqual(out.items,[{seq:'101',msg_id:movie.msgId,time:day+101,sender_id:movie.senderUin,nick:'Synthetic',text:'看云',
    local_before:false,attachments:[{kind:'video',index:1,name:'cloud.mp4',size:801}]}]);
  assert(!JSON.stringify(out).includes('private'));
  assert(!JSON.stringify(out).includes('signature'));
  const range=calls.find(c=>c.name==='getMsgsBySeqAndCount');
  assert.deepEqual(range.args[0],{chatType:2,peerUid:group_id,guildId:'0'});
  assert.equal(range.args[1],'100');
  assert.equal(calls.filter(c=>c.name==='queryMsgsWithFilterEx').length,2);
});
test('Handles midnight pointers, duplicate rows, date boundaries, sender and keyword filters',async()=>{
  const past=record(96,[video],{msgTime:String(day-1)});
  const future=record(104,[video],{msgTime:String(day+86400)});
  const {h}=fake({queryMsgsWithFilterEx:()=>list([movie,movie,past,future])});
  const a=await h.search({...query,keyword:'CLOUD.MP4',sender_id:movie.senderUin});
  assert.equal(a.local_before,1);
  assert.deepEqual(a.items.map(x=>[x.seq,x.local_before]),[['101',true]]);
  const b=await h.search({...query,keyword:'boat',kind:'text'});
  assert.deepEqual(b.items.map(x=>x.seq),['100']);
  assert.deepEqual((await h.search({...query,sender_id:'22000001'})).items,[]);
});
test('Custom images survive an empty media category and a received plaintext cannot provide a local path',async()=>{
  const {h}=fake();
  const r=await h.search({...query,kind:'image'});
  assert.equal(r.items[0].attachments[0].name,'drawing.jpg');
  assert.equal((await h.original({...download,path:'C:/other'})).error,'invalid_request');
});
test('Search reads the next slice and discloses uncertainty if requested methods are absent',async()=>{
  const {h}=fake({getMsgsBySeqAndCount:undefined,getMsgsIncludeSelf:(_,id)=>list(id===first.msgId?[movie]:[])});
  const r=await h.search({...query,kind:'video'});
  assert.equal(r.items.length,1);
  assert.equal(r.partial,true);
  assert(r.warnings.includes('getMsgsBySeqAndCount_unsupported'));
});
test('A 64-bit message id remains a string. Pagination uses the group sequence and excludes the previous anchor',async()=>{
  const {h}=fake();
  const p1=await h.search({...query,limit:1});
  assert.equal(p1.items[0].seq,'102');
  assert.equal(p1.more,true);assert.equal(p1.next_before_seq,'102');
  const p2=await h.search({...query,before_seq:p1.next_before_seq});
  assert.deepEqual(p2.items.map(m=>m.seq),['101','100']);
  assert.equal(p2.items[0].msg_id,movie.msgId);
});
test('Malformed body, wrong account or unconfirmed group cannot start a query',async()=>{
  const {calls,h}=fake();
  for(const bad of [{...query,date:'2026-11-31'},{...query,group_id:'0'},{...query,self_id:null},
    {...query,limit:61},{...query,before_seq:-1},{...query,unknown:'anything'},{...query,keyword:'\0'}]){
    assert.equal((await h.search(bad)).error,'invalid_request');
  }
  assert.equal((await h.search({...query,self_id:'21001002'})).error,'session_changed');
  assert.equal((await h.calendar({...ids,month:'2026-11',group_id:'31001002'})).error,'unconfirmed_group');
  assert.equal(calls.length,0);
});
test('Reject private, channel and mixed cross-group records in every path',async()=>{
  for(const m of [other,{...first,peerUin:'31001002'},{...first,chatType:1},{...first,guildId:'123'},{...first,peerUid:null}]){
    const {h}=fake({queryMsgsWithFilterEx:()=>list([first,m])});
    assert.deepEqual(await h.search(query),{ok:false,error:'unconfirmed_group'});
  }
  const {h}=fake({queryPicOrVideoMsgs:()=>list([other])});
  assert.equal((await h.search({...query,kind:'video'})).error,'unconfirmed_group');
});

test('No unconfirmed originals reach the native fetcher',async()=>{
 for(const [val,expected] of [[other,'unconfirmed_group'],[stale,'stale'],[{...movie,recallTime:'1'},'not_found'],
   [first,'not_found'],[{...movie,elements:[video,video]},'not_found']]){
   const {h,fetches}=fake({getSingleMsg:()=>list([val])});
   assert.equal((await h.original(download)).error,expected);assert.equal(fetches.length,0);
 }
 const {h,fetches}=fake({},{maxBytes:800});
 assert.equal((await h.original(download)).error,'too_large');
 assert.equal(fetches.length,0);
});
test('Only a matching sequence, msg_id and element are handed to the trusted local fetcher',async()=>{
 const {h,fetches}=fake();
 const result=await h.original(download);
 assert.deepEqual(result,{ok:true,...download,kind:'video',path:'trusted-copy',size:801,name:'cloud.mp4'});
 assert.equal(fetches.length,1);assert.equal(fetches[0].element,video);assert.equal(fetches[0].message,movie);
 assert.equal(fetches[0].peer.peerUid,group_id);
 assert.equal(fetches[0].guard(),true);
 h.close();assert.equal(fetches[0].guard(),false);
 assert.equal((await h.original(download)).error,'stopped');
});
test('Untrusted error details are not propagated',async()=>{
 const {h}=fake({getSingleMsg:()=>{throw Error('C:/secret')}});
 assert.deepEqual(await h.original(download),{ok:false,error:'native_error'});
 const ff=fake({},{fetchOriginal:()=>{throw Object.assign(Error('C:/secret'),{code:'too_large'})}});
 assert.deepEqual(await ff.h.original(download),{ok:false,error:'too_large'});
});
test('A session change during native fetch, search and calendar is fatal',async()=>{
 const group=fake({},{fetchOriginal:(_,q)=>{group.core.selfInfo.uin='11111';assert.equal(q.guard(),false);return {path:'secret',size:801}}});
 assert.deepEqual(await group.h.original(download),{ok:false,error:'session_changed'});
 const a=fake({queryRoamCalendar:()=>{a.core.context.session={};return {result:0,calendar:[1]}}});
 assert.equal((await a.h.calendar({...ids,month:'2026-11'})).error,'session_changed');
 const b=fake({getMsgsBySeqAndCount:()=>{b.core.selfInfo.uid='changed';return list([first,movie])}});
 assert.equal((await b.h.search(query)).error,'session_changed');
 const denied=fake({},{guard:()=>false});
 assert.equal((await denied.h.search(query)).error,'session_changed');
});
test('Native timeout is distinct from a missing original',async()=>{
 const {h}=fake({getSingleMsg:()=>new Promise(()=>{})},{timeoutMs:10});
 assert.equal((await h.original(download)).error,'timeout');
});
test('Plugin only registers authenticated calendar and search handlers. Shutdown closes stale handlers',async()=>{
 const {core}=fake();
 const routes=new Map(),ctx={core,router:{post:(path,fn)=>routes.set(path,fn)}};
 plugin_init(ctx);
 assert.deepEqual([...routes.keys()],['/calendar','/search']);
 const call=q=>routes.get('/search')({body:q},{json:x=>x});
 assert.equal((await call(query)).ok,true);
 plugin_cleanup(ctx);assert.deepEqual(await call(query),{ok:false,error:'stopped'});
});

test('Element index zero is numeric. Missing IDs, signed IDs and zero IDs never start downloads',async()=>{
 const row={...movie,elements:[video]};
 const {h}=fake({getSingleMsg:()=>list([row])});
 assert.equal((await h.original({...download,index:0})).ok,true);
 assert.equal((await h.original({...download,index:'0'})).error,'invalid_request');
 for(const value of ['0','-9007199254740997',null,Number.MAX_SAFE_INTEGER+1]){
   const bad=fake({getSingleMsg:()=>list([{...row,elements:[{...video,elementId:value}]}])});
   assert.equal((await bad.h.original({...download,index:0})).error,'not_found');
   assert.equal((await bad.h.original({...download,msg_id:value})).error,'invalid_request');
   assert.equal(bad.fetches.length,0);
 }
});
test('Concurrent trusted scopes cannot be merged on a shared service',async()=>{
 const g2='32001001', get=async(p)=>{
   if(p.peerUid===group_id)await new Promise(resolve=>setTimeout(resolve,5));
   return list([{...first,peerUid:p.peerUid,peerUin:p.peerUid,elements:[text('sample-'+p.peerUid)]}]);
 };
 const {core,h}=fake({
   queryMsgsWithFilterEx:(_a,_b,_c,p)=>get(p.chatInfo),
   queryFirstRoamMsg:()=>({result:0,roamDatemsg:{msgSeq:'-1',clientSeq:'-1',msgTime:'-1'}}),
 });
 core.apis.GroupApi.getGroups=()=>[{groupCode:group_id},{groupCode:g2}];
 const [a,b]=await Promise.all([h.search(query),h.search({...query,group_id:g2})]);
 assert.equal(a.items[0].text,'sample-'+group_id);assert.equal(b.items[0].text,'sample-'+g2);
 assert.equal(a.group_id,group_id);assert.equal(b.group_id,g2);
});
test('A native sequence result outside the requested day cannot be exposed',async()=>{
 const {h}=fake({
   queryFirstRoamMsg:()=>({result:0,roamDatemsg:{msgTime:String(day+86400),msgSeq:'199'}}),
   getSingleMsg:()=>{throw Error('unexpected call')},
 });
 const r=await h.search(query);
 assert(r.partial);assert(r.warnings.includes('queryFirstRoamMsg_invalid_reply'));assert.deepEqual(r.items,[]);
});

test('Uploaded movies are discoverable as videos and remain native file attachments',async()=>{
 const uploaded=record(110,[{elementType:3,elementId:'778',fileElement:{fileName:'clip.MP4',fileSize:'1101'}}]);
 const {h}=fake({getMsgsBySeqAndCount:()=>list([uploaded])});
 const out=await h.search({...query,kind:'video'});
 assert.deepEqual(out.items.map(m=>m.attachments[0]),[{kind:'file',index:0,name:'clip.MP4',size:1101}]);
});
test('A missing day anchor and an ambiguous sentinel cannot claim complete coverage',async()=>{
 const {h}=fake({getSingleMsg:noData});
 const p=await h.search(query);
 assert(p.partial);assert(p.items.length>0);
 const other=fake({queryFirstRoamMsg:()=>({result:0,roamDatemsg:{msgSeq:'-1',clientSeq:'17',msgTime:String(day)}})});
 assert((await other.h.search(query)).partial);
});
test('Native page boundary remains partial even when an out-of-day record is removed',async()=>{
 const rows=Array.from({length:59},(_,i)=>record(100+i,[text('day sample')]));
 rows.push(record(159,[text('excluded')],{msgTime:String(day+86400)}));
 const {h}=fake({queryMsgsWithFilterEx:()=>list(rows)});
 const out=await h.search({...query,limit:60});
 assert(out.partial);assert.equal(out.items.length,59);assert(!JSON.stringify(out).includes('excluded'));
});

for(const inclusive of [true,false])test('Cold day discovers a video beyond the first 60 in one extra page, inclusive='+inclusive,async()=>{
 const index=inclusive?60:61;
 const rows=Array.from({length:index+1},(_,i)=>record(100+i,i===index?[video]:[text('first page')]));
 const {h,calls}=fake({
   getMsgsBySeqAndCount:(_,seq,count)=>list(rows.filter(r=>inclusive?+r.msgSeq>=+seq:+r.msgSeq>+seq).slice(0,count))
 });
 const r=await h.search({...query,kind:'video'});
 assert.deepEqual(r.items.map(m=>m.seq),[String(100+index)]);
 assert(r.partial);
 assert.equal(calls.filter(c=>c.name==='getMsgsBySeqAndCount').length,2);
});
test('One extra page stays bounded if QQ repeats a full page',async()=>{
 const rows=Array.from({length:60},(_,i)=>record(100+i,[text('loop')]));
 const {h,calls}=fake({getMsgsBySeqAndCount:()=>list(rows)});
 const r=await h.search({...query,kind:'video'});
 assert.deepEqual(r.items,[]);assert(r.partial);
 assert.equal(calls.filter(c=>c.name==='getMsgsBySeqAndCount').length,2);
});
