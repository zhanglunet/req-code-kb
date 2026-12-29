// Pictures made from the logo and the 3D map: the opening picture of the README
// (light and dark), the social preview, and the logo as PNG. Run again after
// changing the logo, the map or the words below:
//
//   python3 tools/brand.py
//   python3 site/sitegen.py --out /tmp/site
//   node tools/brand_images.js /tmp/site
//
// Needs Playwright with Chromium.
const fs = require('fs');
const path = require('path');
const { pathToFileURL } = require('url');
const { chromium } = require('playwright');

const out = path.join(__dirname, '..', 'docs', 'brand');
const svg = (name) => fs.readFileSync(path.join(out, name), 'utf8');

(async () => {
  const home = pathToFileURL(path.resolve(process.argv[2], 'index.html')).href;
  const browser = await chromium.launch();

  // The map with the logo and the name beside it, in a frame of a given size.
  async function banner(file, theme, width, height, scale) {
    const page = await browser.newPage({
      viewport: { width, height }, deviceScaleFactor: scale, colorScheme: theme, reducedMotion: 'reduce',
    });
    await page.goto(home);
    await page.evaluate((logo) => {
      const words = document.createElement('div');
      words.className = 'b-words';
      words.innerHTML = logo + '<b>码需知</b><i>需求代码知识库 · reqkb</i><p>改系统之前，<br>先看清会<span>牵连到谁</span></p>';
      const frame = document.createElement('div');
      frame.className = 'b-frame';
      frame.append(words, document.getElementById('object-map'));
      document.body.replaceChildren(frame);
    }, svg(theme === 'dark' ? 'logo-dark.svg' : 'logo.svg'));
    await page.addStyleTag({ content: `
      body { display: block; min-height: 0; overflow: hidden; }
      .b-frame { display: grid; grid-template-columns: 340px 1fr; align-items: center; width: ${width}px; height: ${height}px; padding-left: 52px; overflow: hidden; }
      .b-words svg { display: block; width: 132px; height: 132px; margin: 0 0 14px -4px; }
      .b-words b { display: block; font-size: 58px; line-height: 1.15; font-weight: 800; color: var(--ink); }
      .b-words i { display: block; margin-top: 6px; font-style: normal; font-size: 19px; color: var(--muted); }
      .b-words p { margin: 26px 0 0; font-size: 27px; line-height: 1.4; font-weight: 700; color: var(--ink); }
      .b-words p span { color: var(--accent); }
      .omap-bar, .omap-about { display: none; }
      .omap-stage { margin: 0; }` });
    await page.waitForTimeout(500);
    await page.screenshot({ path: path.join(out, file) });
    await page.close();
  }
  await banner('hero-light.png', 'light', 1280, 660, 2);
  await banner('hero-dark.png', 'dark', 1280, 660, 2);
  await banner('social.png', 'light', 1280, 640, 1); // GitHub asks for 1280 by 640, under 1 MB

  async function icon(file, name, size, ground, inset) {
    const page = await browser.newPage({ viewport: { width: size, height: size } });
    await page.setContent(`<style>body{margin:0;background:${ground};display:grid;place-items:center;height:100vh}`
      + `svg{width:${size - 2 * inset}px;height:${size - 2 * inset}px}</style>` + svg(name));
    await page.screenshot({ path: path.join(out, file), omitBackground: true });
    await page.close();
  }
  await icon('icon-180.png', 'logo-small.svg', 180, '#f7f5ef', 24);
  await icon('logo-512.png', 'logo.svg', 512, 'transparent', 0);
  await icon('logo-dark-512.png', 'logo-dark.svg', 512, 'transparent', 0);
  await browser.close();
})();
