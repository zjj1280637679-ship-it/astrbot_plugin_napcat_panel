"use strict";
const $ = id => document.getElementById(id);
const icon = name => '<svg aria-hidden="true"><use href="#' + name + '"/></svg>';
const sources = ["official","archive","recovery"];
const names = {official:"NapNeko 官方发布", archive:"XingYunStar 社区存档", recovery:"猫窝备用源", offline:"离线安装"};
const qqSources = {tencent:"腾讯官方", archive:"Rodert 社区存档"};
const qqVersion = "Windows x64 QQ 9.9.33.52230";
const fileNames = ["NapCat.Shell.zip", "NapCat.Shell.Windows.OneKey.zip", "QQ.exe"];
const busyPhases = ["preparing","downloading","verifying","installing"];
const base = window.__NAPCAT_CTRL_BASE__;
let statusData, catalog, selected, busy = false, scanning = false, toastId, timer;
let lastPhase = "", currentPoll;
let view = "auto", frameLoading = false, frameRequest = 0;
let linking = false, linkDeadline = 0;
const waitingForBot = () => Date.now() < linkDeadline;
let choosingVersion = false, uploading = "", catalogChecked = false;

function error(message) {
  $("alert").hidden = !message;
  $("alert").querySelector("span").textContent = message || "";
}
function toast(msg) {
  clearTimeout(toastId);
  $("toast").textContent = msg;
  $("toast").hidden = false;
  toastId = setTimeout(() => $("toast").hidden = true, 3500);
}
function confirmAction(title, details, button) {
  const box = $("dialog");
  $("dialogHeading").textContent = title;
  $("dialogBody").textContent = details;
  $("confirm").textContent = button;
  box.returnValue = "cancel";
  return new Promise(resolve => {
    box.addEventListener("close", () => resolve(box.returnValue === "confirm"), {once:true});
    box.showModal();
  });
}
async function api(path, payload, timeout = 20000) {
  if (!base || !window.__NAPCAT_CTRL_TOKEN__) throw Error("控制服务尚未就绪，请重新打开猫窝。");
  const headers = {"X-NapCat-Ctrl-Token": window.__NAPCAT_CTRL_TOKEN__};
  const opts = {cache:"no-store", credentials:"omit", mode:"cors", headers};
  if (payload !== undefined) {
    opts.method = "POST";
    if (payload instanceof FormData) {
      opts.body = payload;
    } else {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(payload);
    }
  }
  const controller = new AbortController();
  const limit = setTimeout(() => controller.abort(), timeout);
  let res, data;
  try {
    res = await fetch(base + "/_ncpanel/" + path, {...opts, signal:controller.signal});
    data = await res.json();
  } catch (e) {
    throw Error(e.name === "AbortError" ? "请求超时，请稍后刷新状态。" :
      "无法访问猫窝本机服务。请在运行 AstrBot 的电脑上重新打开猫窝。");
  } finally { clearTimeout(limit); }
  if (res.status === 401) throw Error("猫窝已重新加载，请关闭此页后重新打开。");
  if (!res.ok || !data || data.ok !== true)
    throw Error(data?.error || data?.detail || ("操作未成功（HTTP " + res.status + "）"));
  return data;
}
const mb = n => (n / 1048576).toFixed(1) + " MiB";
const choice = src => catalog?.choices.find(item => item.source === src &&
  (src === "recovery" ? item.qq_source === "offline" : qqSources[item.qq_source]));
const active = () => busy || busyPhases.includes(statusData?.job?.phase) || statusData?.starting;
const managed = () => !!(statusData?.installed && statusData.online && !statusData.external);
const canInstall = () => statusData && !statusData.external && !statusData.online && !active() && catalog?.windows !== false;

