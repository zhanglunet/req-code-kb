// The picture of a result page on the homepage. Run again after
// tools/site_demo.py has changed site/demo/microblog/map.html:
//
//   node tools/map_image.js
//
// Needs Playwright with Chromium.
const path = require('path');
const { pathToFileURL } = require('url');
const { chromium } = require('playwright');

(async () => {
  const site = path.join(__dirname, '..', 'site');
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1200, height: 1040 }, deviceScaleFactor: 1.5 });
  await page.goto(pathToFileURL(path.join(site, 'demo', 'microblog', 'map.html')).href);
  await page.screenshot({ path: path.join(site, 'assets', 'map-business.png') });
  await browser.close();
})();
