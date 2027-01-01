// Read-only QQNT group history. No background sync, browser session or global search.
import {fetchOriginal} from './origin.mjs';

const DAY = 86400;
const PAGE = 60;
const instances = new WeakMap();
const decimal = value => (typeof value === 'string' || Number.isSafeInteger(value))
  && /^[1-9]\d{0,19}$/.test(String(value)) ? String(value) : '';
const seqOf = value => Number(decimal(value)) <= 0xffffffff ? decimal(value) : '';
const dateOf = time => new Date((time + 8 * 3600) * 1000).toISOString().slice(0, 10);
const keyOf = r => String(r.msgSeq) + '/' + String(r.msgTime);
const fail = code => ({ok:false, error:code});
class Stop extends Error { constructor(code) { super(code); this.code=code; } }
function requireThat(value, code='invalid_request') {
  if (!value) throw new Stop(code);
}

function startOf(date) {
  requireThat(typeof date==='string' && /^20\d\d-\d\d-\d\d$/.test(date));
  const t = Date.parse(date+'T00:00:00+08:00') / 1000;
  requireThat(Number.isFinite(t) && dateOf(t)===date && t<=Date.now()/1000);
  return t;
}

function contentOf(m) {
  return m.elements.map(e=>e?.elementType===1 && typeof e.textElement?.content==='string'
    ? e.textElement.content : '').join('').replace(/\0/g,'');
}

