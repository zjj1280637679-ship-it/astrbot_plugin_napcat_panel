// Authenticated, ephemeral loopback only. No commands, arbitrary IPC or credentials in tool results.
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import { randomBytes,createHmac,timingSafeEqual } from 'node:crypto';
import {createHistory} from './index.mjs';

export async function serve(root, current, dependencies={}) {
  if(!path.isAbsolute(root)||fs.realpathSync(root)!==path.resolve(root))throw Error('invalid_root');
  const inbox=path.join(root,'native_inbox');
  fs.mkdirSync(inbox,{recursive:true});
  if(fs.realpathSync(inbox)!==inbox)throw Error('invalid_inbox');
  const secret=randomBytes(32);
  const replay=new Map(), file=path.join(root,'.napcat_history.json');
  const methods=new Map([['/calendar','calendar'],['/search','search'],['/original','original']]);
  let pending=0,ready=true,desc='';
  const mac=(part,url,nonce,body)=>createHmac('sha256',secret).update(part+'\n'+url+'\n'+nonce+'\n').update(body).digest('hex');
  const server=http.createServer({requestTimeout:12000,headersTimeout:5000},async(req,res)=>{
    function stop(status){res.writeHead(status,{'Connection':'close'});res.end()}
    const url=req.url,header=req.headers,now=Math.floor(Date.now()/1000);
    const nonce=header['x-history-nonce'],auth=header['x-history-auth'];
    if(req.method!=='POST'||!methods.has(url)||header.origin||header.host!=='127.0.0.1:'+server.address()?.port||
       !/^\d{10}\.[a-f0-9]{32}$/.test(nonce)||Math.abs(+nonce.slice(0,10)-now)>30||
       !/^[a-f0-9]{64}$/.test(auth)||!(+header['content-length']>0&&+header['content-length']<=4096))return stop(403);
    let handler,accepted=false;
    try{
      const chunks=[];for await(const c of req)chunks.push(c);
      const raw=Buffer.concat(chunks);
      if(!timingSafeEqual(Buffer.from(auth),Buffer.from(mac('req',url,nonce,raw))))return stop(403);
      for(const [id,until] of replay)if(until<now)replay.delete(id);
      if(replay.has(nonce)||replay.size>=1024)return stop(403);
      replay.set(nonce,now+62);
      const body=JSON.parse(raw);
      function reply(data){
        let bytes=Buffer.from(JSON.stringify(data));
        if(bytes.length>2097152)bytes=Buffer.from('{"ok":false,"error":"too_large"}');
        res.writeHead(200,{'Content-Type':'application/json','Cache-Control':'no-store','Content-Length':bytes.length,
                            'X-History-Auth':mac('res',url,nonce,bytes)});
        res.end(bytes);
      }
      const core=current(),session=core?.context?.session;
      if(!ready||!session)return reply({ok:false,error:'not_ready'});
      if(pending>=6)return reply({ok:false,error:'busy'});
      accepted=true;pending++;
      const guard=()=>ready&&!res.destroyed&&current()===core&&core.context.session===session;
      handler=createHistory(core,{...dependencies,guard});
      const result=await handler[methods.get(url)](body);
      if(!guard() || result.ok && (String(core.selfInfo.uin)!==result.self_id||core.selfInfo.online===false))return reply({ok:false,error:'session_changed'});
      reply(result);
    } catch { if(!res.headersSent)stop(400);else res.end(); }
    finally {handler?.close();if(accepted)pending--;}
  });
  await new Promise((yes,no)=>{server.once('error',no);server.listen(0,'127.0.0.1',yes)});
  server.unref();
  const cleanup=()=>{try{if(fs.readFileSync(file,'utf8')===desc)fs.unlinkSync(file)}catch{}};
  try{
    desc=JSON.stringify({v:1,pid:process.pid,port:server.address().port,key:secret.toString('hex')});
    const next=file+'.'+process.pid+'.new';
    fs.writeFileSync(next,desc,{mode:0o600,flag:'wx'});
    fs.renameSync(next,file);
    process.once('exit',cleanup);
  }catch(err){server.close();throw err}
  return ()=>{ready=false;process.off('exit',cleanup);cleanup();server.close();server.closeAllConnections?.()};
}

// Only a live instance of the archive requests a listener. No port or credential
// is persisted by the panel. A late install, plugin reload or QQ relogin is safe.
function registration(root) {
  try {
    const marker = path.join(root, '.napcat_history.active');
    const st = fs.lstatSync(marker);
    if (!st.isFile() || st.nlink !== 1 || st.size > 64 ||
        path.relative(root, fs.realpathSync(root)) || path.relative(marker,fs.realpathSync(marker))) return;
    const value = fs.readFileSync(marker,'utf8');
    if (!/^[1-9]\d{0,9}:[a-f0-9]{32}$/.test(value)) return;
    const pid = Number(value.split(':')[0]);
    if (!Number.isSafeInteger(pid) || pid > 0x7fffffff) return;
    process.kill(pid, 0); // Existence check only. No signal is sent.
    return value;
  } catch { return; }
}

export function watchArchive(runtime, root) {
  let close, active, busy=false, stopped=false;
  const current=()=>runtime.getQQLoginStatus()?runtime.getOneBotContext()?.core:null;
  const file=path.join(root,'.napcat_history.json');
  function clear() {
    close?.();
    active=close=undefined;
  }
  async function watch() {
    if (busy || stopped) return;
    busy=true;
    try {
      const user = current() && registration(root);
      if (!user || user!==active || !fs.existsSync(file)) clear();
      if (!user || close) return;
      const allowed=()=>!stopped && registration(root)===user ? current() : null;
      const next=await serve(root,allowed);
      if (!allowed()) return next();
      close=next;
      active=user;
    } catch { clear(); }
    finally { busy=false; }
  }
  const t=setInterval(watch,2000);
  t.unref();
  void watch();
  return ()=>{ stopped=true;clearInterval(t);clear(); };
}

export function startBridge(runtime) {
  const inbox=process.env.ASTRBOT_ARCHIVE_INBOX;
  if (!inbox || !path.isAbsolute(inbox) || path.basename(inbox)!=='native_inbox') return;
  if (![process.env.NAPCAT_WORKER_PROCESS,process.env.NAPCAT_DISABLE_MULTI_PROCESS].includes('1')) return;
  return watchArchive(runtime,path.dirname(inbox));
}
