// Run in an isolated Chromium test context. Supply Playwright in NODE_PATH.
import { test } from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
const {chromium}=createRequire(import.meta.url)("playwright");
const dashboard=path.resolve(import.meta.dirname,"..","views","dashboard");
const manifest=readFileSync(new URL("../metadata.yaml", import.meta.url),"utf8");
const version=manifest.match(/^version:\s*["']?(\d+\.\d+\.\d+)["']?\s*$/m)?.[1];
assert.ok(version, "metadata.yaml must contain a version");

test("one sidebar switches between console and archive controls", async t=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_PATH || undefined});
  t.after(()=>browser.close());
  const page=await browser.newPage({viewport:{width:1120,height:960}});
  const actions=[],errors=[];
  page.on("pageerror",e=>errors.push(e.message));
  page.setDefaultTimeout(4500);
  let loaded=true, ok=true, tickets=0, reads=0, active=true;
  const cfg={cache_record:true,cache_file:true,cache_video:true,cache_image:true,
             paused:false, max_file_mib:64,cache_mib:512,group_archive:true,allow_delegation:false};
  const record={
    config:cfg,version,cache_bytes:1697356015,pinned_bytes:1024,rooms:24,
    pending:3,running:2,messages:18475,skipped:0,last_event:1795840133,
    counts:Object.fromEntries(["image","video","record","file"].map((k,i)=>[k,{
        indexed:[3508,109,45,87][i],cached:[3479,94,40,79][i],pinned:i,pending:i===0?0:1,failed:i%3
    }])),
    reasons:{unavailable:1,expired:2},
    bridge:{state:"ready",methods:["calendar","search","original"],last_ok:0}
  };
  await page.route("**/*",async route=>{
    const req=route.request(),u=new URL(req.url()),name=u.pathname.split("/").pop();
    if(u.host==="panel.invalid"){
      if (!name) return route.fulfill({contentType:"text/html",body:
        '<style>*{margin:0;border:0}</style><iframe id="parent" width="100%" height="100%" sandbox="allow-scripts allow-forms" src="/index.html"></iframe>'});
      if(name==="local_auth.js")return route.fulfill({contentType:"application/javascript",body:
        'window.__NAPCAT_CTRL_BASE__="http://127.0.0.1:28992";window.__NAPCAT_CTRL_TOKEN__="fixture"'});
      if(["index.html","panel.js","panel.css","nap.svg"].includes(name))
        return route.fulfill({path:path.join(dashboard,name)});
      return route.abort();
    }
    if(u.host!=="127.0.0.1:28992")return route.abort();
    const headers={"Access-Control-Allow-Origin":"null","Access-Control-Allow-Headers":"Content-Type, X-NapCat-Ctrl-Token","Access-Control-Allow-Methods":"GET, POST, OPTIONS"};
    if(req.method()==="OPTIONS")return route.fulfill({headers,status:204});
    const send=json=>route.fulfill({headers,json});
    if(name==="status")return send({ok:true,installed:active,online:active,qq:"signed_in",bot:"connected",
                                    history:"restart",port:6199,can_link:false,job:{phase:"idle"}});
    if(name==="session_ticket")return send({ok:true,ticket:"fixture"+(++tickets)});
    if(name==="enter")return route.fulfill({headers,contentType:"text/html",body:"<h1>test console</h1>"});
    if(name==="releases")return send({ok:true,choices:[],windows:true});
    if(name==="archive"){
      assert.equal(req.headers()["x-napcat-ctrl-token"],"fixture");
      if(req.method()==="POST"){
        const delta=req.postDataJSON();actions.push(delta);
        if(!ok)return route.fulfill({headers,status:503,json:{ok:false,error:"写入未确认"}});
        if(delta.defaults){
          assert.deepEqual(Object.keys(delta).sort(),["defaults","expected"]);
          assert.deepEqual(delta.expected,{group_archive:cfg.group_archive,allow_delegation:cfg.allow_delegation});
          Object.assign(cfg,delta.defaults);
        } else Object.assign(cfg,delta);
      }else reads++;
      return send(loaded ? {ok:true,archive:record} : {ok:true,archive:null,state:"offline"});
    }
    return route.abort();
  });
  const p=page.frameLocator("#parent"),get=id=>p.locator("#"+id);
  await page.goto("http://panel.invalid/");
  await p.frameLocator("#ncFrame").getByText("test console").waitFor();
  assert.equal(reads,0);
  assert(await get("historyRestart").isVisible());
  await get("archiveToggle").click();
  await get("archiveContents").waitFor();
  assert.equal(tickets,1);
  assert.match(await get("aBridge").innerText(), /通道已验证/);
  assert.match(await get("historyRestart").innerText(), /重启 NapCat 后生效/);
  assert.match(await get("aLast").innerText(), /尚无成功/);
  assert.match(await get("archiveTime").innerText(), /最近收录/);
  assert.doesNotMatch(await get("archiveView").innerText(), /档案库 \d|安装或启用|配套版本/);
  assert.equal((await p.locator("footer").innerText()).split("\n")[0], `NapCat 猫窝 · ${version}`);
  assert.equal((await get("aMessages").innerText()).replaceAll(",",""),"18475");
  assert.match(await get("aReasons").innerText(), /来源不可用 1/);
  const view=page.frame({url:"http://panel.invalid/index.html"});
  for(const width of [1120,820,710,560,486,465,390,320]){
    await page.setViewportSize({width,height:960});
    await view.waitForFunction(w=>window.innerWidth===w,width);
    const bounds=await view.evaluate(()=>({width:document.documentElement.scrollWidth,
      table:document.querySelector("table").getBoundingClientRect().right,
      toggles:[...document.querySelectorAll('.aSwitch')].map(el=>el.getBoundingClientRect().height)}));
    assert(bounds.width<=width && bounds.table<=width && bounds.toggles.every(h=>h>=40),JSON.stringify({width,bounds}));
    if (process.env.ARCHIVE_PREVIEW && [1120,390].includes(width)) {
      await p.locator(".archiveGuide summary").click();
      await view.evaluate(()=>window.scrollTo(0,0));
      const height=await view.evaluate(()=>document.documentElement.scrollHeight);
      await page.setViewportSize({width,height});
      await view.waitForFunction(h=>window.innerHeight===h,height);
      await view.evaluate(async ()=>{
        await document.fonts.ready;
        await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
      });
      await page.screenshot({animations:"disabled",path:path.join(import.meta.dirname,"preview-"+width+".png")});
      await p.locator(".archiveGuide summary").click();
    }
  }
  await page.setViewportSize({width:1024,height:860});
  for(const key of ["cache_record","cache_file","cache_image","cache_video"]){
    await get(key).click();
    await p.locator("#"+key+'[aria-checked="false"]').waitFor();
    assert.deepEqual(actions.at(-1),{[key]:false});
  }
  assert.match(await get("aMode").innerText(), /未启用/);
  await get("aPause").click();await get("aPause").getByText("恢复取件").waitFor();
  await get("aPause").click();await get("aPause").getByText("暂停取件").waitFor();
  assert.deepEqual(actions.slice(-2),[{paused:true},{paused:false}]);
  await get("aQuota").fill("304");
  await get("aMax").fill("1025");
  await get("aSave").click();
  assert.equal(actions.length,6);
  await get("aMax").fill("16");
  await get("archiveRefresh").click();
  await p.locator("#archiveRefresh:enabled").waitFor();
  assert.equal(await get("aQuota").inputValue(),"304");
  await get("aSave").click();
  await p.locator("#aQuota:enabled").waitFor();
  assert.deepEqual(actions.at(-1),{cache_mib:304,max_file_mib:16});
  assert(await get("aSave").isDisabled());
  record.bridge.state="unavailable";record.skipped=2;
  await get("archiveRefresh").click();
  await get("aBridge").getByText("暂不可用").waitFor();
  assert.match(await get("archiveNotice").innerText(), /2 个会话/);
  ok=false;
  await get("cache_image").click();
  await get("archiveNotice").getByText("写入未确认").waitFor();
  assert(await get("archiveContents").isHidden());
  loaded=false;
  await get("archiveRefresh").click();
  await get("archiveNotice").getByText("猫窝收件暂未就绪",{exact:false}).waitFor();
  await get("consoleToggle").click();
  assert(await get("console").isVisible());
  assert.equal(tickets,1);
  loaded=true;active=false;
  await page.reload();await get("home").waitFor();
  assert(await get("historyRestart").isHidden());
  await get("archiveToggle").click();
  await get("archiveContents").waitFor();
  assert.equal(await get("aQuota").inputValue(),"304");
  await get("consoleToggle").click();
  assert(await get("home").isVisible());
  assert.equal(tickets,1);assert.equal(actions.length,8);
  // Permissions are intrinsic to the local engine. Drafts never travel as cache writes.
  ok=true;
  await get("archiveToggle").click();
  await p.locator(".archiveGuide summary").click();
  await p.locator("#aDelegate:enabled").waitFor();
  assert(await get("aGroup").isChecked());
  assert.equal(await get("aDelegate").isChecked(),false);
  assert(await get("aSaveDefaults").isDisabled());
  await get("aDelegate").check();
  assert(await get("aSaveDefaults").isEnabled());
  await get("archiveRefresh").click();
  await p.locator("#aSaveDefaults:enabled").waitFor();
  assert(await get("aDelegate").isChecked());
  await get("archiveToggle").click();
  await get("archiveToggle").click();
  await p.locator("#aDelegate:enabled").waitFor();
  assert.equal(await get("aDelegate").isChecked(),false);
  assert(await get("aSaveDefaults").isDisabled());
  assert.equal(actions.length,8);
  await get("aDelegate").check();
  await get("cache_image").click();
  await p.locator("#aSaveDefaults:enabled").waitFor();
  assert.deepEqual(actions.at(-1),{cache_image:true});
  assert.equal(cfg.allow_delegation,false);
  await get("aSaveDefaults").click();
  await p.locator("#aDelegate:enabled").waitFor();
  assert.equal(actions.length,10);
  assert.deepEqual(actions.at(-1),{
    expected:{group_archive:true,allow_delegation:false},
    defaults:{group_archive:true,allow_delegation:true}
  });
  assert.equal(cfg.allow_delegation,true);
  assert(await get("aSaveDefaults").isDisabled());
  assert.match(await get("aPolicy").innerText(), /取件允许/);
  await get("aGroup").uncheck();
  cfg.allow_delegation=false;
  await get("archiveRefresh").click();
  await p.locator("#aGroup:enabled").waitFor();
  assert(await get("aGroup").isChecked());
  assert.equal(await get("aDelegate").isChecked(),false);
  assert(await get("aSaveDefaults").isDisabled());
  assert.match(await get("aDraft").innerText(), /在别处/);
  cfg.group_archive=false;
  cfg.allow_delegation=true;
  await get("archiveRefresh").click();
  await p.locator("#aGroup:enabled").waitFor();
  assert.match(await get("aPolicy").innerText(), /待归档开启后生效/);
  cfg.group_archive=true;
  cfg.allow_delegation=false;
  await get("archiveRefresh").click();
  await p.locator("#aGroup:enabled").waitFor();
  ok=false;
  await get("aGroup").uncheck();
  await get("aSaveDefaults").click();
  await get("archiveNotice").getByText("写入未确认").waitFor();
  assert(await get("archiveContents").isHidden());
  assert.equal(cfg.group_archive,true);
  assert.equal(actions.length,11);
  assert.deepEqual(errors,[]);
});
