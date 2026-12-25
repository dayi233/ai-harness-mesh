// Human console path with two simulated inbox readers, driven by check_worktree_ui.py.
const {chromium} = require(process.env.PW_MODULE || "playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

(async () => {
  const [port, repo, python, paused, mid, doc] = process.argv.slice(2);
  const browser = await chromium.launch({channel:"chrome", headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1440, height:900}});
    page.setDefaultTimeout(40000);
    const errors = [];
    page.on("pageerror", err => {errors.push(err.message); console.error(err.message);});
    page.on("dialog", dialog => dialog.accept());
    const btn = (id, value) => page.locator('[data-act="'+id+'"]'+(value?'[data-val="'+value+'"]':'')+':visible').first();
    const post = async (id, value, suffix) => {
      const [response] = await Promise.all([
        page.waitForResponse(r => r.request().method()==="POST" && r.url().endsWith(suffix)),
        btn(id, value).click()
      ]);
      const result=await response.json();
      assert(response.ok(), id+" HTTP "+response.status()+" "+(result.error||""));
      console.log(id, value, "HTTP",response.status());
      return result;
    };
    await page.addInitScript(id => {
      localStorage.setItem("harness_auto_prefs_v1", JSON.stringify({[id]: {auto:true, includeReview:true}}));
    },paused);
    const boot = process.env.MESH_BOOTSTRAP_TOKEN ? "/?bootstrap=" + encodeURIComponent(process.env.MESH_BOOTSTRAP_TOKEN) : "";
    await page.goto("http://127.0.0.1:"+port+boot);
    await btn("select-mission",paused).click();
    await btn("set-mission-tab","proposals").click();
    await btn("trigger-review").waitFor();
    assert(await btn("trigger-review").isEnabled(), "Paused server policy must override stale browser preferences");
    await btn("set-mission-tab","dialogue").click();
    const changeSubset = async (paused)=>{
      await btn("member-dispatch").click();
      await page.locator('dialog [data-hold-pick][value="dsh"]').check();
      const [res]=await Promise.all([
        page.waitForResponse(r=>r.url().endsWith("/member-dispatch")),
        page.locator('dialog [data-hold-member="selected"][data-paused="'+paused+'"]').click()
      ]);
      assert(res.ok());
      await page.locator('dialog [data-hold-pick]').first().waitFor({state:"hidden"});
      return (await res.json()).held_members;
    };
    assert.deepEqual(await changeSubset(true),["dsh"]);
    await page.locator("#recipientSelect").selectOption("selected");
    await page.fill("#composerInput","Check the second module only");
    const [docPicker]=await Promise.all([page.waitForEvent("filechooser"),btn("file-add").click()]);
    await docPicker.setFiles(doc);
    await btn("file-inline").click();
    await page.locator("dialog [data-close-ref]").click();
    await btn("file-inline").click();
    await page.locator("dialog [data-confirm-ref]").click();
    await page.click("#sendMsgBtn");
    assert(await page.locator("dialog [data-peer-send]").isDisabled());
    await page.locator('dialog [data-select-peer][value="dsh"]').check();
    const [subset]=await Promise.all([page.waitForResponse(r=>r.url().endsWith("/api/send")),
      page.locator("dialog [data-peer-send]").click()]);
    const delivered=await subset.json();
    assert.deepEqual(delivered.deliveries.map(d=>d.recipient),["dsh"]);
    assert(delivered.message.body.includes("> DOCX-OK"));
    assert(!delivered.message.body.includes("private"));
    assert.equal(delivered.message.evidence[0].name, "review.docx.txt");
    await post("withdraw-directive",delivered.message.message_id,"/directives/withdraw");
    assert.deepEqual(await changeSubset(false),[]);
    console.log("PASS select, hold, direct, retract and resume a subset");
    const dispatch = async (agent, paused) => {
      await btn("member-dispatch").click();
      const target = page.locator('dialog [data-hold-member="'+agent+'"][data-paused="'+paused+'"]');
      const [res] = await Promise.all([
        page.waitForResponse(r=>r.url().endsWith("/member-dispatch")),target.click()
      ]);
      assert(res.ok(), "Hold failed "+(await res.json()).error);
      await target.waitFor({state:"hidden"});
      return (await res.json()).held_members;
    };
    assert.deepEqual(await dispatch("codex", true),["codex"]);
    await page.locator("#recipientSelect").selectOption("codex");
    await page.locator("#composerReadiness").filter({hasText:"已暂停接单"}).waitFor();
    const quote = async (source) => {
      await btn(source).click();
      await page.locator("dialog [data-confirm-ref]").click();
      await btn("drop-ref").waitFor();
    };
    await quote("quote-mission");
    await btn("drop-ref").click();
    await quote("quote-message");
    const [picker]=await Promise.all([page.waitForEvent("filechooser"),btn("file-add").click()]);
    await picker.setFiles({name:"serial.log",mimeType:"text/plain",buffer:Buffer.from("No secrets\nUART-OK")});
    await btn("file-inline").click();
    await page.locator("dialog [data-confirm-ref]").click();
    await page.locator("#composerInput").fill("Review this log");
    const packet=await post("send-message","","/api/send");
    assert(packet.message.body.includes("> UART-OK")&&packet.message.body.includes("引用资料"));
    assert(!packet.message.body.includes(packet.message.evidence[0].path));
    assert.equal(packet.message.recipient,"codex");
    await btn("withdraw-directive",packet.message.message_id).waitFor();
    await post("withdraw-directive",packet.message.message_id,"/directives/withdraw");
    assert.deepEqual(await dispatch("*",true),["codex","dsh"]);
    assert.deepEqual(await dispatch("*",false),[]);
    console.log("PASS quoted message and brief, inline text, hold, withdraw, resume");
    await btn("select-mission",mid).click();
    await btn("set-mission-tab","diff").click();
    for (const agent of ["codex","dsh"]) {
      assert((await post("wt-provision",agent,"/worktrees")).ok);
      await btn("wt-dispatch",agent).waitFor();
      if(agent==="codex" && process.platform==="win32"){
        await btn("wt-draft-readonly",agent).click();
        const draft = page.locator('[data-bind="charter-paths"]');
        await draft.first().waitFor();
        assert.equal(await draft.first().inputValue(),"");
        assert((await draft.last().inputValue()).length>0);
        await btn("set-mission-tab","diff").click();
        await btn("wt-dispatch",agent).waitFor();
        console.log("PASS read-only draft with no automatic grant change");
      }
      assert((await post("wt-dispatch",agent,"/"+agent+"/dispatch")).ok);
      await btn("wt-adopt",agent).waitFor();
    }
    const a=path.join(repo,"mod_a","demo.txt"), b=path.join(repo,"mod_b","demo.txt");
    const verify=async () => {
      await page.locator('[data-bind="wt-delivery-path"]').fill(a);
      return (await post("wt-verify","","/verify-delivery")).ok;
    };
    const test=async target => {
      await page.locator('[data-bind="wt-test-cmd"]').fill('"'+python+'" -m unittest test_sample');
      assert((await post("wt-test",target,"/worktrees/test")).passed);
    };
    assert(!fs.existsSync(a) && !fs.existsSync(b));
    assert.equal(await verify(), false);
    await test("codex");
    await btn("set-language","en").click();
    assert.equal(await page.locator("html").getAttribute("lang"),"en");
    assert.equal(await btn("wt-verify").innerText(),"Verify file");
    for (const agent of ["codex","dsh"]) {
      assert((await post("wt-adopt",agent,"/"+agent+"/adopt")).ok);
      await btn("wt-rollback",agent).waitFor();
    }
    assert.equal(fs.readFileSync(a,"utf8").trim(),"codex OK");
    assert.equal(fs.readFileSync(b,"utf8").trim(),"dsh OK");
    assert.equal(await verify(), true);
    await test("main");
    assert((await post("wt-rollback","codex","/codex/rollback")).ok);
    await btn("wt-rollback","codex").waitFor({state:"hidden"});
    assert.equal(await verify(), false);
    assert(!fs.existsSync(a) && fs.existsSync(b));
    assert.deepEqual(errors,[]);
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
