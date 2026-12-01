/* Local, synthetic browser verification. Supply temporary test dependencies and a Chrome binary. */
import { strict as assert } from "node:assert";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, realpath, readFile, rm } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { once } from "node:events";

const [moduleRoot, chrome, python, output] = process.argv.slice(2);
assert(moduleRoot && chrome && python && output, "Pass module-root, Chrome, Python and output directory.");
const require = createRequire(path.join(moduleRoot, "package.json"));
const { chromium } = require("playwright-core");
const axePath = require.resolve("axe-core/axe.min.js");
const fixture = await realpath(await mkdtemp("/private/tmp/andes-observatory-browser-run-"));
const archive = path.join(fixture, "archive");
await mkdir(output, { recursive: true });
const processHandle = spawn(python, ["-m", "observatory", "--archive", archive, "demo", "--serve"],
  { stdio: ["ignore", "pipe", "pipe"] });

async function ready() {
  const cutoff = setTimeout(() => processHandle.kill(), 12000);
  const lines = /^Open (http:\/\/127\.0\.0\.1:\d+\/observatory\/[a-f0-9]+\/)\nLaunch secret ([-_A-Za-z0-9]+)\n/m;
  try {
    let stdout = "";
    for await (const chunk of processHandle.stdout) {
      stdout += chunk;
      const match = lines.exec(stdout);
      if (match) return [match[1], match[2]];
    }
    throw new Error("Synthetic server did not start");
  } finally {
    clearTimeout(cutoff);
  }
}

const evidence = { screenshots: {}, axe: {}, externalRequests: 0, pages: [] };
let browser;
try {
  const [base, secret] = await ready();
  const origin = new URL(base).origin;
  browser = await chromium.launch({ executablePath: chrome, headless: true,
    args: ["--disable-background-networking", "--disable-component-update", "--disable-sync"] });
  evidence.chrome = browser.version();
  evidence.playwright = require("playwright-core/package.json").version;
  evidence.axeVersion = require("axe-core/package.json").version;
  const network = async (route) => {
    if (new URL(route.request().url()).origin !== origin) {
      evidence.externalRequests += 1;
      await route.abort();
    } else {
      await route.continue();
    }
  };

  async function signIn(context) {
    await context.route("**/*", network);
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    const traffic = [];
    page.on("response", (response) => traffic.push([response.request().method(), response.url().split("/").at(-1).split("?")[0], response.status()]));
    page.on("pageerror", (error) => traffic.push(["script", error.message]));
    await page.goto(base);
    await page.getByLabel("Launch secret").fill(secret);
    await page.getByRole("button", { name: "Open dashboard" }).click();
    try {
      await page.getByRole("heading", { name: "Event families", exact: true }).waitFor({timeout: 5000});
    } catch {
      throw new Error("Dashboard did not render " + JSON.stringify(traffic) + " " + (await page.locator("body").innerText()).slice(0, 160));
    }
    return page;
  }

  async function audit(page, label) {
    // Inject through the browser automation channel to keep production CSP intact.
    const axe = await readFile(axePath, "utf8");
    const result = await page.evaluate(async (source) => {
      await (0, eval)(source);
      return window.axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21aa"] } });
    }, axe);
    evidence.axe[label] = { passed: result.passes.length, violations: result.violations.map((item) => item.id) };
    assert.equal(result.violations.length, 0, JSON.stringify(evidence.axe[label]));
  }

  async function screenshot(page, name) {
    const bytes = await page.screenshot({ path: path.join(output, name), fullPage: true, animations: "disabled" });
    evidence.screenshots[name] = createHash("sha256").update(bytes).digest("hex");
  }

  const desktop = await browser.newContext({ viewport: { width: 1440, height: 1040 }, colorScheme: "light" });
  const preAuth = await desktop.request.get(base + "api?view=overview");
  assert.equal(preAuth.status(), 401);
  const page = await signIn(desktop);
  assert.equal((await desktop.cookies()).filter((cookie) => cookie.httpOnly && cookie.sameSite === "Strict").length, 1);
  assert.match(await page.locator(".metrics").innerText(), /1,560/);
  assert.match(await page.locator(".metrics").innerText(), /12/);
  assert.match(await page.locator("#dataset").innerText(), /Synthetic archive/);
  await audit(page, "desktopOverview");
  await screenshot(page, "overview.png");

  const api = await desktop.request.get(base + "api?view=overview&provenance=observed");
  const properties = await api.json();
  assert.equal(properties.metrics.find((item) => item.id === "total_tokens").value, 1560);
  await page.getByLabel("Provenance", { exact: true }).selectOption("observed");
  await page.getByRole("button", { name: "Apply filters" }).click();
  await page.waitForFunction(() => document.getElementById("results").getAttribute("aria-busy") === "false");
  assert.match(await page.locator(".metrics").innerText(), /1,560/);
  assert.equal(await page.getByText("human correction", { exact: true }).count(), 0);
  await page.getByRole("button", { name: "Clear", exact: true }).click();

  for (const title of ["Projects", "Skills", "Experiments", "Improvement opportunities", "Data and privacy"]) {
    await page.getByRole("button", { name: title, exact: true }).click();
    await page.getByRole("heading", { name: title, level: 1, exact: true }).waitFor();
    await page.waitForFunction(() => document.getElementById("results").getAttribute("aria-busy") === "false");
    assert(!((await page.locator("#status").innerText()).includes("could not")));
    evidence.pages.push(title);
  }
  await page.getByRole("button", { name: "Tasks", exact: true }).click();
  await page.getByLabel("Search this view").fill("synthetic");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await page.getByRole("button", { name: "synthetic-task", exact: true }).click();
  await page.getByRole("heading", { name: "Task timeline" }).waitFor();
  assert.equal(await page.locator("#records tbody tr").count(), 2);
  assert.equal(await page.locator("#records script").count(), 0);
  await page.locator("#records details summary").first().click();
  assert.match(await page.locator("#records details[open] pre").innerText(), /schema_version|context_sha256/);
  await audit(page, "taskDetail");
  await screenshot(page, "task-evidence.png");

  const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 1,
    isMobile: true, hasTouch: true, colorScheme: "dark" });
  const small = await signIn(mobile);
  assert.equal(await small.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  assert.equal(await small.locator("html").getAttribute("data-theme"), "dark");
  await audit(small, "mobileOverview");
  await screenshot(small, "mobile-dark.png");
  await small.getByRole("button", { name: "Light theme" }).click();
  assert.equal(await small.locator("html").getAttribute("data-theme"), "light");
  await small.getByLabel("Provenance", { exact: true }).selectOption("inferred");
  await small.getByRole("button", { name: "Apply filters" }).click();
  await small.getByText("No observations match these filters.", { exact: true }).waitFor();
  await small.route("**/api?*", (route) => route.fulfill({ status: 500, body: "" }));
  await small.getByRole("button", { name: "Refresh" }).click();
  await small.getByText("Observations could not be loaded.", { exact: false }).waitFor();
  await page.getByRole("button", { name: "Back to tasks" }).click();
  await page.getByLabel("Search this view").fill("<img src=x onerror=alert(1)>");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await page.getByText("No records match this selection.", { exact: true }).waitFor();
  assert.equal(await page.locator("img").count(), 0);
  assert.equal(evidence.externalRequests, 0);
  console.log(JSON.stringify(evidence, null, 2));
} finally {
  if (browser) await browser.close();
  if (processHandle.exitCode === null && processHandle.signalCode === null) {
    processHandle.kill();
    await once(processHandle, "exit");
  }
  await rm(fixture, { recursive: true, force: true });
}
