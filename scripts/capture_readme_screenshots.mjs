/**
 * Capture AlphaFlow UI screenshots with data ready (for README).
 * Usage (from repo root):
 *   cd web && npm i -D playwright && npx playwright install chromium
 *   node scripts/capture_readme_screenshots.mjs
 */
import { createRequire } from "module";
import { mkdirSync } from "fs";
import { dirname, join } from "path";
import { fileURLToPath } from "url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = join(__dirname, "..");
const require = createRequire(join(ROOT, "web", "package.json"));
const { chromium } = require("playwright");

const OUT = join(ROOT, "docs", "images");
const BASE = process.env.ALPHAFLOW_WEB_URL || "http://127.0.0.1:9101";
const API = process.env.ALPHAFLOW_API_URL || "http://127.0.0.1:9100";

mkdirSync(OUT, { recursive: true });

async function waitApiStocks() {
  for (let i = 0; i < 40; i++) {
    try {
      const r = await fetch(`${API}/api/stocks?size=5&sort=change_pct&order=desc`);
      const j = await r.json();
      if ((j.items || []).length >= 3 && j.items[0]?.latest != null) {
        console.log(`API ready: ${j.total} stocks, sample=${j.items[0].symbol}`);
        // Prefer a liquid large-cap for detail screenshot
        return "600519";
      }
    } catch {
      /* retry */
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
  throw new Error("API stocks not ready");
}

async function shot(page, name, url, waitFn) {
  console.log(`→ ${name}: ${url}`);
  await page.goto(url, { waitUntil: "networkidle", timeout: 120000 });
  await page.waitForTimeout(1500);
  if (waitFn) await waitFn(page);
  await page.waitForTimeout(800);
  const path = join(OUT, name);
  await page.screenshot({ path, fullPage: false });
  console.log(`  saved ${path}`);
}

async function main() {
  const symbol = await waitApiStocks();
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({
    viewport: { width: 1520, height: 980 },
    colorScheme: "dark",
  });

  await shot(page, "01-dashboard.png", `${BASE}/`, async (p) => {
    await p.getByRole("heading", { name: "工作台" }).waitFor({ timeout: 30000 });
    await p.waitForTimeout(2000);
    // Prefer watchlist table in frame
    const wl = p.locator("table").first();
    if (await wl.count()) await wl.scrollIntoViewIfNeeded().catch(() => {});
  });

  await shot(page, "02-stocks.png", `${BASE}/stocks`, async (p) => {
    await p.getByRole("heading", { name: "行情中心" }).waitFor({ timeout: 30000 });
    // Clear any accidental multi-select filters
    await p.evaluate(() => {
      for (const sel of document.querySelectorAll("select[multiple]")) {
        for (const opt of sel.options) opt.selected = false;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
    await p.waitForTimeout(1500);
    for (let i = 0; i < 60; i++) {
      const rows = await p.locator("table tbody tr").count();
      const refreshing = await p.getByText("正在刷新").count();
      if (rows >= 10 && refreshing === 0) break;
      if (i === 8) {
        const btn = p.getByRole("button", { name: "手动刷新" });
        if (await btn.count()) await btn.click().catch(() => {});
      }
      await p.waitForTimeout(2000);
    }
    const rows = await p.locator("table tbody tr").count();
    if (rows < 5) throw new Error(`stocks table still sparse (${rows} rows)`);
    // Bring table into viewport so README shows many rows
    await p.locator("table").first().scrollIntoViewIfNeeded();
    await p.waitForTimeout(500);
  });

  await shot(page, "03-research.png", `${BASE}/research`, async (p) => {
    await p.getByRole("heading", { name: /研究/ }).waitFor({ timeout: 30000 });
    const factorTab = p.getByRole("button", { name: "因子库" });
    if (await factorTab.count()) {
      await factorTab.click();
      await p.waitForTimeout(2500);
    }
  });

  await shot(page, "04-roles.png", `${BASE}/roles`, async (p) => {
    await p.getByRole("heading", { name: "角色", exact: true }).waitFor({ timeout: 30000 });
    await p.getByText("策略经理").waitFor({ timeout: 30000 });
    await p.getByText("风控官").waitFor({ timeout: 15000 });
  });

  await shot(page, "05-chat.png", `${BASE}/chat`, async (p) => {
    await p.getByPlaceholder(/研究问题|分析/).waitFor({ timeout: 30000 });
    await p.waitForTimeout(1500);
  });

  await shot(page, "06-jobs.png", `${BASE}/jobs`, async (p) => {
    await p.getByRole("heading", { name: /任务/, exact: false }).first().waitFor({ timeout: 30000 });
    await p.waitForTimeout(2500);
  });

  await shot(page, "07-stock-detail.png", `${BASE}/stock/${symbol}`, async (p) => {
    await p.waitForTimeout(2000);
    // Page may show name (贵州茅台) more prominently than code
    for (let i = 0; i < 40; i++) {
      const hit =
        (await p.getByText(/茅台|600519|市盈率|换手率/).count()) +
        (await p.locator("canvas").count());
      if (hit >= 2) break;
      await p.waitForTimeout(1500);
    }
    await p.waitForTimeout(3500);
  });

  await shot(page, "08-plugins.png", `${BASE}/plugins`, async (p) => {
    await p.getByRole("heading", { name: "插件", exact: true }).waitFor({ timeout: 30000 });
    await p.waitForTimeout(3000);
  });

  try {
    const td = await fetch(`${API}/api/stocks/trade-dates?limit=8`).then((r) => r.json());
    const hist = (td.items || []).find((x) => (x.count || 0) >= 100);
    if (hist) {
      await shot(
        page,
        "09-stocks-asof.png",
        `${BASE}/stocks?as_of=${hist.trade_date}`,
        async (p) => {
          await p.getByRole("heading", { name: "行情中心" }).waitFor({ timeout: 30000 });
          await p.evaluate(() => {
            for (const sel of document.querySelectorAll("select[multiple]")) {
              for (const opt of sel.options) opt.selected = false;
              sel.dispatchEvent(new Event("change", { bubbles: true }));
            }
          });
          for (let i = 0; i < 40; i++) {
            const rows = await p.locator("table tbody tr").count();
            if (rows >= 8) break;
            await p.waitForTimeout(1500);
          }
          await p.locator("table").first().scrollIntoViewIfNeeded();
          await p.waitForTimeout(500);
        }
      );
    }
  } catch (e) {
    console.warn("skip as_of shot", e);
  }

  await browser.close();
  console.log("done →", OUT);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
