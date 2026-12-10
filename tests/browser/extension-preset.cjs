// Disposable HTTPS loopback fixture only (agent-connect-fixture.py): FIXTURE_JSON, CHROME, EXTENSION
// (extension/dist/chrome built with `build.py --server <the fixture's origin>`), NODE_PATH.
// Where the Server field's first value comes from: a saved server, else the server whose account page
// is open (its meta tag, only for the page's own origin), else the build's server. Connect goes there
// without typing. The sign-in is cut short: /oauth/authorize answers 404. The account pages here are
// routed stand-ins; tests/test_extension_keys.py checks the real page's tag.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright-core');
const base = new URL(JSON.parse(fs.readFileSync(process.env.FIXTURE_JSON)).base);
assert.equal(base.hostname, '127.0.0.1');
const POPUP = 'chrome-extension://ndianfncllmhgafjpfoigihmghbjdoaj/popup.html';
const ART = 'https://art.example.org';
const page = meta => `<!doctype html><title>Your account</title>${meta ? `<meta name="agent-artifacts-server" content="${meta}">` : ''}<p>Account`;
const PAGES = {[`${ART}/account`]: page(ART), 'https://other.example.org/account': page(ART), 'https://plain.example.org/': page('')};

(async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ext-preset-'));
  const ext = path.join(dir, 'extension');
  fs.cpSync(process.env.EXTENSION, ext, {recursive: true});
  assert.match(fs.readFileSync(path.join(ext, 'popup.js'), 'utf8'), new RegExp(`const PRESET_SERVER = "${base.origin}";`),
    'build the extension with --server set to the fixture');
  const manifest = JSON.parse(fs.readFileSync(path.join(ext, 'manifest.json')));
  // The browser's own prompt cannot be answered from here; the example pages stand in for the tab activeTab grants.
  manifest.host_permissions = [`${base.origin}/*`, 'https://*.example.org/*'];
  fs.writeFileSync(path.join(ext, 'manifest.json'), JSON.stringify(manifest));
  const ctx = await chromium.launchPersistentContext(path.join(dir, 'profile'), {executablePath: process.env.CHROME, headless: true,
    ignoreHTTPSErrors: true, args: [`--disable-extensions-except=${ext}`, `--load-extension=${ext}`, '--ignore-certificate-errors', '--headless=new']});
  try {
    await ctx.route(`${base.origin}/oauth/authorize`, route => route.fulfill({status: 404, body: ''}));
    await ctx.route(/\.example\.org\//, route => route.fulfill({contentType: 'text/html', body: PAGES[route.request().url()] ?? ''}));
    let [sw] = ctx.serviceWorkers();
    sw ||= await ctx.waitForEvent('serviceworker');
    // The tab the toolbar button was pressed on: a window of its own, as the popup's own tab is not that tab.
    const tabOf = url => sw.evaluate(async url => {
      const w = await chrome.windows.create({url, focused: true});
      const id = w.tabs[0].id;
      await new Promise(done => { const look = () => chrome.tabs.get(id).then(t => t.status === 'complete' ? done() : setTimeout(look, 100)); look(); });
      const t = await chrome.tabs.get(id);
      return {id, windowId: w.id, url: t.url};
    }, url);
    const field = async (tab, saved = {}) => {
      await sw.evaluate(d => chrome.storage.local.clear().then(() => chrome.storage.local.set(d)), saved);
      const p = await ctx.newPage();
      if (tab) await p.addInitScript(t => { chrome.tabs.query = async () => [t]; }, tab);
      await p.goto(POPUP);
      await p.getByRole('heading', {name: 'Connect to a server', exact: true}).waitFor();
      return [p, await p.getByLabel('Server', {exact: true}).inputValue()];
    };

    const [account, other, plain] = [await tabOf(`${ART}/account`), await tabOf('https://other.example.org/account'), await tabOf('https://plain.example.org/')];
    let [p, value] = await field(account);
    assert.equal(value, ART, 'the open account page names its server');
    await p.close();
    [p, value] = await field(other);
    assert.equal(value, base.origin, 'a tag naming another origin is ignored: the build\'s server');
    await p.close();
    [p, value] = await field(plain);
    assert.equal(value, base.origin, 'a page without the tag: the build\'s server');
    await p.close();
    [p, value] = await field(account, {server: 'https://saved.example'});
    assert.equal(value, 'https://saved.example', 'a saved server wins over the page');
    await p.close();

    [p, value] = await field(null); // the popup's own tab: no page to read
    assert.equal(value, base.origin, 'the build\'s server on first run');
    await p.getByRole('button', {name: 'Connect', exact: true}).click();
    await p.getByRole('heading', {name: 'This server has no accounts', exact: true}).waitFor();
    assert.equal((await p.evaluate(() => chrome.storage.local.get('server'))).server, base.origin, 'saved as shown');
    console.log('server field: the account page\'s server, then the build\'s; a saved one wins; Connect without typing OK');
  } finally { await ctx.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
