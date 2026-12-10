/* Isolated browser evidence only: real WSGI, no mocked successful product responses. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {spawn} = require("node:child_process");
const readline = require("node:readline");
const {chromium} = require(process.env.CUTLINE_PLAYWRIGHT_MODULE || "playwright");
const root = path.resolve(__dirname, ".."), evidence = path.join(root, "evidence");
const label = process.argv[2] || "baseline";
assert(/^[a-z0-9_-]+$/.test(label));
fs.mkdirSync(evidence, {recursive:true});
fs.writeFileSync(path.join(evidence, "browser-mode.json"), "{}");
fs.rmSync(path.join(evidence,"fixture-summary.json"),{force:true});
const server = spawn(process.env.CUTLINE_FIXTURE_PYTHON || "python", ["tools/inspector_browser_fixture.py"], {cwd:root, stdio:["ignore","pipe","pipe"]});
let errors = ""; server.stderr.on("data", data => {errors += data;});
const nextLine = new Promise((resolve,reject) => {
  const timer = setTimeout(() => reject(Error("Fixture startup deadline: " + errors)),30000);
  readline.createInterface({input:server.stdout}).once("line", line => {clearTimeout(timer); resolve(line);});
  server.once("exit", code => {clearTimeout(timer); reject(Error("Fixture exited " + code + ": " + errors));});
});
async function active(page) {
  return page.evaluate(() => ({tag:document.activeElement?.tagName, text:document.activeElement?.textContent?.slice(0,90),
    role:document.activeElement?.getAttribute("role"), disabled:document.activeElement?.hasAttribute("disabled")}));
}
(async () => {
  let browser, report;
  try {
    const fixture = JSON.parse(await nextLine), url = new URL(fixture.url);
    // Never send even fake credentials to an unvalidated origin/file-supplied URL.
    assert.equal(url.protocol,"http:"); assert.equal(url.hostname,"127.0.0.1"); assert(url.port);
    assert(/^\/plan-inspector\/director_job_[a-f0-9]{32}$/.test(url.pathname));
    assert.equal(fixture.fixture_only,true); assert.equal(fixture.worker_started,false);
    browser = await chromium.launch({executablePath:process.env.CUTLINE_BROWSER_EXECUTABLE,
      headless:true,args:["--no-sandbox","--disable-dev-shm-usage","--disable-background-networking","--disable-sync"]});
    report = {label,browser:browser.version(),physicalMobile:false,screenReader:false,scenarios:[]};
    for (const width of [320,390,1280]) {
      fs.writeFileSync(path.join(evidence,"browser-mode.json"),"{}");
      const context = await browser.newContext({viewport:{width,height:width===1280?900:844},deviceScaleFactor:1,
        httpCredentials:{origin:url.origin,username:"owner",password:"offline-inspector-browser-only"}});
      const requests = [], responses = [], blocked = [], pageErrors = [];
      await context.route("**/*", route => {
        const request=route.request(), target=new URL(request.url());
        if (target.origin!==url.origin || !["GET","HEAD"].includes(request.method())) {
          blocked.push({origin:target.origin,method:request.method()}); return route.abort();
        }
        requests.push({path:target.pathname,method:request.method()}); return route.continue();
      });
      const page=await context.newPage();
      page.on("pageerror", e=>pageErrors.push(e.message));
      page.on("response", response=>responses.push({path:new URL(response.url()).pathname,status:response.status()}));
      await page.goto(fixture.url);
      await page.getByRole("heading",{name:"Shot coverage",exact:true}).waitFor();
      await page.waitForLoadState("networkidle");
      const geometry=await page.evaluate(() => ({
        viewport:innerWidth,client:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth,
        root:document.querySelector("#plan-inspector-root").scrollWidth,
        offenders:[...document.querySelectorAll("#plan-inspector-root *")].filter(e=>e.getBoundingClientRect().right>innerWidth+1)
          .slice(0,8).map(e=>({tag:e.tagName,className:e.className,right:Math.round(e.getBoundingClientRect().right),text:e.textContent.slice(0,90)}))
      }));
      let tabs=0;
      while (!(await page.getByRole("button",{name:"Refresh saved evidence"}).evaluate(e=>e===document.activeElement)) && tabs<20) {
        await page.keyboard.press("Tab");tabs++;
      }
      assert(tabs<20,"Refresh not keyboard-reachable");
      const before=await active(page), readCount=()=>requests.filter(r=>r.path.startsWith("/api/v3/")).length;
      const beforeReads=readCount();
      fs.writeFileSync(path.join(evidence,"browser-mode.json"),JSON.stringify({delay:true}));
      await page.keyboard.press("Enter");
      await page.getByRole("status").filter({hasText:"Checking saved evidence"}).waitFor();
      const busy={active:await active(page),storyVisible:await page.getByRole("heading",{name:"Shot coverage",exact:true}).count(),
        nativeDisabled:(await page.getByRole("button",{name:"Refresh saved evidence"}).getAttribute("disabled"))!==null,
        ariaDisabled:await page.getByRole("button",{name:"Refresh saved evidence"}).getAttribute("aria-disabled")};
      await page.keyboard.press("Enter");await page.keyboard.press("Enter");
      await page.getByRole("heading",{name:"Shot coverage",exact:true}).waitFor();
      await page.waitForLoadState("networkidle");
      const success={active:await active(page),statuses:await page.getByRole("status").allTextContents(),reads:readCount()-beforeReads};
      await page.getByRole("heading",{name:"Saved plan",exact:true}).scrollIntoViewIfNeeded();
      if(width===320) {
        await page.screenshot({path:path.join(evidence,label+"-320.png")});
        await page.locator("p").filter({hasText:"Supplied URL, not fetched or verified:"}).scrollIntoViewIfNeeded();
        await page.screenshot({path:path.join(evidence,label+"-source-320.png")});
      }
      fs.writeFileSync(path.join(evidence,"browser-mode.json"),JSON.stringify({delay:true,scope_changed:true}));
      await page.getByRole("button",{name:"Refresh saved evidence"}).click();
      await page.getByRole("status").filter({hasText:"Checking saved evidence"}).waitFor();
      const hiddenDuringScopeRead=await page.getByRole("heading",{name:"Shot coverage",exact:true}).count()===0;
      await page.getByRole("alert").waitFor();
      const scope={active:await active(page),hiddenDuringScopeRead,
        storyVisible:await page.getByRole("heading",{name:"Shot coverage",exact:true}).count(),
        message:await page.getByRole("alert").textContent()};
      assert.equal(blocked.length,0,"Unexpected external or mutation request");
      assert.equal(pageErrors.length,0,"Browser runtime errors");
      assert.equal(success.reads,1,"Busy refresh duplicated a read");
      assert.equal(scope.storyVisible,0,"Stale private story remained visible");
      assert(responses.some(r=>r.status===409),"Real scope rejection not observed");
      if(label!=="baseline") {
        assert(geometry.scroll<=geometry.client,"Horizontal overflow remains");
        assert.equal(busy.active.tag,"BUTTON","Busy refresh lost keyboard focus");
        assert.equal(busy.nativeDisabled,false,"Busy control should retain focusability");
        assert.equal(busy.ariaDisabled,"true");
        assert.equal(success.active.tag,"BUTTON","Successful refresh lost keyboard focus");
        assert(success.statuses.includes("Saved evidence loaded."),"Missing success status");
      }
      report.scenarios.push({width,geometry,tabs,before,busy,success,scope,requests,responses,blocked,pageErrors});
      await context.close();
    }
    fs.writeFileSync(path.join(evidence,label+"-browser.json"),JSON.stringify(report,null,2));
    console.log(JSON.stringify(report,null,2));
  } finally {
    if(browser)await browser.close();
    server.kill("SIGINT");
    await new Promise(resolve => { if(server.exitCode!==null)resolve();else server.once("exit",resolve); });
    const summary=JSON.parse(fs.readFileSync(path.join(evidence,"fixture-summary.json"),"utf8"));
    assert.equal(summary.provider_attempts,0);assert.equal(summary.new_runs,0);assert.equal(summary.budget_records,0);
    if(report) {report.fixture=summary;fs.writeFileSync(path.join(evidence,label+"-browser.json"),JSON.stringify(report,null,2));}
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
