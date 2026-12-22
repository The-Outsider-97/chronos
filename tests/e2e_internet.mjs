/** Players from afar in real browsers. The tunnel program is a stand-in; this file plays Cloudflare: an https server for the public name that hands every request to the relay
 *  listener with the visitor's address. SLAI's real safety modules watch. Run from applications/chronos after npm run build (see e2e_multiplayer.mjs for the environment variables). */
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import http from 'node:http';
import https from 'node:https';
import { resolve } from 'node:path';
import { chromium, devices } from 'playwright';

const output = resolve(process.env.CHRONOS_E2E_OUTPUT ?? '.e2e-artifacts/internet');
const PORT = 18797, TABLE = 18798, EDGE = 18799, NAME = 'calm-river-chronos-test.trycloudflare.com';
await rm(resolve(output, 'data'), { recursive: true, force: true });
await mkdir(output, { recursive: true });
const portFile = resolve(output, 'port.txt'), cert = resolve(output, 'cert.pem'), key = resolve(output, 'key.pem');
const made = spawnSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=chronos-test', '-keyout', key, '-out', cert], { encoding: 'utf8', env: { ...process.env, MSYS_NO_PATHCONV: '1', MSYS2_ARG_CONV_EXCL: '*' } });
assert.equal(made.status, 0, made.stderr);

let address = '203.0.113.7', edgeOnline = true;                       // whom the edge reports as the visitor
const edge = https.createServer({ cert: await readFile(cert), key: await readFile(key) }, async (request, response) => {
  if (!edgeOnline) { request.socket.destroy(); return; }
  const port = Number(await readFile(portFile, 'utf8'));
  const on = http.request({ host: '127.0.0.1', port, method: request.method, path: request.url, headers: { ...request.headers, 'cf-connecting-ip': request.headers['x-test-address'] ?? address } }, (answer) => { response.writeHead(answer.statusCode, answer.headers); answer.pipe(response); });
  on.on('error', () => { if (response.headersSent) response.destroy(); else { response.writeHead(502); response.end(); } });
  request.on('error', () => on.destroy());
  request.pipe(on);
});
edge.on('clientError', (_e, socket) => socket.destroy());
await new Promise((done) => { edge.listen(EDGE, '127.0.0.1', done); });

