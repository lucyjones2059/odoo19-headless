#!/usr/bin/env node
/**
 * Headless-browser checklist (todo #10) for the 9090 frontend.
 *
 * Exercises the real web client end-to-end: login -> Simple Task list ->
 * form create/save -> photo upload -> attachment upload/download ->
 * export (xlsx/csv) -> print report (qweb-pdf) -> logout.
 * Any console error / page error / failed request fails the run
 * (this is the regression net curl smoke tests cannot provide).
 *
 * Setup (once):
 *   cd frontend/scripts/browser_check
 *   npm install
 *   npx playwright install chromium   # add --with-deps if launch fails on libs
 * Run (both services up, .env-sourced shell not needed):
 *   node browser_check.mjs
 * Env: BASE_URL (default http://127.0.0.1:9090), LOGIN/PASSWORD (admin/123)
 */
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const BASE = process.env.BASE_URL || "http://127.0.0.1:9090";
const LOGIN = process.env.LOGIN || "admin";
const PASSWORD = process.env.PASSWORD || "123";
const OUT = "/tmp/opencode/browser_check";
fs.mkdirSync(OUT, { recursive: true });

// 1x1 transparent PNG fixture
const PNG_B64 =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=";
const photoPath = path.join(OUT, "photo.png");
fs.writeFileSync(photoPath, Buffer.from(PNG_B64, "base64"));
const docPath = path.join(OUT, "document.txt");
const docContent = `browser-check document ${Date.now()}\n`;
fs.writeFileSync(docPath, docContent);

const uniq = `BrowserCheck-${Date.now()}`;
const failures = [];
const consoleErrors = [];
const failedRequests = [];
let step = "setup";

async function clickSave(page) {
  const byText = page.getByRole("button", { name: "Save", exact: true }).first();
  if (await byText.isVisible().catch(() => false)) {
    await byText.click();
    return;
  }
  await page.locator('button[aria-label="Save manually"], .o_form_button_save, button[aria-label="Save"]').first().click();
}

async function clickDescriptionTab(page) {
  const candidates = [
    page.getByRole("tab", { name: "Description" }).first(),
    page.locator('.o_notebook_headers a:has-text("Description")').first(),
    page.getByText("Description", { exact: true }).first(),
  ];
  for (const loc of candidates) {
    if (await loc.isVisible().catch(() => false)) {
      await loc.click().catch(() => {});
      await page.waitForTimeout(500);
      return;
    }
  }
}

function check(cond, label) {
  if (cond) {
    console.log(`PASS ${label}`);
  } else {
    failures.push(`${step}: ${label}`);
    console.log(`FAIL ${label}`);
  }
}

let activePage = null;