function installError(message, source) {
  if (!/下载(失败|超时|中断)/.test(message)) return message;
  if (source === "official" || source === "archive") {
    return message + " 请在「版本与来源」选择「猫窝备用源」，只需手选 QQ 安装包。";
  }
  return source === "recovery" ? message + " 如已有三份原包，可选择「离线安装」。" : message;
}
function renderChoices() {
  if (!catalog) return;
  const items = $("choices");
  items.replaceChildren();
  for (const src of sources) {
    const item = choice(src);
    if (src === "recovery" && !item) continue;
    const row = document.createElement("div");
    row.className = "row " + src + (!item ? " disabled" : "");
    row.dataset.source = src;
    const pick = document.createElement("button");
    pick.className = "pick";
    pick.innerHTML = '<span class="src-icon">' + icon({official:"cloud",archive:"archive",recovery:"folder"}[src]) +
      '</span><span><strong>' + names[src] + '<em></em></strong><small></small></span><span class="tiny"></span>';
    pick.querySelector("em").textContent = item?.version || "";
    pick.querySelector("small").textContent = src === "recovery" ? "GitHub 下载 35.2 MiB · 手选 QQ 安装包"
      : item ? "QQ 来自" + qqSources[item.qq_source] + " · 共 " + mb(item.size)
      : src === "official" ? ({empty:"暂无可下载版本", unreachable:"暂时无法访问官方发布页", invalid:"缺少可核验的发行信息"}[catalog.official_status] || "暂不可用")
      : "社区存档暂不可用";
    pick.onclick = () => {
      if (!item || !canInstall()) return;
      selected = src;
      choosingVersion = !!statusData.installed;
      render();
    };
    row.append(pick);
    items.append(row);
  }
}
function step(id, state, glyph, text) {
  const elem = $(id);
  elem.className = state;
  elem.querySelector("i").innerHTML = icon(state === "done" ? "check" : glyph);
  elem.querySelector("p").textContent = text;
}
// The dashboard iframe is recreated on sidebar entry. No session data needs to persist.
function renderConnection(s, signed, linked, loginHint, botLabel) {
  const el = $("connection"), button = $("linkBot");
  el.hidden = !managed();
  if (el.hidden) return;
  const waiting = waitingForBot();
  const ready = signed && s.can_link && !linked;
  const target = s.port ? "本机 OneBot v11 · 端口 " + s.port : "本机 OneBot v11";
  let state, title, hint, label = "一键连接机器人";
  if (linked) {
    state = "connected";
    label = "机器人已连接";
    title = "AstrBot 已接通";
    hint = target + " · 双向通信正常";
  } else if (!signed) {
    state = "login";
    title = s.qq === "signed_out" ? "先登录 QQ，再一键连接" : loginHint;
    hint = s.bot === "ready" && s.qq !== "disconnected"
      ? "登录后点此连接 AstrBot，免填地址、端口和令牌。" : botLabel;
  } else if (linking || waiting) {
    state = "waiting";
    label = linking ? "正在配置连接" : "等待连接完成";
    title = target;
    hint = linking ? "正在为当前 QQ 配置 NapCat。" : "已提交配置，正在检查双向连接，请稍候。";
  } else if (!ready) {
    state = "blocked";
    title = "QQ 已登录 · 暂时无法连接";
    hint = botLabel;
  } else {
    state = "ready";
    title = linkDeadline ? "尚未连通，请检查机器人后重试" : "QQ 已登录 · " + target;
    hint = "点击后自动填写地址和令牌，AstrBot 将接收并处理当前 QQ 的消息。";
  }
  el.dataset.state = state;
  button.disabled = state !== "ready" || !!active();
  button.querySelector("span").textContent = label;
  button.querySelector("use").setAttribute("href", linked ? "#check" : "#link");
  $("liveState").textContent = title;
  $("linkHint").textContent = hint;
}
function render() {
  const s = statusData;
  const locked = !!active();
  $("rescan").disabled = scanning || locked;
  $("import").disabled = !canInstall();
  $("mainAction").disabled = true;
  if (!s) return;
  const on = managed(), signed = on && s.qq === "signed_in", linked = signed && s.bot === "connected";
  const inConsole = on && view === "console";
  $("checking").hidden = true;
  $("console").hidden = !inConsole;
  $("home").hidden = inConsole;
  $("rescan").hidden = inConsole;
  $("reloadFrame").hidden = !inConsole;
  $("reloadFrame").disabled = frameLoading;
  $("promise").hidden = on || s.external || !!busyPhases.includes(s.job?.phase);
  const job = s.job || {}, item = choice(selected);
  const switching = !!(s.installed && !on && choosingVersion && item);
  const loginHint = {
    scanned:"已扫码，请在手机上确认", initializing:"已确认，等待 QQ 登录完成",
    disconnected:"QQ 暂时离线", unknown:"请在控制台确认登录状态"
  }[s.qq] || "请使用手机 QQ 扫码";
  // A socket can outlive a brief QQ disconnect. Its owner is unknown until QQ returns.
  const botLabel = on && s.qq === "disconnected"
    ? "请稍候。若未恢复，请在控制台检查 QQ 登录状态，无需重新配置机器人。"
    : on && !signed && s.bot === "unavailable" ? "QQ 登录后将自动检查机器人连接。" : {
    none:"请在 AstrBot 的「机器人」中创建并启用一个 OneBot v11。", adapter:"请先停用旧扫码适配器，再启用 OneBot v11。",
    multiple:"检测到多个机器人，请只启用一个目标 OneBot v11。",ready:"OneBot v11 · 已监听 " + (s.port || ""),
    connected:"已建立双向连接",unavailable:"请检查 OneBot 是否在本机运行，以及连接是否已被占用。"
  }[s.bot] || "等待连接";
  step("installed", on ? "done" : "now", "box", on ? "本机服务已就绪" : s.external ? "检测到其他实例" : s.installed ? "已安装，等待启动" : "等待安装");
  step("signed", signed ? "done" : on ? "now" : "", "qr", signed ? "已登录" : on ? loginHint : "启动后扫码登录");
  step("linked", linked ? "done" : signed ? "now" : "", "link", s.external ? "等待端口释放" : botLabel);
  $("summary").textContent = linked ? "在线" : on ? "运行中" : s.external ? "端口占用" : s.installed ? "待启动" : "未运行";
  $("summary").classList.toggle("on", on);
  $("consoleToggle").hidden = !on;
  $("consoleToggle").querySelector("span").textContent = inConsole ? "猫窝首页" : "控制台";
  renderConnection(s, signed, linked, loginHint, botLabel);
  $("foot").textContent = on ? botLabel : catalog?.windows ? "Windows · 本机运行" : "本机运行";
  $("import").hidden = !!(on || locked || s.external || catalog?.windows === false);
  $("backVersion").hidden = !switching || locked || !!s.external;
  $("progress").hidden = !!s.external || !(uploading || busyPhases.includes(job.phase));
  let badge, title, subtitle, button, glyph, action;
  if (s.external) {
    [badge,title,subtitle] = ["端口占用","6099 端口被占用","其他实例正在使用 6099 端口，猫窝不会接管。请先退出该程序，再重新检查并" + (s.installed ? "启动。" : "安装。")];
    [button,glyph,action] = ["重新检查","refresh",poll];
  } else if (!$("progress").hidden) {
    const phase = uploading && (job.source !== uploading || !busyPhases.includes(job.phase)) ? "uploading" : job.phase;
    badge = names[uploading || job.source] || "安装中";
    title = {uploading:"正在提交给本机", preparing:"正在准备安装", downloading:"正在下载", verifying:"正在校验安装包", installing:"正在安装 NapCat"}[phase];
    subtitle = phase === "installing" ? "正在准备独立目录，不会改动日常使用的 QQ。" : "两份 NapCat ZIP 和 QQ 安装程序都要通过 SHA-256 校验。";
    const bar = $("progress").querySelector("progress");
    const measured = (phase === "downloading" || phase === "verifying") && job.total;
    if (measured) bar.value = 100 * job.done / job.total; else bar.removeAttribute("value");
    $("progress").querySelector("small").textContent = measured ? mb(job.done) + " / " + mb(job.total) :
      uploading ? "安装完成前请保持此页打开" : "完成后不会自动启动";
    [button,glyph] = ["处理中","refresh"];
  } else if (on) {
    [badge,title,subtitle] = ["运行中", "NapCat 已启动", signed
      ? "在控制台管理 QQ、查看运行状态和日志。" : loginHint + "。"];
    [button,glyph,action] = ["进入 NapCat 控制台","desktop",openConsole];
  } else if (s.installed && !switching) {
    [badge,title,subtitle] = ["已安装","NapCat 准备好了","启动后用手机 QQ 扫码，即可连接 AstrBot。"];
    [button,glyph,action] = [s.starting ? "正在启动" : "启动并扫码","play",start];
  } else if (catalog?.windows === false) {
    [badge,title,subtitle,button,glyph] = ["暂不支持","需要 Windows x64","请在运行 AstrBot 的 Windows x64 电脑上安装。","无法安装","desktop"];
  } else if (!item && scanning) {
    [badge,title,subtitle,button,glyph] = ["检查中","准备你的猫窝","正在查看可用版本，也可以用三份原始文件离线安装。","检查中","refresh"];
  } else if (!item) {
    [badge,title,subtitle] = ["暂无来源","暂时无法下载","请重新检查下载来源，或使用离线安装。"];
    [button,glyph,action] = ["重新检查","refresh",()=>scan(true)];
  } else {
    badge = names[selected];
    title = switching ? (s.version === item.version ? "重新安装 NapCat" : "安装另一版本") : "安装 NapCat";
    if (selected === "recovery") {
      subtitle = "从猫窝 GitHub 下载两份 NapCat ZIP，共 35.2 MiB。QQ 安装包只提交给本机。";
      [button,glyph,action] = ["选择 QQ 安装包","folder",() => $("qqFile").click()];
    } else {
      subtitle = "一次下载 NapCat 和独立 QQ，共 " + mb(item.size) + "。安装完成后由你启动。";
      [button,glyph,action] = ["下载并安装","download",() => submit(item)];
    }
  }
  $("badge").textContent = badge;
  $("badge").classList.toggle("on", !!on);
  $("version").textContent = s.external ? "" : uploading ? "v4.18.42" : busyPhases.includes(job.phase) ? job.version || "" : (switching ? item.version : s.version || item?.version || "");
  $("heading").textContent = title;
  $("subtitle").textContent = subtitle;
  $("mainAction").querySelector("span").textContent = button;
  $("mainAction").querySelector("use").setAttribute("href","#" + glyph);
  $("mainAction").disabled = !action || locked || (scanning && !s.external && !on && (!s.installed || switching));
  $("mainAction").onclick = action || null;
  const highlightLink = on && !linked && signed && s.can_link;
  $("mainAction").classList.toggle("outline", !!highlightLink);
  $("mainAction").classList.toggle("primary", !highlightLink);
  for (const row of $("choices").querySelectorAll(".row")) {
    const opt = choice(row.dataset.source), pick = row.querySelector("button");
    const picked = !!(opt && !on && !s.external && (!s.installed || switching) && selected === opt.source);
    row.classList.toggle("selected", picked);
    pick.setAttribute("aria-pressed", String(picked));
    pick.disabled = !opt || scanning || !canInstall();
    const mark = row.querySelector(".tiny");
    if (picked) mark.innerHTML = icon("check") + " 已选";
    else mark.textContent = !pick.disabled && s.installed ? (opt.version === s.version ? "重装" : "换用") : "";
  }
  $("sourceNote").hidden = !catalog;
  $("sourceNote").textContent = on ? "如需重装或更换版本，请先退出 NapCat。" : s.external ? "释放 6099 端口后可继续。" :
    s.installed && !switching ? "选择来源可重装或更换版本。" : qqVersion + " · 三份安装包仅供本次安装";
}
async function scan(clear=false) {
  if(scanning) return;
  scanning = true;
  catalogChecked = true;
  if (clear) error("");
  $("rescan").querySelector("span").textContent = "检查中";
  render();
  try {
    catalog = await api("releases", undefined, 40000);
    if (clear || !choice(selected)) {selected = sources.find(choice);choosingVersion = false;}
    renderChoices();
    if(clear && catalog.note) toast(catalog.note);
  } catch(e) {
    catalog = null;
    $("choices").textContent = "检查下载来源失败，可重新检查或离线安装。";
    error(e.message);
  }
  finally {scanning=false;$("rescan").querySelector("span").textContent="检查更新";render();}
}
function poll() {
  if (currentPoll) return currentPoll;
  currentPoll = (async () => {
    clearTimeout(timer);
    try {
      statusData = await api("status");
      const s = statusData, phase = s.job?.phase || "idle";
      if (lastPhase !== phase) {
        if (phase === "error") error(installError(s.job.error, s.job.source));
        if (phase === "installed") {
          error("");
          choosingVersion=false;
          if (lastPhase && !s.external) toast("已安装，点击启动后再扫码。");
        }
        lastPhase = phase;
      }
      if (!managed() || s.qq !== "signed_in" || s.bot === "connected") linkDeadline = 0;
      if (!managed() && view === "console") {
        leaveConsole();
        view = "auto";
      }
      if (managed() && view === "auto") openConsole();
      // Catalog requests are for the installer. Never wait on GitHub to use a running console.
      if (view !== "console" && !catalog && !scanning && !catalogChecked) scan();
      render();
    } catch(e) {
      if (!statusData) $("checking").textContent = "未取得运行状态，正在重试…";
      error(e.message);
    }
    finally {
      currentPoll = null;
      const interval = uploading || busyPhases.includes(statusData?.job?.phase) ? 750 :
        waitingForBot() ? 1000 : managed() && statusData.qq !== "signed_in" ? 1800 :
        statusData?.online ? 4600 : 8000;
      timer = setTimeout(poll, interval);
    }
  })();
  return currentPoll;
}
async function perform(fn) {
  if (active()) return;
  busy = true;error("");render();
  try { await fn(); }
  catch(e) {error(e.message);}
  finally {
    if (currentPoll) await currentPoll;
    await poll();
    busy=false;render();
  }
}
async function install(version, details, form, source = form.source) {
  if (!canInstall()) return;
  const reinstall = statusData.installed && statusData.version === version;
  const title = reinstall ? "重新安装 NapCat" : source === "offline" ? "离线安装 NapCat" : "下载并安装 NapCat";
  const message = details + (reinstall ? "\n将重建当前版本的独立运行目录。" : "") +
    "\n\n三个文件均须通过 SHA-256 校验，仅供本次安装。安装后不会自动启动或登录。";
  if (!await confirmAction(title, message, reinstall ? "确认重装" : "确认安装") || !canInstall()) return;
  await perform(async () => {
    uploading = form instanceof FormData ? source : "";
    lastPhase = "preparing";
    if (uploading && !currentPoll) {
      clearTimeout(timer);
      timer = setTimeout(poll, 750);
    }
    render();
    try {
      const data = source === "recovery" ? await api("recover", form, 240000)
        : source === "offline" ? await api("import", form, 240000) : await api("setup", form);
      if (data.job) statusData.job = data.job;
    } catch (e) {throw Error(installError(e.message, source));}
    finally {uploading = "";}
  });
}
function submit({source, version, size, qq_source}) {
  const details = "NapCat " + version + " · " + names[source] +
    "\n" + qqVersion + " · " + qqSources[qq_source] +
    "\n两份 NapCat ZIP 和一份 QQ 安装程序，共 " + mb(size) + "。";
  return install(version, details, {action:"install", source, version, qq_source});
}
function fileSizeMatches(file, key) {
  const size = catalog?.upload_sizes?.[key];
  if (!size || file.size === size) return true;
  error((key === "QQ.exe" ? qqVersion : key) + " 应为 " + size + " 字节。请确认版本和文件完整性。");
  return false;
}
$("qqFile").onchange = () => {
  const files = [...$("qqFile").files];
  $("qqFile").value = "";
  const item = choice("recovery");
  if (!files.length || !canInstall() || selected !== "recovery" || !item) return;
  const file = files[0];
  if (files.length !== 1 || !file.size || !/\.exe$/i.test(file.name)) {
    error("请只选择一个 " + qqVersion + " 原版安装程序（EXE 可改名）。");
    return;
  }
  if (!fileSizeMatches(file, "QQ.exe")) return;
  const details = "NapCat " + item.version + " · 猫窝备用源（GitHub）\n下载两份 NapCat ZIP，共 35.2 MiB。\n\n" +
    qqVersion + " · 手动选择\n" + file.name + " · " + mb(file.size) + "\nQQ 安装包只提交给本机猫窝，不会上传到 GitHub。";
  const form = new FormData();
  form.append("QQ.exe", file, "QQ.exe");
  return install(item.version, details, form, "recovery");
};
$("files").onchange = () => {
  const files = [...$("files").files];$("files").value="";
  if (!files.length || !canInstall()) return;
  const form = new FormData();
  for (const file of files) {
    const key = /\.exe$/i.test(file.name) ? "QQ.exe" : file.name;
    if (fileNames.includes(key) && file.size > 0) {
      if (!fileSizeMatches(file, key)) return;
      form.append(key, file, key);
    }
  }
  if (files.length !== 3 || !fileNames.every(name => form.has(name))) {
    error("请一次选择 v4.18.42 的 NapCat.Shell.zip、NapCat.Shell.Windows.OneKey.zip 和 " + qqVersion + " 安装程序（EXE 可改名）。");
    return;
  }
  const details = "NapCat v4.18.42 · 手动选择的原始文件\n" + qqVersion + " · 手动选择\n\n" +
    files.map(f=>f.name).join("\n") + "\n共 " + mb(files.reduce((sum, f)=>sum + f.size, 0)) + "。";
  return install("v4.18.42", details, form, "offline");
};
function start(){
  if (statusData?.external || !statusData?.installed || managed()) return;
  perform(async () => {
    await api("start",{},30000);
    view = "auto";
  });
}
function connect() {
  if (!managed() || statusData.qq !== "signed_in" || !statusData.can_link ||
      active() || linking || waitingForBot()) return;
  perform(async () => {
    linking = true;
    linkDeadline = 0;
    render();
    try {
      await api("connect",{},35000);
      linkDeadline = Date.now() + 20000;
    } finally {
      linking = false;
    }
  });
}

