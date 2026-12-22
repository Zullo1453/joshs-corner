/* Run with Playwright installed in the developer browser-test environment. */
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    const page = await browser.newPage();
    await page.setContent('<span class="watch-preview">&lt;img src="data:," onerror="window.previewProbe=1"&gt;</span><span class="book-preview">&lt;b&gt;literal&lt;/b&gt;</span>');
    await page.addScriptTag({ path: path.resolve(__dirname, "../app/static/js/rich_text.js") });
    await page.waitForTimeout(200);
    assert.equal(await page.evaluate(() => window.previewProbe), undefined);
    assert.equal(await page.locator(".book-preview").textContent(), "<b>literal</b>");
    assert.equal(await page.locator(".watch-preview img").count(), 0);
    console.log("Rich-text previews remain literal text.");
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