let serverLog = '', server, browser;
const args = ['-u', '-m', 'applications.chronos.tests.serve_e2e', '--data-dir', resolve(output, 'data'), '--port', String(PORT), '--table-port', String(TABLE), '--fake-tunnel', '--guard'];
if (process.env.CHRONOS_E2E_CLIENT) args.push('--client-dir', process.env.CHRONOS_E2E_CLIENT);
const failures = [], steps = [];
const step = (name) => { steps.push(name); console.log(`  ${name}`); };
const watch = (page, name) => {
  page.on('pageerror', (e) => failures.push(`${name}: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource|Cross-Origin-Opener-Policy/.test(m.text())) failures.push(`${name}: ${m.text()}`); });
};
const shot = (page, name) => page.screenshot({ path: resolve(output, `${name}.png`) });
try {
  server = spawn('python', args, { cwd: resolve('../..'), env: { ...process.env, FAKE_TUNNEL: 'ok', FAKE_TUNNEL_PORT_FILE: portFile }, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  await new Promise((ready, reject) => {
    const timer = setTimeout(() => reject(new Error(`Server did not start: ${serverLog}`)), 60000);
    const read = (data) => { serverLog += data; if (String(data).includes('CHRONOS_E2E_READY')) { clearTimeout(timer); ready(); } };
    server.stdout.on('data', read); server.stderr.on('data', read);
  });
  browser = await chromium.launch({ headless: true, args: [`--host-resolver-rules=MAP ${NAME}:443 127.0.0.1:${EDGE}`], ...(process.env.CHRONOS_CHROMIUM ? { executablePath: process.env.CHRONOS_CHROMIUM } : {}) });
  const context = async (more) => { const c = await browser.newContext({ ignoreHTTPSErrors: true, ...more }); c.setDefaultTimeout(10000); return c; };
  const host = await (await context({ viewport: { width: 1440, height: 1000 } })).newPage();
  watch(host, 'host');
  await host.goto(`http://127.0.0.1:${PORT}/?token=chronos-browser-test-fixture-20261207`);
  await host.getByRole('dialog', { name: 'New game' }).getByRole('button', { name: 'Cancel' }).click();
  await host.getByRole('button', { name: 'Multiplayer', exact: true }).click();
  await host.getByRole('dialog', { name: 'Host a multiplayer match' }).getByRole('button', { name: 'Open the lobby' }).click();
  const lobby = host.getByRole('dialog', { name: 'Match lobby' });
  const pin = (await lobby.locator('.pin').innerText()).trim();
  const near = (await lobby.locator('.address').first().innerText()).trim();
  await lobby.getByText('Closed: only devices on this network can join.').waitFor();

  await lobby.getByRole('button', { name: 'Let players join from afar' }).click();
  const ask = host.getByRole('dialog', { name: 'Let players join from afar?' });
  await ask.getByText('could technically read it').waitFor();
  await shot(host, '01-ask');
  await ask.getByRole('button', { name: 'Open it' }).click();
  const link = lobby.locator('.far .address');
  await link.waitFor({ timeout: 20000 });
  const url = (await link.innerText()).trim();
  assert.match(url, new RegExp(`^https://${NAME.replaceAll('.', '\\.')}/#i=[\\w-]{22}$`));
  await lobby.locator('.sentinel', { hasText: 'SLAI is watching' }).waitFor({ timeout: 60000 });
  await shot(host, '02-lobby');
  await lobby.locator('.far .qr').screenshot({ path: resolve(output, 'qr.png') });
  const read = spawnSync('python', ['-c', 'import sys,cv2; print(cv2.QRCodeDetector().detectAndDecode(cv2.imread(sys.argv[1]))[0])', resolve(output, 'qr.png')], { encoding: 'utf8' });
  if (!/No module named/.test(read.stderr)) assert.equal(read.stdout.trim(), url);
  step('the host opened the way in from the lobby and got a link and its QR code; SLAI is watching');

  const stranger = await (await context()).newPage();
  await stranger.goto(url.split('#')[0]);
  await stranger.getByRole('heading', { name: "Open the host's link" }).waitFor();
  assert.equal(await stranger.getByLabel('Room PIN').count(), 0);
  step('the address without the key leads nowhere');

  const phone = await context({ ...devices['Pixel 7'] });
  const ada = await phone.newPage();
  watch(ada, 'Ada');
  await ada.goto(url);
  await ada.getByLabel('Room PIN').waitFor();
  assert.equal(ada.url(), url.split('#')[0], 'the key is taken out of the address bar');
  await ada.getByText('encrypted on the way to Cloudflare').waitFor();
  await shot(ada, '03-join-phone');
  await ada.getByLabel('Room PIN').fill(pin);
  await ada.getByLabel('Commander name').fill('Ada');
  await ada.getByRole('button', { name: 'Join Game' }).click();
  await ada.getByRole('heading', { name: 'Waiting for the host' }).waitFor();
  const cookie = (await phone.cookies()).find((c) => c.name === 'chronos_seat');
  assert.ok(cookie.secure && cookie.httpOnly && cookie.sameSite === 'Strict');
  await lobby.locator('li.asking', { hasText: 'Ada' }).getByText('from afar').waitFor();
  await lobby.locator('li.asking', { hasText: 'Ada' }).getByRole('button', { name: 'Seat as P1' }).click();
  const bo = await (await context({ viewport: { width: 1280, height: 860 } })).newPage();
  watch(bo, 'Bo');
  await bo.goto(near);
  await bo.getByLabel('Room PIN').fill(pin);
  await bo.getByLabel('Commander name').fill("' OR 1=1 --");
  await bo.getByRole('button', { name: 'Join Game' }).click();
  await lobby.getByText('SLAI finds this name strange').waitFor({ timeout: 20000 });
  await shot(host, '04-strange-name');
  await lobby.locator('li.asking').getByRole('button', { name: 'Seat as P2' }).click();
  step('a phone from afar and a computer on this network joined; SLAI marked an attack written as a name');

  for (const page of [ada, bo]) await page.getByRole('button', { name: 'I am ready' }).click();
  await lobby.getByRole('button', { name: 'Start the match' }).click();
  for (const page of [ada, bo]) {
    await page.getByRole('combobox', { name: 'Opening formation' }).waitFor();
    await page.getByRole('button', { name: 'Confirm deployment', exact: true }).click();
    await page.getByRole('dialog', { name: 'Confirm this deployment?' }).getByRole('button', { name: 'Confirm deployment' }).click();
  }
  const planning = (page, turn) => page.locator('.phase .turn', { hasText: `YOUR PLAN · TURN ${turn}` }).waitFor({ timeout: 20000 });
  const turn = async (n) => { for (const [page, side, to] of [[ada, 'p0', 9 * n + 4], [bo, 'p1', 9 * (8 - n) + 4]]) {
    await planning(page, n);
    await page.locator(`.piece.${side}.strategos:not(.gone)`).click({ force: true });
    await page.locator(`.board-wrap [data-tile="${to}"]`).click({ force: true });
    await page.getByRole('button', { name: 'Lock in plan', exact: true }).click();
  } };
  await turn(1);
  await planning(ada, 2);
  await shot(ada, '05-turn2-phone');
  step('a match between the internet and the local network plays its secret turns');

  // somebody at Ada's own internet connection attacks the server
  const probe = (path, headers = {}) => new Promise((done, fail) => { https.get({ host: '127.0.0.1', port: EDGE, path, rejectUnauthorized: false, agent: false, headers: { host: NAME, ...headers } }, (r) => { r.resume(); done(r.statusCode); }).on('error', fail); });
  for (const path of ['/../../etc/passwd', '/.env', '/../../windows/win.ini', '/../../../etc/shadow']) assert.equal(await probe(path), 404);
  await host.locator('.sentinel', { hasText: '1 device shut out' }).first().waitFor({ timeout: 30000 });
  assert.equal(await probe('/'), 401);
  assert.equal(await probe('/', { 'x-test-address': '198.51.100.3' }), 200);
  await ada.reload();
  await turn(2);
  await planning(ada, 3);
  step('SLAI shut out a device that attacked the server, and the player at the same internet connection played on');

  edgeOnline = false;
  await ada.getByText(/connection .*lost|Trying again|Reconnecting/i).first().waitFor({ timeout: 30000 });
  edgeOnline = true;
  await turn(3);
  await planning(ada, 4);
  step('the internet connection failed and came back; the match went on');

  await host.locator('.far').getByRole('button', { name: 'Close it' }).click();
  await host.locator('.far').getByText('Closed: only devices on this network can join.').waitFor();
  assert.notEqual(await probe('/', { 'x-test-address': '198.51.100.4' }), 200);
  assert.equal((await bo.request.get(near)).status(), 200);
  step('the host closed the way in; the local network still works');
  assert.deepEqual(failures, [], 'no errors in any browser');
  await writeFile(resolve(output, 'results.json'), JSON.stringify({ steps, browserErrors: failures }, null, 2));
  console.log(`Verified ${steps.length} internet steps in Chromium.`);
} catch (error) {
  await writeFile(resolve(output, 'failure.txt'), `${error.stack ?? error}\n${failures.join('\n')}\n${serverLog}`);
  if (browser) for (const [n, page] of browser.contexts().flatMap((c) => c.pages()).entries()) await page.screenshot({ path: resolve(output, `failure-${n}.png`) }).catch(() => undefined);
  console.error(failures.join('\n'), serverLog.slice(-1500));
  throw error;
} finally {
  if (browser) await browser.close();
  edge.closeAllConnections(); edge.close();
  if (server && server.exitCode === null) { const gone = new Promise((done) => { server.once('exit', done); }); server.kill(); await gone; }
}
