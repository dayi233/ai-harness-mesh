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
    await page.goto(origin);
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
    await action("close-settings").click();
    assert.equal(await page.inputValue("[data-key=title]"), "新建协作任务书");
    assert.equal(await page.inputValue("[data-key=goal]"), draft);
    await page.getByText("原文.txt", {exact:true}).waitFor();
    await action("file-remove").click();
    await page.reload();
    await action("open-new-mission").waitFor();
    assert.equal(await page.locator("html").getAttribute("lang"), "en");
    console.log("Language switch, draft, attachment and reload passed");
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
