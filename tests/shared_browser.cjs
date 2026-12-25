const {chromium}=require(process.env.PW_MODULE||"playwright");
(async()=>{
 const browser=await chromium.launch({channel:"chrome",headless:true});
 try{
 const p=await browser.newPage({viewport:{width:1450,height:920}});
 p.setDefaultTimeout(18000);
 const errors=[];p.on("pageerror",e=>errors.push(e.message));
 p.on("response",r=>{if(!r.ok() && !(r.status()===400 && ["/api/native-models","/api/workspace/validate"].some(path=>r.url().endsWith(path)))) errors.push(r.url())});
 p.on("response",async r=>{if(r.url().endsWith("/api/native-models"))console.log(await r.json().then(x=>x.current||x.error))});
 const boot=process.env.MESH_BOOTSTRAP_TOKEN ? "/?bootstrap="+encodeURIComponent(process.env.MESH_BOOTSTRAP_TOKEN) : "";
 await p.goto("http://127.0.0.1:"+process.argv[2]+boot);
 const act=a=>p.locator('[data-act="'+a+'"]:visible').first();
 await act('open-settings').click();
 const agy=p.locator("#settingsDrawer [data-agy-model]").first();
 await agy.waitFor();
 await p.locator('#settingsDrawer [data-adapter="antigravity"] [data-plugin="warning"]').waitFor();
 await p.locator("#settingsDrawer").screenshot({path:"build/check-settings.png"});
 for (const value of ["mock-id-medium",""]){
   const [response]=await Promise.all([p.waitForResponse(r=>r.url().endsWith("/api/agy-model")),agy.selectOption(value)]);
   if(!response.ok() || (await response.json()).model!==value)throw Error("dispatch setting");
   await p.waitForFunction(v=>overviewData.agy_model.model===v && document.querySelector("#settingsDrawer [data-agy-model]")?.value===v,value);
 }
 await p.waitForFunction(()=>document.querySelector('#settingsDrawer [data-option="model"]')?.selectedOptions[0].textContent.includes("host-demo"));
 const fs=require('fs'),cfg=require('path').join(require('path').dirname(process.argv[3]),"config.toml");
 const prefs=require("path").join(require("path").dirname(process.argv[3]),"fixture-agy.json");
 await p.locator('#settingsDrawer details[data-adapter-options="antigravity"] summary').click();
 await p.locator('#settingsDrawer [data-agy-evidence]').waitFor();
 if(!(await p.locator('#settingsDrawer [data-agy-evidence]').innerText()).includes("2"))
   throw Error("Expected two CLI IDs, independent of the history entry");
 await act("agy-catalog").click();
 p.once("dialog",dialog=>dialog.accept());
 await act("agy-follow").click();
 await p.waitForFunction(()=>overviewData.agy_model.cli_linked&&overviewData.agy_model.model==="demo-test-low");
 const strengthAgy=p.locator('#settingsDrawer [data-agy-effort]');
 const [updated]=await Promise.all([p.waitForResponse(r=>r.url().endsWith("/api/agy-model")),strengthAgy.selectOption("demo-test-high")]);
 if(!updated.ok()||JSON.parse(fs.readFileSync(prefs,"utf8")).model!=="Demo High")throw Error("AGY preference did not reach isolated CLI config");
 await p.waitForFunction(()=>document.querySelector("#settingsDrawer [data-agy-model]")?.value==="demo-test-high");
 fs.writeFileSync(prefs,'{"model":"Demo Low","unrelated":3}');
 await p.waitForFunction(()=>document.querySelector("#settingsDrawer [data-agy-effort]")?.value==="demo-test-low");
 await act("agy-follow").click();
 await p.waitForFunction(()=>!overviewData.agy_model.cli_linked&&overviewData.agy_model.model==="");
 console.log("PASS opt-in CLI default, variant, config refresh and unlink (fixture catalog)");
 fs.writeFileSync(cfg,'model = "example-v2"\nmodel_reasoning_effort = "high"');
 await p.waitForFunction(()=>document.querySelector('#settingsDrawer [data-option="model"]')?.selectedOptions[0].textContent.includes("example-v2") && document.querySelector('#settingsDrawer [data-option="effort"]')?.selectedOptions[0].textContent.includes("high"));
 await p.locator('#settingsDrawer [data-runtime="codex"]').screenshot({path:"build/follow.png"});
 const models=p.locator('#settingsDrawer [data-runtime="codex"] select[data-option="model"]');
 const first=process.argv[4];
 await Promise.all([p.waitForResponse(r=>r.url().endsWith('/api/native-models') && r.request().method()==="POST"),models.selectOption(first)]);
 await p.waitForFunction(x=>document.querySelector('#settingsDrawer [data-option="model"]').value===x,first);
 const strength=p.locator('#settingsDrawer [data-runtime="codex"] [data-option="effort"]:visible').first();
 await strength.waitFor();
 await p.waitForFunction(()=>!document.querySelector('#settingsDrawer [data-runtime="codex"] [data-option="effort"]')?.disabled);
 for(const level of ["medium","high"]){
   await Promise.all([p.waitForResponse(r=>r.url().endsWith('/api/native-models')),strength.selectOption(level)]);
   await p.waitForFunction(x=>document.querySelector('#settingsDrawer [data-runtime="codex"] [data-option="effort"]').value===x,level);
 }
 await p.locator('#settingsDrawer [data-runtime="codex"]').screenshot({path:'build/row.png'});
 await p.reload();
 await act('open-settings').click();

 await strength.waitFor();
 if(await strength.inputValue()!=="high" || await p.locator('#settingsDrawer [data-runtime="codex"] select[data-option="model"]').inputValue()!==first) throw Error("refresh mismatch");
 if(await p.locator("#sharedScan").isVisible() || await p.locator('[data-act="agy-dispatch"]').isVisible())
   throw Error("Advanced adapter actions leaked into the everyday card");
 await p.locator('#settingsDrawer details[data-adapter-options="codex"] summary').click();
 await p.click("#sharedScan");
 await p.waitForFunction(()=>document.querySelector("#sharedTarget")?.options.length>1);
 await p.selectOption("#sharedTarget",{index:1});
 await p.waitForFunction(()=>document.querySelector('#settingsDrawer [data-option="effort"]')?.value==="low");
 await strength.selectOption("medium");
 await p.waitForFunction(()=>document.querySelector('#settingsDrawer [data-option="effort"]')?.value==="medium"&&!document.querySelector('#settingsDrawer [data-option="effort"]').disabled);
 const chosen=await p.locator("#sharedTarget").inputValue();
 await p.reload();
 await act("open-settings").click();
 await p.waitForFunction(x=>document.querySelector('#settingsDrawer [data-runtime="codex"]')?.dataset.thread===x &&
    document.querySelector('#settingsDrawer [data-runtime="codex"] [data-option="effort"]')?.value==="medium",chosen);
 if(await p.locator("#sharedScan").isVisible())throw Error("Advanced actions should start collapsed");
 await p.locator('#settingsDrawer [data-runtime="codex"]').screenshot({path:"build/shared-row.png"});
 await p.locator('#settingsDrawer [data-act="close-settings"]').click();
 await act('open-new-mission').click();
 await p.locator('[data-runtime="codex"] [data-option="model"]:visible').first().waitFor();
 await p.fill('[data-key="title"]','ui test');await p.fill('[data-key="goal"]','test');
 const path=require('path'), folder=path.join(path.dirname(process.argv[3]),"my project 目录");
 const mount=p.locator('[data-folder=add]');
 async function addMount(dir){
   await mount.click();
   await p.fill('#mountPath',dir);
   await p.locator("dialog [data-add]").click();
 }
 await addMount(folder);
 const toggle=p.locator('[data-folder=mode]');
 await toggle.waitFor();
 if(!/RO/.test(await toggle.innerText()))throw Error("mount was not read-only");
 await addMount(folder);
 await p.locator("dialog [role=alert]").getByText(/重复/).waitFor();
 await p.locator("dialog [data-close]").click();
 await toggle.click();
 await p.locator('[data-folder=goal]').click();
 if(!(await p.inputValue('[data-key=goal]')).includes('@"'+folder+'"'))throw Error("path not referenced");
 await p.screenshot({path:"build/check-mission.png"});
 async function attach(file){
 const [chooser]=await Promise.all([p.waitForEvent("filechooser"),act('file-add').click()]);
 await chooser.setFiles(file);
 }
 await attach({name:'image.png',mimeType:'image/png',buffer:Buffer.from("iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAKklEQVR4nO3NQQkAAAgEsLN/MbtYwhQ+hMH+y3SdikAgEAgEAoFAIPgSLB/90FskLWttAAAAAElFTkSuQmCC","base64")});
 await act('file-remove').waitFor();await act("submit-new-mission").evaluate(el=>{el.click();el.click()});
 await p.locator('#composerInput').waitFor();
 await p.click('#mountRefBtn');await p.click('[data-ref="0"]');
 if(!(await p.inputValue("#composerInput")).includes(folder))throw Error("composer path missing");
 await p.locator('.subtab[data-val="charter"]').click();
 await p.locator('[data-folder="grant"]').first().click();
 if(await p.locator('[data-bind="charter-paths"]').first().inputValue()!==folder)throw Error("charter grant missing");
 await p.locator('.subtab[data-val="dialogue"]').click();
 if(!(await p.inputValue("#composerInput")).includes(folder))throw Error("draft lost on tab change");
 await attach(process.argv[3]);
 await p.locator('dialog input[type=checkbox]').first().check();
 await p.locator('dialog button').click();
 await p.selectOption('#recipientSelect','codex');
 await p.locator('#runtimeComposer select[data-option="model"]').waitFor();
 await p.fill('#composerInput','check');
 const [res]=await Promise.all([p.waitForResponse(r=>r.url().endsWith('/api/send')),p.click('#sendMsgBtn')]);
 if(!res.ok())throw Error(await res.text());
 await p.locator('#meshChips .mini-pill').waitFor({state:"detached"});
 await p.locator('#composerInput').evaluate(el=>{
   const dt=new DataTransfer();dt.items.add(new File(["hello"],"test.txt",{type:"text/plain"}));
   el.dispatchEvent(new ClipboardEvent("paste",{clipboardData:dt,bubbles:true,cancelable:true}));
 });
 await act("file-remove").waitFor();
 await act("withdraw-directive").click();
 await p.getByText("补充指令 · 已撤回",{exact:true}).waitFor();
 p.once("dialog",async d=>await d.accept());
 const [stopped]=await Promise.all([p.waitForResponse(r=>r.url().endsWith("/control")),act("mission-cancel").click()]);
 if(!stopped.ok() || (await stopped.json()).mission.status!=="cancelled")throw Error("cancel failed");
 await act("open-new-mission").click();
 if(await p.locator('[data-act="file-remove"]:visible').count())throw Error("draft crossed threads");
 await p.fill('[data-key="goal"]',"Summarize the notes");
 await act("suggest-team").click();
 await p.locator("dialog [data-close-team]").click();
 if(await p.locator('[data-bind="nm-role"]').count())throw Error("Preview changed draft");
 await act("suggest-team").click();
 await p.locator("dialog [data-apply-team]").click();
 const role=p.locator('[data-bind="nm-role"]');
 await role.fill("Check timing evidence");
 await act("toggle-nm-auto").click();
 if(await role.inputValue()!=="Check timing evidence")throw Error("Role edit lost");
 console.log("PASS suggested team preview, opt-in draft and role editing");
 await p.getByText("手动分步确认",{exact:true}).first().waitFor();
 if(errors.length)throw Error(errors.join(",")); console.log("Browser OK");
 }finally{await browser.close()}
})().catch(e=>{console.log(e);process.exitCode=1});