function descriptor(element,index,seq) {
  const types = {2:['image','picElement'],3:['file','fileElement'],5:['video','videoElement']};
  const type = types[element?.elementType];
  if (!Array.isArray(type)) return;
  const [kind,property] = type;
  const payload = element[property];
  if (!payload || typeof payload!=='object' || payload.isFlashPic || element.isFlashPic) return;
  const raw = typeof payload.fileName==='string' ? payload.fileName : '';
  const file = raw.split(/[?#]/)[0].split(/[\\/]/).at(-1).replace(/[\u0000-\u001f\u007f:]/g,'').trim();
  const name = file && !/^\.+$/.test(file) ? file.slice(0,180) : kind+'-'+seq+'-'+index;
  const size = Number(decimal(payload.fileSize));
  const md5=payload[{image:'md5HexStr',file:'fileMd5',video:'videoMd5'}[kind]];
  const result={index,kind,name,size:Number.isSafeInteger(size)?size:0};
  if(typeof md5==='string' && /^[a-f\d]{32}$/i.test(md5) && !/^0+$/.test(md5))result.md5=md5.toLowerCase();
  return result;
}

function project(m,local,query) {
  const seq=seqOf(m.msgSeq), sender_id=decimal(m.senderUin);
  if (query.sender && query.sender!==sender_id) return;
  const attachments=m.elements.map((e,i)=>descriptor(e,i,seq)).filter(Boolean);
  const text=contentOf(m);
  if(query.kind==='text' && !text.trim()) return;
  // Some clients send videos as files. Preserve the actual attachment kind for the importer.
  if(!['all','text'].includes(query.kind) && !attachments.some(a=>a.kind===query.kind ||
    (query.kind==='video' && a.kind==='file' && /\.(?:mp4|m4v|webm|mov|avi|mpeg|mpg|mkv)$/i.test(a.name)))) return;
  if(!text.trim() && !attachments.length) return;
  if(query.keyword && ![text,...attachments.map(a=>a.name)].some(s=>s.toLowerCase().includes(query.keyword))) return;
  const nick = [m.sendMemberName,m.sendNickName].find(v=>typeof v==='string' && v.trim()) || '';
  return {seq,msg_id:decimal(m.msgId),time:Number(m.msgTime),sender_id,nick:nick.slice(0,80),
    text:text.slice(0,800),attachments,local_before:local.has(keyOf(m))};
}

function parse(op,body) {
  const keys = {
    calendar:['month'],
    search:['date','kind','keyword','sender_id','limit','before_seq'],
    original:['seq','msg_id','index']
  };
  requireThat(body && typeof body==='object' && !Array.isArray(body));
  requireThat(Object.keys(body).every(k=>['self_id','group_id',...keys[op]].includes(k)));
  const self_id=decimal(body.self_id), group_id=seqOf(body.group_id);
  requireThat(self_id && group_id);
  const ids={self_id,group_id};
  if (op==='calendar') {
    requireThat(typeof body.month==='string');
    const start=startOf(body.month+'-01');
    const end=startOfMonthAfter(start);
    return {...ids,month:body.month,start,end};
  }
  if(op==='original'){
    const seq=seqOf(body.seq),msg_id=decimal(body.msg_id),index=body.index;
    requireThat(seq && msg_id && Number.isSafeInteger(index) && index>=0);
    return {...ids,seq,msg_id,index};
  }
  const {date,kind='all',keyword='',sender_id,limit=10,before_seq}=body;
  const start=startOf(date), sender=decimal(sender_id), before=seqOf(before_seq);
  requireThat(['all','text','image','file','video'].includes(kind));
  requireThat(Number.isInteger(limit) && limit>0 && limit<=PAGE);
  requireThat(typeof keyword==='string' && keyword.length<=128 && !keyword.includes('\0'));
  requireThat((sender_id===undefined || sender) && (before_seq===undefined || before));
  return {...ids,date,start,end:start+DAY,kind,sender,limit,before,keyword:keyword.trim().toLowerCase()};
}

function startOfMonthAfter(t) {
  const d=new Date((t + 8*3600)*1000);
  return Date.UTC(d.getUTCFullYear(),d.getUTCMonth()+1,1)/1000 - 8*3600;
}

function sameGroup(m,group) {
  return m?.chatType===2 && decimal(m.peerUid)===group
    && (m.peerUin==null || m.peerUin===0 || m.peerUin==='0' || decimal(m.peerUin)===group)
    && (m.guildId==null || m.guildId==='' || m.guildId==='0' || m.guildId===0);
}
function usable(m) {
  return seqOf(m.msgSeq) && decimal(m.msgId) && Number.isSafeInteger(Number(m.msgTime))
    && +m.msgTime>0 && +m.msgTime<4294967296 && Array.isArray(m.elements)
    && (m.recallTime==null || m.recallTime==='' || m.recallTime==='0' || m.recallTime===0);
}
function replyOf(raw) {
  const r=raw?.msgsRsp ?? (typeof raw?.result==='object' ? raw.result : raw);
  const code=r?.resultCode ?? r?.result;
  requireThat(code!=null,'invalid_reply');
  requireThat(code===0 || code==='0','native_error');
  return r;
}
async function bounded(promise,ms) {
  let timer;
  try {
    return await Promise.race([promise,new Promise((_,reject)=>{
      timer=setTimeout(()=>reject(new Stop('timeout')),ms);
    })]);
  }finally{ clearTimeout(timer); }
}

async function calendar(q,ctx) {
  const reference=Math.min(Math.floor(Date.now()/1000),q.end-1);
  let source='roam',bitmap;
  for(const method of ['queryRoamCalendar','queryCalendar']) {
    try{
      const result=await ctx.msg(method,ctx.peer,String(reference));
      requireThat(Array.isArray(result.calendar) && result.calendar.length,'invalid_reply');
      bitmap=result.calendar[0];
      requireThat(Number.isInteger(bitmap) && bitmap>=0 && bitmap<=0x7fffffff,'invalid_reply');
      break;
    }catch(e) {
      if(method==='queryCalendar' || !['unsupported','native_error','invalid_reply'].includes(e.code)) throw e;
      source='local';
    }
  }
  const days=[];
  for(let t=q.start,i=0;t<q.end && t<=reference;t+=DAY,i++){
    if((bitmap>>>i)&1) days.push(dateOf(t));
  }
  return {month:q.month,days,source,partial:source!=='roam'};
}

async function search(q,ctx) {
  const {peer,msg}=ctx;
  const local=new Set(),found=new Map(),warnings=new Set();
  const filter={chatInfo:peer,filterMsgType:[],filterSendersUid:[],filterSubsAndRemind:[],
    filterMsgFromTime:String(q.start-1),filterMsgToTime:String(q.end),
    pageLimit:PAGE,isReverseOrder:false,isIncludeCurrent:true};
  const media=['image','video'].includes(q.kind);
  let ceiling=false,tail=false,head=false,initial=false;
  const note=(method,err)=>{
    if(!['unsupported','native_error','timeout','invalid_reply'].includes(err.code))throw err;
    warnings.add(method+'_'+err.code);
  };
  async function collect(method,args,opts={}){
    let raw;
    try{
      raw=(await msg(method,...args)).msgList;
      requireThat(Array.isArray(raw),'invalid_reply');
    }catch(e){note(method,e);return []}
    const rows=[];
    for(const m of raw){
      requireThat(sameGroup(m,q.group_id),'unconfirmed_group');
      if(!usable(m))continue;
      const time=+m.msgTime;
      if(time>=q.end){tail=true;continue}
      if(time<q.start){head=true;continue}
      if(q.before && +m.msgSeq>=+q.before)continue;
      if(opts.exact && String(m.msgSeq)!==opts.exact)continue;
      const key=keyOf(m);
      if(opts.initial)local.add(key);
      if(!found.has(key) || !opts.media)found.set(key,m);
      rows.push(m);
    }
    if(opts.initial)initial=true;
    if(raw.length>=PAGE)ceiling=true;
    return rows;
  }
  const readDay=init=>collect('queryMsgsWithFilterEx',['0','0',q.before||'0',filter],{initial:init});
  await readDay(true);
  let anchor='',direct;
  if(!q.before) {
    try{
      const r=await msg('queryFirstRoamMsg',peer,String(q.start));
      const p=r.roamDatemsg??r.roamDateMsg;
      requireThat(p && p.msgSeq!=null,'invalid_reply');
      if(String(p.msgSeq)==='-1') {
        requireThat(String(p.msgTime)==='-1' && String(p.clientSeq)==='-1','invalid_reply');
      } else {
        requireThat(seqOf(p.msgSeq) && Number(p.msgTime)>=q.start && Number(p.msgTime)<q.end,'invalid_reply');
        anchor=seqOf(p.msgSeq);
      }
    }catch(e){note('queryFirstRoamMsg',e)}
    if(anchor){
      [direct]=await collect('getSingleMsg',[peer,anchor],{exact:anchor});
      // Move towards newer records from the first sequence. The service can return neighbours
      // on either side, so never use the request arguments as proof of the returned date.
      let near=await collect('getMsgsBySeqAndCount',[peer,anchor,PAGE,false,true]);
      if(direct && !tail && !near.some(m=>+m.msgSeq>+anchor)){
        near=await collect('getMsgsIncludeSelf',[peer,String(direct.msgId),PAGE,false]);
      }
      if(ceiling && !tail){
        // QQNT may omit the anchor. Reuse the final seen sequence so neither native
        // convention skips the boundary record. collect() deduplicates an inclusive anchor.
        const last=near.reduce((high,m)=>Math.max(high,+m.msgSeq),+anchor);
        if(last>+anchor)await collect('getMsgsBySeqAndCount',[peer,String(last),PAGE,false,true]);
      }
      await readDay(false);
    }
  }else if(+q.before>1){
    await collect('getMsgsBySeqAndCount',[peer,String(+q.before-1),PAGE,true,true]);
  }
  if(media)await collect('queryPicOrVideoMsgs',['0','0','0',{...filter,isIncludeCurrent:false}],{media:true});
  if(!found.size&&!initial)throw new Stop('unavailable');
  const ordered=[...found.values()].sort((a,b)=>+b.msgSeq-+a.msgSeq);
  const all=ordered.map(m=>project(m,local,q)).filter(Boolean);
  const items=all.slice(0,q.limit);
  const endSeq=items.at(-1)?.seq || seqOf(ordered.at(-1)?.msgSeq);
  // A full page may include neighbouring days. A verified continuous sequence
  // back to midnight gives no useful older cursor, even if completeness is unknown.
  const firstSpan=Number(endSeq)-Number(anchor)+1;
  const coveredStart=direct && firstSpan>0 && firstSpan<=found.size
    && new Set(ordered.filter(m=>+m.msgSeq>=+anchor && +m.msgSeq<=+endSeq).map(m=>+m.msgSeq)).size===firstSpan;
  const more=all.length>items.length || !!(ceiling && !head && endSeq && !coveredStart && +endSeq>1);
  const partial=warnings.size>0 || ceiling || !!(anchor && !direct);
  return {date:q.date,items,more,next_before_seq:more?endSeq:null,partial,
    source:anchor?'roam':q.before?'sequence':'local',local_before:initial?local.size:null,
    warnings:[...warnings]};
}

const fetchErrors = new Set(['not_found','unavailable','too_large','size_mismatch','invalid_media',
  'download_failed','expired','timeout','session_changed','unsupported','invalid_path','checksum_mismatch']);
async function original(q,ctx,core,options) {
  const {peer,msg,guard,check}=ctx;
  const {msgList}=await msg('getSingleMsg',peer,q.seq);
  requireThat(Array.isArray(msgList),'invalid_reply');
  requireThat(msgList.every(m=>sameGroup(m,q.group_id)),'unconfirmed_group');
  const rows=msgList.filter(m=>seqOf(m.msgSeq)===q.seq);
  requireThat(rows.length===1,'not_found');
  const message=rows[0];
  requireThat(decimal(message.msgId)===q.msg_id,'stale');
  requireThat(usable(message),'not_found');
  const element=message.elements[q.index],file=descriptor(element,q.index,q.seq);
  requireThat(file && decimal(element.elementId),'not_found');
  requireThat(message.elements.filter(e=>String(e?.elementId)===String(element.elementId)).length===1,'not_found');
  const limit=options.maxBytes??(64*1024*1024);
  requireThat(Number.isSafeInteger(limit)&&limit>0 && file.size<=limit,'too_large');
  const fetch=options.fetchOriginal??fetchOriginal;
  check();
  let out;
  try{out=await fetch(core,{peer,message,element,limit,guard})}
  catch(e){throw new Stop(fetchErrors.has(e?.code)?e.code:'download_failed')}
  check();
  requireThat(typeof out?.path==='string' && out.path && Number.isSafeInteger(out.size) && out.size>0,'invalid_media');
  requireThat(out.size<=limit,'too_large');
  requireThat(!file.size || file.size===out.size,'size_mismatch');
  return {seq:q.seq,msg_id:q.msg_id,index:q.index,kind:file.kind,path:out.path,size:out.size,name:file.name};
}

export function createHistory(core,options={}) {
  let closed=false;
  async function request(op,body){
    let check=()=>requireThat(!closed,'stopped');
    try{
      check();
      const q=parse(op,body);
      const session=core?.context?.session;
      const uid=core?.selfInfo?.uid;
      const peer={chatType:2,peerUid:q.group_id,guildId:'0'};
      requireThat(session && decimal(core.selfInfo?.uin),'not_ready');
      const guard=()=>!closed && core.context?.session===session && core.selfInfo?.uid===uid
        && decimal(core.selfInfo?.uin)===q.self_id && core.selfInfo?.online!==false
        && (!options.guard || options.guard()===true);
      check=()=>requireThat(guard(),closed?'stopped':'session_changed');
      check();
      const service=session.getMsgService?.();
      async function call(owner,method,args){
        check();
        requireThat(typeof owner?.[method]==='function','unsupported');
        try{
          const value=await bounded(owner[method](...args),options.timeoutMs??6500);
          check();
          return value;
        }catch(e){check();throw e instanceof Stop?e:new Stop('native_error')}
      }
      // The QQ calendar reply contains only a bitmap. Confirm membership for this request.
      const groups=await call(core.apis?.GroupApi,'getGroups',[false]);
      requireThat(Array.isArray(groups)&&groups.some(g=>decimal(g?.groupCode)===q.group_id),'unconfirmed_group');
      const msg=async(method,...args)=>replyOf(await call(service,method,args));
      const ctx={msg,peer,check,guard};
      const data=op==='calendar'?await calendar(q,ctx):op==='search'?await search(q,ctx):await original(q,ctx,core,options);
      check();
      return {ok:true,self_id:q.self_id,group_id:q.group_id,...data};
    }catch(e){
      return fail(e instanceof Stop?e.code:'native_error');
    }
  }
  return {
    calendar:body=>request('calendar',body),
    search:body=>request('search',body),
    // The trusted local adapter consumes this path. It is never a public plugin route.
    original:body=>request('original',body),
    close(){closed=true}
  };
}

export function plugin_init(ctx){
  plugin_cleanup(ctx);
  const core=ctx.core;
  const api=createHistory(core,{guard:()=>core===ctx.core});
  instances.set(ctx,api);
  for(const method of ['calendar','search']){
    ctx.router.post('/'+method,async(req,res)=>{
      res.setHeader?.('Cache-Control','no-store');
      const session=core.context?.session,uid=core.selfInfo?.uid;
      const result=await api[method](req.body);
      if(instances.get(ctx)!==api)return res.json(fail('stopped'));
      if(result.ok && (ctx.core!==core || session!==core.context?.session || uid!==core.selfInfo?.uid
        || decimal(core.selfInfo?.uin)!==result.self_id || core.selfInfo?.online===false)) {
        return res.json(fail('session_changed'));
      }
      return res.json(result);
    });
  }
}

export function plugin_cleanup(ctx){
  instances.get(ctx)?.close();
  instances.delete(ctx);
}