// Only use a fresh, one-time ticket on entry or manual refresh. A late response
// must not navigate away from Home or resurrect a closed instance.
async function openConsole() {
  if (!managed() || frameLoading) return;
  const current = ++frameRequest;
  frameLoading = true;
  view = "console";
  render();
  try {
    const ticket = await api("session_ticket",{});
    if (current !== frameRequest || !managed()) return;
    $("ncFrame").src = base + "/_ncpanel/enter?embed=1&ticket=" + encodeURIComponent(ticket.ticket);
  } catch(e) {
    if (current !== frameRequest) return;
    showHome();
    error(e.message);
  } finally {
    if (current === frameRequest) {frameLoading = false;render();}
  }
}
function leaveConsole() {
  ++frameRequest;
  frameLoading = false;
  $("ncFrame").src="about:blank";
}
function showHome() {
  leaveConsole();
  view="home";
  render();
  if (!catalog && !scanning) scan();
}
$("consoleToggle").onclick=()=>view === "console" ? showHome() : openConsole();
$("reloadFrame").onclick=openConsole;
$("dismiss").onclick=()=>error("");
$("import").onclick=()=>{if(canInstall()) $("files").click();};
$("backVersion").onclick=()=>{choosingVersion=false;render();};
$("linkBot").onclick=connect;
$("rescan").onclick=()=>{poll();scan(true);};
poll();
