// Drive the unpacked, isolated Windows app. See check_desktop.py.
const { chromium } = require(process.env.PW_MODULE || "playwright");
const assert = require("node:assert/strict");

(async () => {
  const browser = await chromium.launch({channel: "chrome", headless: true});
  const origin = process.argv[2];
  const page = await browser.newPage({viewport: {width: 1366, height: 768}});
  page.setDefaultTimeout(22000);
  page.on("dialog", dialog => dialog.accept());
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  page.on("response", r => {
    const path = new URL(r.url()).pathname;
    if (!r.ok() && path.startsWith("/api/missions")) errors.push(path + " " + r.status());
  });
  const action = (id, value) => page.locator('[data-act="'+id+'"]' +
        (value === undefined ? "" : '[data-val="'+value+'"]')+':visible').first();
  const switchTo = async (lang, parent = "#wsHeader") => {
    const choice = page.locator(parent + ' [data-act="set-language"][data-val="' + lang + '"]');
    await choice.click();
    assert.equal(await page.locator("html").getAttribute("lang"), lang);
    assert.equal(await choice.getAttribute("aria-pressed"), "true");
  };
  const trigger = async (id, tail) => {
    const [res] = await Promise.all([
      page.waitForResponse(r => r.request().method()==="POST" && r.url().endsWith(tail)),
      action(id).click()
    ]);
    assert(res.ok(), "HTTP " + res.status() + " on " + tail);
    return res.json();
  };
  try {
    const boot = process.env.MESH_BOOTSTRAP_TOKEN ? "/?bootstrap=" + encodeURIComponent(process.env.MESH_BOOTSTRAP_TOKEN) : "";
    await page.goto(origin + boot);
    if (process.argv[3] === "--compare") {
      const [one, quick, full] = process.argv.slice(4);
      await action("select-mission",one).click();
      await action("set-mission-tab","claims").click();
      await action("compare-missions").click();
      const dialog=page.locator('dialog[open]');
      const first=dialog.locator('[data-compare="1"]'), second=dialog.locator('[data-compare="2"]');
      const cols=dialog.locator('th[scope="col"]');
      await cols.first().waitFor();
      const cross=[];
      page.on("request", r=>{
        const path=new URL(r.url()).pathname;
        if ([quick,full].some(id=>path.startsWith("/api/missions/"+id)) &&
            (r.method()!=="GET" || !path.endsWith("/metrics"))) cross.push(path);
      });
      await first.selectOption(quick);
      await second.selectOption(full);
      await cols.nth(2).waitFor();
      const modes=dialog.locator("tbody tr").first().locator("td");
      assert.deepEqual(await modes.allTextContents(), ["单智能体","快速复核","完整编队"]);
      assert((await cols.first().innerText()).includes("single <test> & 中文"));
      assert.equal(await dialog.locator("test").count(),0);
      // A mismatched response must leave that column empty, without stale values.
      await page.route("**/api/missions/"+quick+"/metrics", route=>route.fulfill({
        json:{mission_id:full,workflow_mode:"full_team",elapsed_seconds:999999}
      }),{times:1});
      await dialog.locator("[data-refresh-comparison]").click();
      await cols.nth(1).locator("[role=alert]").waitFor();
      assert.deepEqual(await modes.allTextContents(), ["单智能体","—","完整编队"]);
      assert(!(await dialog.innerText()).includes("999999"));
      await dialog.locator("[data-refresh-comparison]").click();
      await cols.nth(2).waitFor();
      assert.equal(await dialog.locator("[role=alert]").count(),0);
      await page.setViewportSize({width:390,height:750});
      assert(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1));
      await page.keyboard.press("Escape");
      await dialog.waitFor({state:"hidden"});
      await page.setViewportSize({width:1366,height:768});
      await action("compare-missions").click();
      await cols.first().waitFor();
      assert.equal(await first.inputValue(),"");
      assert.equal(await second.inputValue(),"");
      assert.deepEqual(cross,[]);
      assert.deepEqual(errors,[]);
      console.log("PASS three-mode comparison, isolation, refresh and narrow screen");
      return;
    }
    await action("open-new-mission").click();
    assert.equal(await page.locator("html").getAttribute("lang"), "zh-CN");
    // Include a valid label, markup and a non-ASCII file name. Only the UI should change.
    const draft = "模型 <draft> & 32 + 15 - 9";
    await page.fill("[data-key=title]", "新建协作任务书");
    await page.fill("[data-key=goal]", draft);
    const chosen = page.waitForEvent("filechooser");
    await action("file-add").click();
    await (await chosen).setFiles({name:"原文.txt", mimeType:"text/plain", buffer:Buffer.from(draft)});
    await action("file-remove").waitFor();
    await switchTo("en");
    assert.equal(await page.title(), "AI Harness Mesh · Agent console");
    assert.equal(await action("file-remove").getAttribute("aria-label"), "Remove attachment");
    await action("open-settings").click();
    await switchTo("zh-CN", "#settingsDrawer");
    await page.locator("#settingsDrawer").getByText("界面语言", {exact:true}).waitFor();
    await switchTo("en", "#settingsDrawer");
    await page.locator("#settingsDrawer").getByText("Language", {exact:true}).waitFor();
    for (const [value, expected] of [["1","Kept the existing custom skill file"],
                                      ["0","Kept the modified or unrecognized skill file"]]) {
      const toggle = page.locator('#settingsDrawer [data-act="toggle-integration"][data-target="cursor"][data-connect="'+value+'"]');
      const [result] = await Promise.all([
        page.waitForResponse(r=>r.request().method()==="POST"&&r.url().endsWith("/api/integrations/toggle")),
        toggle.click()
      ]);
      assert(result.ok(), "profile update failed");
      const row = (await result.json()).result.cursor;
      assert.equal(row.connected, value==="1");
      assert(row.skill_warning);
      await page.locator("#toastPill.show").filter({hasText:expected}).waitFor({timeout:7000});
      await page.locator('#settingsDrawer [data-target="cursor"][data-connect="'+(value==="1"?"0":"1")+'"]:enabled').first().waitFor();
    }
    console.log("Connect and disconnect warnings preserved the private skill");
    await action("close-settings").click();
    assert.equal(await page.inputValue("[data-key=title]"), "新建协作任务书");
    assert.equal(await page.inputValue("[data-key=goal]"), draft);
    // The disclosure below the draft repeats the filename. Verify the removable chip.
    await page.locator(".mini-pill").filter({has: page.locator('[data-act="file-remove"]')})
      .getByText("原文.txt", {exact:true}).waitFor();
    await action("file-remove").click();
    await page.reload();
    await action("open-new-mission").waitFor();
    assert.equal(await page.locator("html").getAttribute("lang"), "en");
    console.log("Language switch, draft, attachment and reload passed");
    let firstMission;
    for (const manual of [false, true]) {
      const tag = manual ? "manual-demo" : "auto-demo";
      if (manual) await switchTo("zh-CN");
      await action("open-new-mission").click();
      await page.fill("[data-key=title]", tag);
      await page.fill("[data-key=goal]", "read-only test 32 + 15 - 9");
      assert.equal(await page.locator('[data-act="toggle-nm-part"].on').count(), 3);
      if (manual) await action("toggle-nm-auto").click();
      const {mission} = await trigger("submit-new-mission", "/api/missions");
      const api = "/api/missions/" + mission.mission_id;
      if (!manual) firstMission = mission.mission_id;
      assert.equal(mission.participants.length, 3);
      console.log("Submitted", tag);
      if (manual) {
        await action("set-mission-tab", "proposals").click();
        await page.waitForFunction(() => activeMissionDetail?.mission?.status==="proposing" && activeMissionDetail?.proposals?.length===2);
        assert(await action("trigger-review").isDisabled(), "Early review should be disabled");
        assert(await action("trigger-propose").isDisabled(), "Repeated proposal should be disabled");
        await trigger("trigger-review", api + "/review");
        await page.waitForFunction(() => activeMissionDetail?.mission?.status === "ready_to_approve");
        await action("set-mission-tab", "charter").click();
        await trigger("submit-charter", api + "/approve");
        await action("mission-retry-handoff").waitFor();
        assert.equal(await action("mission-resolve").count(), 0, "Failed handoff should require a retry");
        await trigger("mission-retry-handoff", api + "/control");
      }
      if (!manual) {
        await action("mission-resolve").waitFor();
        await action("set-mission-tab", "dialogue").click();
        await page.selectOption("#recipientSelect", "broadcast");
        await page.fill("#composerInput", draft);
        await switchTo("zh-CN");
        await switchTo("en");
        assert.equal(await page.inputValue("#composerInput"), draft);
        assert.equal(await page.inputValue("#recipientSelect"), "broadcast");
        await page.fill("#composerInput", "");
      }
      const resolved = await trigger("mission-resolve", api + "/control");
      assert.equal(resolved.mission.status, "resolved");
      await page.getByText(manual ? "已验收结项" : "Accepted and closed", {exact:true}).first().waitFor();
      await action("set-mission-tab", "proposals").click();
      assert(await action("trigger-review").isDisabled());
      assert(await action("trigger-propose").isDisabled());
      await action("set-mission-tab", "charter").click();
      assert(await action("submit-charter").isDisabled());
      await action("set-mission-tab", "claims").click();
      await action("compare-missions").click();
      const dialog = page.locator('dialog[open]');
      const columns = dialog.locator('.comparison-table th[scope=col]');
      await columns.first().waitFor();
      assert.equal(await columns.count(), 1);
      assert((await columns.first().innerText()).includes(tag));
      assert((await dialog.innerText()).includes(manual ? "未知（宿主未上报）" : "Unknown (not reported)"));
      if (manual) {
        const selected = dialog.locator('[data-compare="1"]');
        await selected.selectOption(firstMission);
        await columns.nth(1).waitFor();
        assert((await columns.nth(1).innerText()).includes("auto-demo"));
        const otherOption = dialog.locator('[data-compare="2"] option[value="'+firstMission+'"]');
        assert(await otherOption.evaluate(o=>o.disabled && o.matches(":disabled")));
        const state = dialog.locator("tr").filter({hasText:"任务状态"});
        assert.deepEqual(await state.locator("td").allTextContents(),["已结项","已结项"]);
        const counts = dialog.locator("tr").filter({hasText:"提案与互评请求数"});
        assert.deepEqual(await counts.locator("td").allTextContents(),["6 / 2","6 / 1"]);
        await dialog.locator("[data-refresh-comparison]").click();
        await columns.nth(1).waitFor();
        assert.equal(await dialog.locator("[role=alert]").count(),0);
        await selected.selectOption("");
        await columns.first().waitFor();
        assert.equal(await columns.count(),1);
        assert.equal(await page.evaluate(()=>S.missionId),mission.mission_id);
      }
      await dialog.locator("[data-close-comparison]").click();
      await dialog.waitFor({state:"hidden"});
      console.log("Accepted", tag);
    }
    assert.deepEqual(errors, []);
  } catch (e) {
    console.error("Page errors", errors);
    console.error("Visible actions", await page.locator("button[data-act]:visible").evaluateAll(
      nodes => Array.from(new Set(nodes.map(n=>n.dataset.act)))));
    throw e;
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode=1; });
