// Run with Node + Playwright. Every request is fulfilled locally, including the control API.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");
const { test } = require("node:test");

const dashboard = path.resolve(__dirname, "..", "views", "dashboard");
const ready = {
  ok: true, installed: true, online: true, external: false, has_token: true,
  qq: "signed_in", bot: "ready", can_link: true, port: 6199, job: {phase: "idle"},
};

test("sidebar navigation and one-click connection", async t => {
  const browser = await chromium.launch({executablePath: process.env.CHROME_PATH || undefined});
  t.after(() => browser.close());
  const page = await browser.newPage({viewport: {width: 1060, height: 760}});
  page.setDefaultTimeout(8000);
  const requests = [], errors = [];
  const count = name => requests.filter(x => x === name).length;
  let status = ready;
  let hold;
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const req = route.request();
    const url = new URL(req.url());
    const name = url.pathname.split("/").pop();
    if (url.hostname === "panel.invalid") {
      if (!name) return route.fulfill({
        contentType: "text/html",
        body: '<style>*{margin:0;border:0}</style><iframe id="panel" width="100%" height="100%" sandbox="allow-scripts allow-forms" src="/index.html"></iframe>',
      });
      if (name === "local_auth.js") return route.fulfill({
        contentType: "application/javascript",
        body: 'window.__NAPCAT_CTRL_BASE__="http://127.0.0.1:28991";window.__NAPCAT_CTRL_TOKEN__="fixture"',
      });
      if (["index.html", "panel.css", "panel.js", "nap.svg"].includes(name))
        return route.fulfill({path: path.join(dashboard, name)});
      return route.abort();
    }
    if (url.host !== "127.0.0.1:28991") return route.abort();
    const headers = {
      "Access-Control-Allow-Origin": "null",
      "Access-Control-Allow-Headers": "Content-Type, X-NapCat-Ctrl-Token",
      "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    };
    if (req.method() === "OPTIONS") return route.fulfill({status: 204, headers});
    requests.push(name);
    const send = json => route.fulfill({headers, json});
    if (name === "status") return send(status);
    if (name === "releases") return send({ok: true, windows: true, choices: []});
    if (name === "session_ticket") {
      if (hold) await hold;
      return send({ok: true, ticket: "test-" + count(name)});
    }
    if (name === "enter") return route.fulfill({headers, contentType: "text/html", body: "<h1>Test WebUI</h1>"});
    if (name === "connect") return send({ok: true, changed: true});
    return route.abort();
  });

  const panel = page.frameLocator("#panel");
  const control = selector => panel.locator(selector);
  const open = async () => {
    await page.goto("http://panel.invalid/");
    await control("#checking").waitFor({state: "hidden"});
  };
  const webUI = panel.frameLocator("#ncFrame").getByText("Test WebUI");
  const link = control("#linkBot");
  await open();
  await webUI.waitFor();
  assert.equal(count("session_ticket"), 1);
  assert.equal(count("releases"), 0);
  assert.equal((await link.innerText()).trim(), "一键连接机器人");
  const panelFrame = page.frame({url: "http://panel.invalid/index.html"});
  for (const width of [1060, 785, 560, 390, 320]) {
    await page.setViewportSize({width, height: 740});
    // Resizing the parent viewport can finish before its sandboxed iframe reflows.
    await panelFrame.waitForFunction(w => window.innerWidth === w, width);
    const box = await link.boundingBox();
    assert(box.width >= 180 && box.height >= 48 && box.x + box.width <= width,
      JSON.stringify({width, box}));
    assert(box.y + box.height <= (await control("#ncFrame").boundingBox()).y);
  }

  await control("#consoleToggle").click();
  await control("#home").waitFor();
  await page.waitForResponse(r => r.url().endsWith("/status") && r.request().method() === "GET");
  assert(await control("#console").isHidden());
  await open();
  await webUI.waitFor();
  assert.equal(count("connect"), 0);
  await link.click();
  await control('#connection[data-state="waiting"]').waitFor();
  assert(await link.isDisabled());
  assert.equal(count("connect"), 1);
  status = {...ready, bot: "connected", can_link: false, history:"unverified"};
  await control('#connection[data-state="connected"]').waitFor();
  assert.match(await link.innerText(), /机器人已连接/);
  assert.match(await control("#linkHint").innerText(), /核对群历史/);
  assert.doesNotMatch(await control("#linkHint").innerText(), /群历史已接入/);

  // QQ can briefly go offline while the existing OneBot socket stays open.
  // Show the login state, then recover in place without reconnecting or navigating.
  const entriesBeforeDrop = count("enter");
  const online = status;
  status = {...ready, qq: "disconnected", bot: "unavailable", can_link: false};
  await control('#connection[data-state="login"]').waitFor();
  assert(await link.isDisabled());
  assert.match(await control("#liveState").innerText(), /QQ 暂时离线/);
  assert.match(await control("#linkHint").innerText(), /无需重新配置/);
  status = online;
  await control('#connection[data-state="connected"]').waitFor();
  assert.equal(count("enter"), entriesBeforeDrop);
  assert.equal(count("connect"), 1);

  for (const state of [{qq: "scanned"}, {bot: "none"}, {bot: "multiple"}, {bot: "unavailable"}]) {
    status = {...ready, ...state, can_link: false};
    await open();
    await webUI.waitFor();
    assert(await link.isVisible() && await link.isDisabled());
  }
  const tickets = count("session_ticket");
  status = {...ready, external: true, can_link: false};
  await open();
  await control("#home").waitFor();
  assert.equal(count("session_ticket"), tickets);
  assert(await link.isHidden());

  // Returning home while a ticket is in flight must win over the late reply.
  let release;
  hold = new Promise(resolve => { release = resolve; });
  status = ready;
  const ticketRequest = page.waitForRequest(r => r.url().endsWith("/session_ticket") && r.method() === "POST");
  await open();
  await ticketRequest;
  const entries = count("enter");
  await control("#consoleToggle").click();
  await control("#home").waitFor();
  const ticketResponse = page.waitForResponse(r => r.url().endsWith("/session_ticket") && r.request().method() === "POST");
  release();
  await ticketResponse;
  await page.waitForResponse(r => r.url().endsWith("/status") && r.request().method() === "GET");
  assert(await control("#console").isHidden());
  assert.equal(count("enter"), entries);
  assert.equal(count("connect"), 1);
  assert.equal(count("start"), 0);
  assert.deepEqual(errors, []);
});