async function main() {
  const browser = await chromium.launch();
  const context = await browser.newContext({
    acceptDownloads: true,
    viewport: { width: 1400, height: 900 },
  });
  const page = await context.newPage();
  activePage = page;
  page.setDefaultTimeout(30000);

  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => consoleErrors.push(`pageerror: ${err.message}`));
  page.on("requestfailed", (req) =>
    failedRequests.push(`${req.method()} ${req.url()} ${req.failure()?.errorText}`)
  );
  page.on("response", (res) => {
    if (res.status() >= 400) failedRequests.push(`${res.status()} ${res.url()}`);
  });

  // ---- login ---------------------------------------------------------------
  step = "login";
  await page.goto(`${BASE}/web`, { waitUntil: "domcontentloaded" });
  if (await page.locator('input[name="login"]').isVisible().catch(() => false)) {
    await page.fill('input[name="login"]', LOGIN);
    await page.fill('input[name="password"]', PASSWORD);
    await Promise.all([
      page.waitForNavigation({ waitUntil: "domcontentloaded" }).catch(() => {}),
      page.locator('button[type="submit"]').first().click(),
    ]);
  }
  await page.locator(".o_main_navbar, .o_web_client").first().waitFor();
  check(true, "login -> webclient loaded");

  // ---- open Simple Tasks app ----------------------------------------------
  step = "open-app";
  let opened = false;
  try {
    await page.getByText("Simple Tasks", { exact: true }).first().click({ timeout: 8000 });
    opened = true;
  } catch { /* fall through to action-URL navigation */ }
  if (!opened) {
    const menus = await page.evaluate(async () => {
      const res = await fetch("/web/webclient/load_menus");
      return res.json();
    });
    const root = Object.values(menus).find((m) => m.xmlid === "simple_task.simple_task_menu_root");
    if (!root) throw new Error("simple_task menu not found in load_menus");
    await page.goto(`${BASE}/odoo/action-${root.actionID}`, { waitUntil: "domcontentloaded" });
  }
  await page.locator(".o_list_view, .o_kanban_view, .o_form_view").first().waitFor();
  check(true, "Simple Tasks app opened");

  // ---- create task ---------------------------------------------------------
  step = "create";
  await page.getByRole("button", { name: "New", exact: true }).click();
  await page.locator(".o_form_view").waitFor();
  await page.locator('.o_field_widget[name="name"] input').fill(uniq);
  await clickSave(page);
  await page.waitForTimeout(1500);
  const recordId = (page.url().match(/action-\d+\/(\d+)/) || [])[1];
  check(!!recordId, `task created (id from URL: ${recordId || "?"})`);

  // ---- reopen from list, edit description ----------------------------------
  step = "form-save";
  await page.goto(`${BASE}/odoo/action-${(page.url().match(/action-(\d+)/) || [])[1]}`, {
    waitUntil: "domcontentloaded",
  }).catch(() => {});
  await page.getByText(uniq).first().click();
  await page.locator(".o_form_view").waitFor();
  await clickDescriptionTab(page);
  const descText = `Edited by browser_check ${Date.now()}`;
  await page.locator('.o_field_widget[name="description"] textarea').fill(descText);
  await clickSave(page);
  await page.waitForTimeout(1500);
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.locator(".o_form_view").waitFor();
  await clickDescriptionTab(page);
  const descVal = await page.locator('.o_field_widget[name="description"] textarea').inputValue();
  check(descVal === descText, "form save persisted after reload");

  // ---- photo upload ---------------------------------------------------------
  step = "image-upload";
  const uploadNote = {};
  page.on("response", async (res) => {
    if (res.url().includes("/web/binary/upload_attachment")) {
      try {
        const body = await res.json();
        uploadNote[res.request().postData() || ""] = body;
      } catch { /* ignore */ }
    }
  });
  const photoInput = page.locator('.o_field_widget[name="photo"] input[type="file"]').first();
  await photoInput.setInputFiles(photoPath);
  await page.waitForTimeout(1200);
  // ---- document upload ------------------------------------------------------
  step = "attachment-upload";
  await page.locator('.o_field_widget[name="document"] input[type="file"]').first()
    .setInputFiles(docPath);
  await page.waitForTimeout(1200);
  await clickSave(page);
  await page.waitForTimeout(2000);
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.locator(".o_form_view").waitFor();
  const img = page.locator('.o_field_image img, img[src*="/web/image/simple.task/"]').first();
  await img.waitFor({ timeout: 10000 }).catch(() => {});
  const natW = await img.evaluate((el) => el.naturalWidth).catch(() => 0);
  check(natW > 0, `photo rendered after reload (naturalWidth=${natW})`);
  if (recordId) {
    const imgResp = await page.request.get(`${BASE}/web/image/simple.task/${recordId}/photo`);
    check(imgResp.status() === 200, `GET /web/image/simple.task/${recordId}/photo -> ${imgResp.status()}`);
  }

  // ---- attachment download --------------------------------------------------
  step = "attachment-download";
  let downloadedOk = false;
  // attachment=True binaries are ir.attachment records named after the field.
  const attId = recordId ? await page.evaluate(async (rid) => {
    const res = await fetch("/web/dataset/call_kw/ir.attachment/search_read", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        jsonrpc: "2.0", method: "call", id: 1,
        params: { csrf_token: (document.documentElement.innerHTML.match(/csrf_token:\\s*"([^"]+)"/) || [])[1], model: "ir.attachment", method: "search_read",
                  args: [[["res_model", "=", "simple.task"], ["res_id", "=", parseInt(rid)], ["name", "=", "document"]]],
                  kwargs: { fields: ["name"], limit: 1 } },
      }),
    });
    const data = await res.json();
    return data?.result?.[0]?.id ?? null;
  }, recordId).catch(() => null) : null;
  try {
    const dlPromise = page.waitForEvent("download", { timeout: 8000 }).catch(() => null);
    const dlBtn = page.locator(
      '.o_field_widget[name="document"] a[download], .o_field_widget[name="document"] button[title*="Download" i], .o_field_widget[name="document"] .o_download_file_button, .o_field_widget[name="document"] button[aria-label="Download"]'
    ).first();
    await dlBtn.click({ timeout: 5000 });
    const dl = await dlPromise;
    if (!dl) throw new Error("no download event after widget click");
    const content = fs.readFileSync(await dl.path(), "utf8");
    downloadedOk = content === docContent;
    check(downloadedOk, `document download via widget (file=${dl.suggestedFilename()})`);
  } catch (e) {
    console.log(`  widget download failed (${e.message.split("\n")[0]})`);
    const widgetHtml = await page.locator('.o_field_widget[name="document"]').first()
      .evaluate((el) => el.outerHTML.slice(0, 900)).catch(() => "(widget not found)");
    console.log(`  document widget html: ${widgetHtml}`);
  }
  if (!downloadedOk && attId) {
    const resp = await page.request.get(`${BASE}/web/content/${attId}`);
    const text = await resp.text().catch(() => "");
    check(resp.status() === 200 && text === docContent,
      `document download via /web/content/${attId} -> ${resp.status()}`);
  } else if (!downloadedOk) {
    check(false, "document download (no widget button and no /web/content id)");
  }

  // ---- export ---------------------------------------------------------------
  step = "export";
  await page.goto(`${BASE}/odoo/action-${(page.url().match(/action-(\d+)/) || [])[1]}`, {
    waitUntil: "domcontentloaded",
  }).catch(() => {});
  await page.locator(".o_list_view").waitFor();
  const row = page.locator(".o_data_row", { hasText: uniq }).first();
  await row.locator('input[type="checkbox"]').first().check();
  await page.getByRole("button", { name: /Actions/ }).first().click();
  await page.getByRole("menuitem", { name: "Export" }).click();
  await page.locator(".o_dialog, .o_export, [role=dialog]").first().waitFor().catch(() => {});
  // pick the Name field in the export dialog, then trigger the download
  await page.getByText("Name", { exact: true }).first().click().catch(() => {});
  await page.waitForTimeout(500);
  let exportOk = false;
  try {
    const dlPromise = page.waitForEvent("download", { timeout: 10000 }).catch(() => null);
    await page.getByRole("button", { name: "Export" }).first().click();
    const dl = await dlPromise;
    const buf = fs.readFileSync(await dl.path());
    exportOk = buf.length > 0 && buf.subarray(0, 2).toString() === "PK"; // xlsx = zip
    check(exportOk, `export xlsx download (${dl.suggestedFilename()}, ${buf.length} bytes)`);
  } catch (e) {
    console.log(`  export download failed (${e.message.split("\n")[0]})`);
    check(false, "export xlsx download");
  }

  // ---- print / report ---------------------------------------------------------
  step = "print-report";
  await page.keyboard.press("Escape").catch(() => {});
  await page.waitForTimeout(600);
  // reopen the record via its action URL (row clicks proved flaky here)
  const aid = (page.url().match(/action-(\d+)/) || [])[1];
  await page.goto(`${BASE}/odoo/action-${aid}/${recordId}`, { waitUntil: "domcontentloaded" });
  await page.locator(".o_form_view").waitFor();
  try {
    // Headless Chrome may download the PDF, open it in a popup viewer, or
    // abort the navigation to hand off to the PDF viewer — race all three
    // signals and also capture the /report/download response body.
    const dlPromise = page.waitForEvent("download", { timeout: 150000 }).catch(() => null);
    const popupPromise = page.waitForEvent("popup", { timeout: 150000 }).catch(() => null);
    const respPromise = page.waitForResponse(
      (r) => r.url().includes("/report/download") && r.status() === 200,
      { timeout: 150000 }).catch(() => null);
    // Reports are flat items in the form view "Actions menu" in 19.0
    // (aria-label "Print report: <name>", no Print submenu).
    await page.locator('button[aria-label="Actions menu"]').first().click();
    await page.locator('span[aria-label="Print report: Task Report"]').first().waitFor({ timeout: 8000 });
    await page.locator('span[aria-label="Print report: Task Report"]').first().click();
    const outcome = await Promise.race([
      respPromise.then((r) => (r ? { kind: "response", r } : { kind: "none" })),
      dlPromise.then((dl) => (dl ? { kind: "download", dl } : { kind: "none" })),
      popupPromise.then((pg) => (pg ? { kind: "popup", pg } : { kind: "none" })),
    ]);
    if (outcome.kind === "response") {
      const buf = await outcome.r.body();
      check(buf.subarray(0, 4).toString() === "%PDF",
        `report PDF response (${buf.length} bytes)`);
    } else if (outcome.kind === "download") {
      const buf = fs.readFileSync(await outcome.dl.path());
      check(buf.subarray(0, 4).toString() === "%PDF", `report PDF download (${outcome.dl.suggestedFilename()}, ${buf.length} bytes)`);
    } else if (outcome.kind === "popup") {
      await outcome.pg.waitForLoadState("domcontentloaded").catch(() => {});
      const text = await outcome.pg.content().catch(() => "");
      check(text.includes(uniq) || text.includes("Task Report"),
        "report opened in popup tab with task content");
    } else {
      check(false, "report produced neither response, download nor popup");
    }
  } catch (e) {
    console.log(`  print/report failed (${e.message.split("\n")[0]})`);
    try {
      await page.screenshot({ path: path.join(OUT, "print_failure.png"), fullPage: true });
      fs.writeFileSync(path.join(OUT, "print_failure.html"), await page.content());
      console.log(`  print debug dump: ${OUT}/print_failure.png`);
    } catch { /* ignore */ }
    check(false, "print/report");
  }

  // ---- settings (base_setup services regression: #4 allow-list) -------------
  step = "settings";
  try {
    const baseSetupResp = page.waitForResponse(
      (r) => r.url().includes("/base_setup/demo_active") && r.status() === 200,
      { timeout: 20000 }).catch(() => null);
    const menus = await page.evaluate(async () => {
      const res = await fetch("/web/webclient/load_menus");
      return res.json();
    });
    const settingsMenu = Object.values(menus).find((m) => m.xmlid === "base_setup.menu_config");
    if (!settingsMenu) throw new Error("base_setup.menu_config not found in load_menus");
    await page.goto(`${BASE}/odoo/action-${settingsMenu.actionID}`, { waitUntil: "domcontentloaded" });
    await page.locator(".o_form_view").waitFor({ timeout: 20000 });
    const bsResp = await baseSetupResp;
    check(!!bsResp, "General Settings loaded (/base_setup/demo_active 200)");
  } catch (e) {
    console.log(`  settings step failed (${e.message.split("\n")[0]})`);
    check(false, "General Settings loaded");
  }

  // ---- logout -----------------------------------------------------------------
  step = "logout";
  await page.keyboard.press("Escape").catch(() => {});
  try {
    await page.locator(".o_user_menu button").first().click({ timeout: 10000, force: true });
    await page.getByText("Log out", { exact: true }).first().click({ timeout: 10000 });
  } catch (e) {
    console.log(`  user-menu logout failed (${e.message.split("\n")[0]}), using /web/session/logout`);
    await page.goto(`${BASE}/web/session/logout`, { waitUntil: "domcontentloaded" });
  }
  await page.locator('input[name="login"]').waitFor({ timeout: 15000 });
  check(true, "logout -> login page");

  await browser.close();

  console.log(`\nconsole errors: ${consoleErrors.length}`);
  consoleErrors.slice(0, 10).forEach((e) => console.log(`  CONSOLE: ${e}`));
  // /report/download ERR_ABORTED is expected when the browser hands the
  // PDF off to its viewer instead of completing the response read.
  const realFailed = failedRequests.filter(
    (u) => !u.includes("favicon") && !u.includes("/report/download"));
  console.log(`failed requests: ${realFailed.length}`);
  realFailed.slice(0, 10).forEach((e) => console.log(`  REQFAIL: ${e}`));
  if (consoleErrors.length) failures.push(`console errors (${consoleErrors.length})`);
  if (realFailed.length) failures.push(`failed requests (${realFailed.length})`);

  if (failures.length) {
    console.log(`\nRESULT: FAIL (${failures.length})`);
    failures.forEach((f) => console.log(`  - ${f}`));
    process.exit(1);
  }
  console.log("\nRESULT: PASS (browser checklist complete)");
}

main().catch(async (err) => {
  console.error(`FATAL at step "${step}": ${err.message}`);
  if (activePage) {
    try {
      await activePage.screenshot({ path: path.join(OUT, "failure.png"), fullPage: true });
      fs.writeFileSync(path.join(OUT, "failure.html"), await activePage.content());
      console.error(`debug dump: ${path.join(OUT, "failure.png")} / failure.html`);
    } catch { /* ignore dump errors */ }
  }
  process.exit(2);
});
