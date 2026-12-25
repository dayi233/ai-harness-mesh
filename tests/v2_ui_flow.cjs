const { chromium } = require(process.env.PW_MODULE || "playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

(async () => {
  const [origin, pipeMid, msMid, arbMid, disputeEntryId, stateDir] = process.argv.slice(2);
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const context = await browser.newContext({ viewport: { width: 1360, height: 900 }, acceptDownloads: true });
  const page = await context.newPage();
  const errors = [];
  page.on("dialog", (d) => d.accept());
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("response", (r) => {
    if (!r.ok() && r.status() !== 409 && r.url().includes("/api/missions")) errors.push(r.url() + " " + r.status());
  });
  page.setDefaultTimeout(14000);
  const act = (a, v) => page.locator('[data-act="' + a + '"]' + (v ? '[data-val="' + v + '"]' : "") + ":visible").first();
  const dlg = page.locator("dialog[open]");

  try {
    const boot = process.env.MESH_BOOTSTRAP_TOKEN ? "/?bootstrap=" + encodeURIComponent(process.env.MESH_BOOTSTRAP_TOKEN) : "";
    await page.goto(origin + boot);

    // 1. Settings drawer: Protocol v2 capability badges, version drift warning, and 1-click .zip diagnostics bundle
    await act("open-settings").click();
    const drawer = page.locator("#settingsDrawer");
    const drift = drawer.locator('[data-version-drift="dsh"]');
    await drift.waitFor();
    assert.match(await drift.innerText(), /1\.8\.3/);

    const dshFold = drawer.locator('[data-adapter-options="dsh"]');
    await dshFold.locator("summary").click();
    const capsRow = dshFold.locator('[data-capabilities-row="dsh"]');
    await capsRow.waitFor();
    const capsText = await capsRow.innerText();
    assert.match(capsText, /v2\.0/);
    assert.match(capsText, /dsh_plugin/);

    await drawer.locator('[data-act="set-drawer-tab"][data-val="audit"]').click();
    const dlPromise = page.waitForEvent("download");
    await act("export-diagnostics-bundle").click();
    const dl = await dlPromise;
    assert.equal(dl.suggestedFilename(), "mesh-diagnostics-bundle.zip");
    const dlPath = await dl.path();
    assert.ok(dlPath, "Diagnostic bundle download path missing");
    await act("close-settings").click();

    // 2. Pipeline mission: Configure custom stages via modal & advance
    await act("select-mission", pipeMid).click();
    await act("set-mission-tab", "claims").click();
    await act("edit-pipeline-stages").click();
    const stgItems = dlg.locator("[data-stg-item]");
    assert.equal(await stgItems.count(), 3);
    await stgItems.nth(0).locator("[data-stg-name]").fill("硬件引脚核对");
    await stgItems.nth(1).locator("[data-stg-name]").fill("公式边界复核");
    await dlg.locator("[data-stg-del]").nth(2).click();
    assert.equal(await stgItems.count(), 2);
    await dlg.locator("[data-stg-save]").click();
    await page.locator("[data-stage-row]").filter({ hasText: "硬件引脚核对" }).waitFor();
    await act("advance-pipeline").click();
    await page.locator("[data-stage-row]").filter({ hasText: "running" }).first().waitFor();

    // 3. Master-Slave mission: Create subtask, mark done, create second subtask & cancel
    await act("select-mission", msMid).click();
    await act("set-mission-tab", "claims").click();
    await act("advance-master-slave").waitFor();
    await act("create-subtask").click();
    await dlg.locator("#subTitle").fill("核验 TIM2 分频");
    await dlg.locator("#subDesc").fill("检查 72MHz 分频与 1kHz 周期");
    await dlg.locator("[data-sub-go]").click();
    const subRow1 = page.locator("[data-subtask-row]").filter({ hasText: "核验 TIM2 分频" });
    await subRow1.waitFor();
    await subRow1.locator('[data-act="complete-subtask"]').click();
    await page.locator("[data-subtask-row]").filter({ hasText: "completed" }).waitFor();

    await act("create-subtask").click();
    await dlg.locator("#subTitle").fill("冗余核对项");
    await dlg.locator("[data-sub-go]").click();
    const subRow2 = page.locator("[data-subtask-row]").filter({ hasText: "冗余核对项" });
    await subRow2.waitFor();
    await subRow2.locator('[data-act="cancel-subtask"]').click();
    await page.locator("[data-subtask-row]").filter({ hasText: "cancelled" }).waitFor();

    // 4. Dispute Arbitration modal
    await act("select-mission", arbMid).click();
    await act("set-mission-tab", "claims").click();
    await act("arbitrate-dispute", disputeEntryId).waitFor();
    await act("arbitrate-dispute", disputeEntryId).click();
    await dlg.locator("#arbSelect").selectOption("antigravity");
    await dlg.locator("[data-arb-go]").click();
    await page.locator("[data-stage-row]").filter({ hasText: "arbitration" }).waitFor();

    // 5. Update quick-button & reminder banner lifecycle:
    //    - Strictly absent when up to date
    //    - Appears when a newer release exists
    //    - Muting push keeps quick button visible
    //    - Skipping version hides quick button
    assert.equal(await page.locator("[data-update-quick]").count(), 0);
    assert.equal(await page.locator("[data-update-banner]").count(), 0);
    if (stateDir) {
      fs.writeFileSync(
        path.join(stateDir, "update-check.json"),
        JSON.stringify({
          repo: "dayi233/ai-harness-mesh",
          checked_at: Math.floor(Date.now() / 1000),
          latest_version: "2.1.0",
          tag_name: "v2.1.0",
          release_name: "AI Harness Mesh v2.1.0",
          release_url: "https://github.com/dayi233/ai-harness-mesh/releases/tag/v2.1.0",
          release_notes: "UI E2E simulated release notes.",
          published_at: "2027-01-10T08:00:00Z",
          windows_zip_name: "ai-harness-mesh-2.1.0-windows-x64.zip",
          windows_zip_url: "https://github.com/dayi233/ai-harness-mesh/releases/download/v2.1.0/ai-harness-mesh-2.1.0-windows-x64.zip",
          sha256_url: "https://github.com/dayi233/ai-harness-mesh/releases/download/v2.1.0/SHA256SUMS.txt",
          last_error: ""
        }),
        "utf-8"
      );
      const quickBtn = page.locator("[data-update-quick]");
      const banner = page.locator("[data-update-banner]");
      await quickBtn.waitFor();
      await banner.waitFor();
      assert.match(await quickBtn.innerText(), /2\.1\.0/);
      // Mute push banner long-term -> banner vanishes, quick button remains
      await banner.locator('[data-act="update-notify-mode"][data-val="button_only"]').click();
      await banner.waitFor({ state: "detached" });
      assert.equal(await quickBtn.count(), 1);
      // Open update dialog -> verify official GitHub link -> skip this version -> quick button hides
      await quickBtn.click();
      const relHref = await dlg.locator('a[href^="https://github.com/dayi233/ai-harness-mesh/releases/"]').first().getAttribute("href");
      assert.ok(relHref && relHref.includes("v2.1.0"), "Expected official GitHub release link");
      await dlg.locator('[data-upd-pref="skip"]').click();
      await quickBtn.waitFor({ state: "detached" });
    }

    assert.deepEqual(errors, []);
  } catch (e) {
    console.log("Browser errors", errors);
    console.log((await page.locator("body").innerText()).slice(-800));
    throw e;
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
