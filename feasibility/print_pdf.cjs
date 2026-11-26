const { chromium } = require('playwright');
const { readdir } = require('node:fs/promises');
const { homedir } = require('node:os');
const { join } = require('node:path');
const { pathToFileURL } = require('node:url');

async function launchCachedShell() {
  const cache = join(homedir(), 'Library', 'Caches', 'ms-playwright');
  const entries = await readdir(cache, { withFileTypes: true });
  let latest;
  let latestRevision = -1;
  for (const entry of entries) {
    if (!entry.isDirectory()) continue;
    const match = /^chromium_headless_shell-(\d+)$/.exec(entry.name);
    if (match && Number(match[1]) > latestRevision) {
      latest = entry.name;
      latestRevision = Number(match[1]);
    }
  }
  if (!latest) throw new Error(`No chromium_headless_shell-* directory in ${cache}`);
  const shell = process.platform === 'linux' ? 'chrome-headless-shell-linux64' : 'chrome-headless-shell-mac-arm64';
  const executablePath = join(cache, latest, shell, 'chrome-headless-shell');
  return chromium.launch({ headless: true, executablePath });
}

async function launchBrowser() {
  const executablePath = process.env.FEASIBILITY_CHROMIUM_PATH;
  if (executablePath) return chromium.launch({ headless: true, executablePath });

  const attempts = [
    ['Default launch', () => chromium.launch({ headless: true })],
    ['Cached headless shell', launchCachedShell],
    ['Chromium channel', () => chromium.launch({ headless: true, channel: 'chromium' })],
  ];
  const failures = [];
  for (const [label, launch] of attempts) {
    try {
      return await launch();
    } catch (error) {
      failures.push(`${label}: ${error.message}`);
    }
  }
  throw new Error(['All Chromium launch attempts failed.', ...failures].join('\n'));
}

async function main() {
  const [input, output] = process.argv.slice(2);
  if (!input || !output) throw new Error('Usage: node print_pdf.cjs INPUT.html OUTPUT.pdf');
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage();
    await page.goto(pathToFileURL(input).href, { waitUntil: 'commit' });
    // The local document may reference remote styles and scripts.
    await page.waitForSelector('.checks', { state: 'attached' });
    const formMap = await page.locator('[data-print-map]').count();
    if (formMap) {
      await page.emulateMedia({ media: 'print' });
      try {
        await page.waitForFunction(() => document.documentElement.dataset.mapReady === '1',
          undefined, { timeout: 15000 });
      } catch (error) {
        if (error.name !== 'TimeoutError') throw error;
      }
    } else if (await page.locator('#map').count()) {
      try {
        await page.waitForFunction(() => document.querySelector('#map').dataset.state !== 'loading',
          undefined, { timeout: 8000 });
      } catch (error) {
        if (error.name !== 'TimeoutError') throw error;
        await page.evaluate(() => {
          const element = document.querySelector('#map');
          element.textContent = '지도 로딩 시간 초과';
          element.dataset.state = 'failed';
          window.stop();
        });
      }
    }
    await page.pdf({ path: output, format: 'A4', printBackground: true, preferCSSPageSize: true });
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
