import { chromium } from "playwright";
import { readFile } from "node:fs/promises";
import assert from "node:assert/strict";
const config = JSON.parse(await readFile(process.argv[2] + "/api.json"));
assert.match(config.url, /^http:\/\/127\.0\.0\.1:\d+$/);
const { ticket } = await (
  await fetch(config.url + "/api/v1/ticket", {
    method: "POST",
    headers: { Authorization: "Bearer " + config.token },
  })
).json();
const browser = await chromium.launch({
  channel: "chrome",
  headless: true,
  args: ["--disable-background-networking"],
});
try {
  const p = await browser.newPage({ viewport: { width: 1440, height: 960 } });
  const errors = [];
  p.on("pageerror", (e) => errors.push(e.message));
  p.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text().slice(0, 120));
  });
  p.setDefaultTimeout(6000);
  await p.goto(config.url + "/#" + ticket);
  await p.waitForSelector("aside");
  await p.waitForTimeout(650);
  if (process.env.SCREEN) await p.screenshot({ path: process.env.SCREEN });
  for (let i = 0; i < 10; i++) {
    const button = p.locator("aside .nav").nth(i);
    await button.click();
    await p.waitForTimeout(140);
    assert.equal(
      await p.locator("h1").innerText(),
      await button.getAttribute("title"),
    );
    console.log(i, await p.locator("h1").innerText());
    if (i === 2) {
      await p.getByLabel("AI 主用").fill("2");
      await p.getByText("预览变更", { exact: true }).click();
      await p.getByText("返回", { exact: true }).click();
    }
    if (i === 3) {
      await p.locator("td .link").first().click();
      await p.getByLabel("关闭").click();
    }
    if (i === 4) {
      await p.getByText("添加规则").click();
      await p.getByPlaceholder("匹配内容").fill("test.example");
      await p.getByText("保存草稿").click();
      await p.getByText("测试匹配").click();
      await p.getByText("AI 主用 · builtin").waitFor();
    }
    if (i === 5) await p.getByText("撤销草稿").click();
  }
  await p.setViewportSize({ width: 390, height: 844 });
  await p.locator("aside .nav").first().click();
  await p.waitForTimeout(250);
  assert.equal(
    await p.evaluate(() => document.body.scrollWidth <= innerWidth),
    true,
  );
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
