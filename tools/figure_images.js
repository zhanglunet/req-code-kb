// Pictures of the developer page's figures (site/figures.py) for the README and
// docs/, light and dark. Run again after changing a figure:
//
//   python3 site/sitegen.py --out /tmp/site
//   node tools/figure_images.js /tmp/site
//
// Needs Playwright with Chromium.
const path = require('path');
const { pathToFileURL } = require('url');
const { chromium } = require('playwright');

const NAMES = ['problem', 'usage', 'inside'];

(async () => {
  const page_url = pathToFileURL(path.resolve(process.argv[2], 'developers', 'index.html')).href;
  const out = path.join(__dirname, '..', 'docs', 'images');
  const browser = await chromium.launch();
  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage({
      viewport: { width: 1080, height: 900 }, deviceScaleFactor: 2, colorScheme: theme,
    });
    await page.goto(page_url);
    // Links do not work in a picture: the text around it carries the note.
    await page.addStyleTag({ content:
      '.fig-note, .site-header, .back-to-top { display: none !important; }'
      + '.fig { border-radius: 0; box-shadow: none; }' });
    const figures = page.locator('.fig');
    if (await figures.count() !== NAMES.length) throw new Error('NAMES does not match the figures');
    for (const [i, name] of NAMES.entries()) {
      await figures.nth(i).screenshot({ path: path.join(out, `figure-${name}-${theme}.png`) });
    }
  }
  await browser.close();
})();
