/** Multiplayer in real browsers: a host, a player on a computer and a player on a phone (touch), each in its own browser context, joined over this computer's network address.
 *  Run from applications/chronos after npm run build. Playwright is a CI-only tool; it is not a Chronos runtime dependency.
 *  CHRONOS_E2E_CLIENT: another built client than dist/. CHRONOS_CHROMIUM: another browser executable. */
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { mkdir, rm, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium, devices } from 'playwright';

const output = resolve(process.env.CHRONOS_E2E_OUTPUT ?? '.e2e-artifacts/multiplayer');
const PORT = 18795, TABLE = 18796;
await rm(resolve(output, 'data'), { recursive: true, force: true });
await mkdir(output, { recursive: true });
const root = resolve('../..');
const args = ['-u', '-m', 'applications.chronos.tests.serve_e2e', '--data-dir', resolve(output, 'data'), '--port', String(PORT), '--table-port', String(TABLE)];
if (process.env.CHRONOS_E2E_CLIENT) args.push('--client-dir', process.env.CHRONOS_E2E_CLIENT);
let serverLog = '', server;
async function serve() {
  server = spawn('python', args, { cwd: root, env: process.env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  await new Promise((ready, reject) => {
    const timer = setTimeout(() => reject(new Error(`Server did not start: ${serverLog}`)), 60000);
    const read = (data) => { serverLog += data; if (String(data).includes('CHRONOS_E2E_READY')) { clearTimeout(timer); ready(); } };
    server.stdout.on('data', read);
    server.stderr.on('data', read);
  });
}
const stop = () => new Promise((done) => { server.once('exit', done); server.kill(); });

const failures = [], steps = [], sent = [];
const step = (name) => { steps.push(name); console.log(`  ${name}`); };
let browser;
const HOST = `http://127.0.0.1:${PORT}/?token=chronos-browser-test-fixture-20261207`;

/** Every JSON answer a page receives, so that what was sent (not only what is shown) can be checked for secrets. */
function record(page, name) {
  const seen = [];
  page.on('response', async (r) => { if (r.url().includes('/api/')) { try { const body = await r.json(); seen.push({ url: r.url(), body }); if (r.request().method() === 'POST') sent.push(`${name} ${new URL(r.url()).pathname} ${r.status()} ${JSON.stringify(body.error ?? '')}`); } catch { /* a page that closed */ } } });
  page.on('requestfailed', (r) => { if (r.method() === 'POST') sent.push(`${name} ${r.url()} failed: ${r.failure()?.errorText}`); });
  page.on('pageerror', (e) => failures.push(`${name}: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource|Cross-Origin-Opener-Policy header has been ignored/.test(m.text())) failures.push(`${name}: ${m.text()}`); });
  return seen;
}
const matches = (seen) => seen.map((s) => s.body?.data?.match).filter(Boolean);
const shot = (page, name) => page.screenshot({ path: resolve(output, `${name}.png`) });
const tile = (page, n) => page.locator(`.board-wrap [data-tile="${n}"]`);
const centre = async (locator) => { const b = await locator.boundingBox(); assert.ok(b, 'the element is on the page'); return { x: b.x + b.width / 2, y: b.y + b.height / 2 }; };

async function join(page, pin, name) {
  await page.getByLabel('Room PIN').fill(pin);
  await page.getByLabel('Commander name').fill(name);
  await page.getByRole('button', { name: 'Join Game' }).click();
}
async function openRoom(host, { size = 9, slots = 3, cavalry = false, delays = false, seats, ...more } = {}) {
  await host.getByRole('button', { name: 'Multiplayer', exact: true }).click();
  const d = host.getByRole('dialog', { name: 'Host a multiplayer match' });
  await d.getByLabel('Board size').selectOption(String(size));
  await d.getByLabel('Movement slots per turn').selectOption(String(slots));
  if (cavalry) await d.getByLabel('Cavalry').check(); else if (size < 13) assert.equal(await d.getByLabel('Cavalry').isDisabled(), true, 'small boards have no Cavalry');
  if (delays) await d.getByLabel('Tactical delays').check();
  if (seats) { await d.getByLabel('Player 1').selectOption(seats[0]); await d.getByLabel('Player 2').selectOption(seats[1]); }
  if (more.planning) await d.getByLabel('Planning a turn').selectOption(String(more.planning));
  if (more.shot) await shot(host, more.shot);
  await d.getByRole('button', { name: 'Open the lobby' }).click();
  const lobby = host.getByRole('dialog', { name: 'Match lobby' });
  await lobby.waitFor();
  return { lobby, pin: (await lobby.locator('.pin').innerText()).trim(), url: (await lobby.locator('.address').innerText()).trim() };
}
async function confirmDeployment(page) {
  await page.getByRole('button', { name: 'Confirm deployment', exact: true }).click();
  await page.getByRole('dialog', { name: 'Confirm this deployment?' }).getByRole('button', { name: 'Confirm deployment' }).click();
}
const lockIn = (page) => page.getByRole('button', { name: 'Lock in plan', exact: true }).click();
const planning = (page, turn) => page.locator('.phase .turn', { hasText: `YOUR PLAN · TURN ${turn}` }).waitFor({ timeout: 20000 });

try {
  await serve();
  browser = await chromium.launch({ headless: true, ...(process.env.CHRONOS_CHROMIUM ? { executablePath: process.env.CHRONOS_CHROMIUM } : {}) });
  const host = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
  host.context().setDefaultTimeout(8000);
  const hostSeen = record(host, 'host');
  await host.goto(HOST);
  await host.getByRole('dialog', { name: 'New game' }).getByRole('button', { name: 'Cancel' }).click();

  // ---------------------------------------------------------------------------------------------- hosting
  const { lobby, pin, url } = await openRoom(host, { slots: 3, delays: true, shot: '01-host-settings' });
  assert.match(pin, /^[A-HJKMNP-Z2-9]{4}$/);
  assert.match(url, /^http:\/\/\d+\.\d+\.\d+\.\d+:\d+\/$/);
  assert.ok(!url.includes('127.0.0.1') && !url.includes('localhost'), 'the address given to players is a network address');
  await lobby.getByText('The address answers on this computer.').waitFor();
  await shot(host, '02-lobby');
  await lobby.locator('.qr').screenshot({ path: resolve(output, 'qr.png') });
  const read = spawnSync('python', ['-c', 'import sys,cv2; print(cv2.QRCodeDetector().detectAndDecode(cv2.imread(sys.argv[1]))[0])', resolve(output, 'qr.png')], { encoding: 'utf8' });
  if (/No module named/.test(read.stderr)) step('QR code drawn (not read back: OpenCV is not installed here)');
  else { assert.equal(read.stdout.trim(), url); step('the QR code on the screen reads as the joining address'); }

  // ---------------------------------------------------------------------------------------------- joining
  const ada = await (await browser.newContext({ viewport: { width: 1280, height: 860 } })).newPage();
  const phone = await browser.newContext({ ...devices['Pixel 7'] });
  const bo = await phone.newPage();
  ada.context().setDefaultTimeout(8000); phone.setDefaultTimeout(8000);
  const adaSeen = record(ada, 'Ada'), boSeen = record(bo, 'Bo');
  await ada.goto(url);
  await bo.goto(url);
  await shot(bo, '03-join-phone');
  await join(ada, 'ZZZZ', 'Ada');
  await ada.getByText('No open room has that PIN.').waitFor();
  await ada.getByLabel('Room PIN').fill('a-1');
  await ada.getByRole('button', { name: 'Join Game' }).click();
  await ada.getByText('Enter the 4-character PIN').waitFor();
  await join(ada, pin.toLowerCase(), 'Ada');
  await ada.getByRole('heading', { name: 'Waiting for the host' }).waitFor();
  assert.deepEqual(matches(adaSeen), [], 'somebody who waits gets nothing about the match');
  await join(bo, pin, '<b>Bo</b>');
  await bo.getByRole('heading', { name: 'Waiting for the host' }).waitFor();
  await lobby.locator('li.asking', { hasText: 'Ada' }).getByRole('button', { name: 'Seat as P1' }).click();
  await lobby.locator('li.asking', { hasText: '<b>Bo</b>' }).getByRole('button', { name: 'Seat as P2' }).click();
  step('two devices joined by network address with the PIN in any case; the host seated them; a name with markup is shown as text');
  assert.equal(await lobby.getByRole('button', { name: 'Start the match' }).isDisabled(), true);
  await shot(host, '04-lobby-seated');
  await ada.getByRole('button', { name: 'I am ready' }).click();
  await shot(bo, '05-seat-phone');
  await bo.getByRole('button', { name: 'I am ready' }).tap();
  await lobby.getByRole('button', { name: 'Start the match' }).click();
  await lobby.waitFor({ state: 'detached' });

  // ---------------------------------------------------------------------------------------------- deployment
  await ada.getByRole('combobox', { name: 'Opening formation' }).waitFor();
  await bo.getByRole('combobox', { name: 'Opening formation' }).waitFor();
  for (const [page, mine, other] of [[ada, 'p0', 'p1'], [bo, 'p1', 'p0']]) {
    assert.equal(await page.locator(`.board-wrap .piece.${other}:not(.gone)`).count(), 0, 'the opposing army is not shown');
    const board = await page.locator('.board-wrap').boundingBox(), piece = await centre(page.locator(`.board-wrap .piece.${mine}:not(.gone)`).first());
    assert.ok(piece.y > board.y + board.height * 0.8, 'a player sees their own army at the bottom');
  }
  await ada.getByRole('combobox', { name: 'Opening formation' }).selectOption('flank_reinforcement');
  await ada.getByRole('combobox', { name: 'Starting army' }).selectOption({ index: 1 });
  await ada.waitForTimeout(600);                                                              // the pieces slide to their new tiles first
  const from = await centre(tile(ada, 0)), to = await centre(tile(ada, 8));                // drag with the mouse: swaps two pieces
  const before = await tile(ada, 8).getAttribute('aria-label');
  const moved = await tile(ada, 0).getAttribute('aria-label');
  await ada.mouse.move(from.x, from.y); await ada.mouse.down(); await ada.mouse.move(to.x - 5, to.y, { steps: 6 }); await ada.mouse.up();
  const now = await tile(ada, 8).getAttribute('aria-label');
  assert.notEqual(now, before); assert.equal(now.split('your')[1], moved.split('your')[1]);
  assert.equal(await ada.getByRole('combobox', { name: 'Opening formation' }).inputValue(), 'custom');
  await ada.getByLabel('Custom formation name').fill('My wall');
  await ada.getByRole('button', { name: 'Save / update' }).click();
  await ada.locator('option[value="saved:My wall"]').waitFor({ state: 'attached' });
  await ada.reload();                                                                        // a refresh keeps the seat, the unfinished arrangement and the saved formation
  await ada.getByRole('combobox', { name: 'Opening formation' }).waitFor();
  assert.equal(await tile(ada, 8).getAttribute('aria-label'), now);
  assert.equal(await ada.locator('option[value="saved:My wall"]').count(), 1);
  step('mouse drag, custom formation and refresh during deployment');
  await bo.getByRole('combobox', { name: 'Opening formation' }).selectOption('strategos_protection');
  await bo.waitForTimeout(600);
  await tile(bo, 72).tap({ force: true }); await tile(bo, 76).tap({ force: true });                                        // two taps swap two pieces
  assert.equal(await bo.getByRole('combobox', { name: 'Opening formation' }).inputValue(), 'custom');
  await shot(ada, '06-deployment-computer'); await shot(bo, '06-deployment-phone'); await shot(host, '06-deployment-host');
  await confirmDeployment(ada);
  await ada.getByText('Deployment confirmed').waitFor();
  await host.locator('.seat-row.p0', { hasText: 'locked in' }).first().waitFor();
  assert.ok(matches(hostSeen).filter((m) => m.phase === 'deployment').every((m) => m.board.pieces.every((p) => p.tile === -1)), 'the host is not sent a deployment');
  await confirmDeployment(bo);
  await planning(ada, 1); await planning(bo, 1);

  // ---------------------------------------------------------------------------------------------- the blind first turn
  for (const [page, seen, foe] of [[ada, adaSeen, 1], [bo, boSeen, 0]]) {
    assert.equal(await page.locator(`.board-wrap .piece.p${foe}:not(.gone)`).count(), 0);
    for (const m of matches(seen)) {
      assert.ok(m.board.pieces.filter((p) => p.side === foe).every((p) => p.tile === -1), 'hidden pieces are not in what the server sends');
      assert.ok(!m.deployment.formations && !m.deployment.armies && !m.initialPosition);
    }
  }
  assert.ok(matches(hostSeen).every((m) => m.board.pieces.every((p) => p.tile === -1)));
  await shot(host, '07-blind-host');
  // on a phone the button that sends the plan is always on the screen, wherever the page is scrolled to; a computer has it in the plan card only
  for (const at of ['0', 'document.body.scrollHeight']) {
    await bo.evaluate(`window.scrollTo(0, ${at})`);
    const button = await bo.getByRole('button', { name: 'Lock in plan', exact: true }).boundingBox();
    const height = await bo.evaluate(() => window.innerHeight);
    assert.ok(button.y >= height - 90 && button.y + button.height <= height, `Lock in plan is at the bottom of the screen (${JSON.stringify(button)} of ${height})`);
  }
  await bo.evaluate(() => window.scrollTo(0, 0));
  assert.equal(await ada.locator('.dock').isVisible(), false);
  await tile(ada, 4).click({ force: true });
  assert.ok(await ada.locator('.board-wrap .cell.reach').count() > 0);
  await ada.locator('.board-wrap .cell.reach').first().click();
  await ada.getByRole('button', { name: '⏳ Insert Delay' }).click();
  await ada.locator('.piece.p0:not(.gone):not(.planned)').first().click();
  await ada.locator('.board-wrap .cell.reach:not(.reach-friend)').first().click();
  const draft = await ada.locator('.timeline .slots').innerText();
  await ada.reload();
  await planning(ada, 1);
  assert.equal(await ada.locator('.timeline .slots').innerText(), draft, 'an unfinished plan is still there after a refresh, on this device only');
  await lockIn(ada);
  await ada.getByText('Plan locked in.').waitFor();
  assert.ok((await ada.locator('.timeline').innerText()).includes('Delay'), 'the player still sees their own locked plan');
  await bo.locator('.seat-row.p0', { hasText: 'locked in' }).waitFor();
  assert.ok(matches(boSeen).every((m) => !m.ownPlan && m.history.length === 0), 'the committed plan of the other side is not sent');
  assert.ok(matches(hostSeen).every((m) => !m.ownPlan && m.history.length === 0));
  // a finger drags a piece forward
  const piece = bo.locator('.piece.p1.scout:not(.gone)').first();
  await piece.scrollIntoViewIfNeeded();
  const start = await centre(piece), cell = (await tile(bo, 40).boundingBox()).height;
  const cdp = await phone.newCDPSession(bo);
  const touch = (type, y) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: type === 'touchEnd' ? [] : [{ x: start.x, y }] });
  await touch('touchStart', start.y);
  for (let k = 1; k <= 6; k++) await touch('touchMove', start.y - (cell * k) / 6);
  await touch('touchEnd');
  assert.equal(await bo.locator('.board-wrap .cell.dest').count(), 1, 'dragging with a finger plans the move');
  await shot(bo, '08-plan-phone');
  const scrolled = await bo.evaluate(() => window.scrollY);
  await bo.getByRole('button', { name: 'Lock in plan', exact: true }).tap();
  assert.equal(await bo.evaluate(() => window.scrollY), scrolled, 'no scrolling to lock in a plan');
  await planning(ada, 2); await planning(bo, 2);
  step('blind first turn: nothing hidden was sent, the turn resolved after both plans, and both devices moved on');
  assert.equal(await bo.locator('.board-wrap .piece.p0:not(.gone)').count(), 9);
  await shot(ada, '09-turn2-computer'); await shot(bo, '09-turn2-phone'); await shot(host, '09-turn2-host');

  // ---------------------------------------------------------------------------------------------- the host's shared board: a quarter turn, in 2D and 3D
  const board = await host.locator('.board-wrap').boundingBox();
  const p1 = await centre(host.locator('.piece.p0:not(.gone)').nth(4)), p2 = await centre(host.locator('.piece.p1:not(.gone)').nth(4));
  assert.ok(p1.x < board.x + board.width * 0.35 && p2.x > board.x + board.width * 0.65, 'Player 1 on the left, Player 2 on the right');
  assert.equal(await host.locator('.board-wrap .cell').first().getAttribute('data-tile'), '8', 'I1 is at the top left');
  assert.equal((await host.locator('.coords-top').innerText()).replace(/\s/g, ''), '123456789');
  assert.equal((await host.locator('.coords-left').innerText()).replace(/\s/g, ''), 'IHGFEDCBA');
  await host.locator('.viewbar-host').getByRole('button', { name: '3D' }).click();
  await host.waitForFunction(() => document.querySelector('.board3d')?.hidden === false && document.querySelector('.board3d-note')?.hidden === true, null, { timeout: 15000 });
  await host.waitForTimeout(600);
  await shot(host, '10-host-3d');
  await host.locator('.viewbar-host').getByRole('button', { name: '2D' }).click();
  step('the host board has Player 1 on the left and Player 2 on the right');

  // ---------------------------------------------------------------------------------------------- colours
  for (const page of [host, ada, bo]) {
    const colours = await page.evaluate(() => { const c = (q, p) => getComputedStyle(document.querySelector(q))[p]; const v = (n) => document.documentElement.style.getPropertyValue(n);
      return { p0: c('.pts .pl.p0', 'color'), p1: c('.pts .pl.p1', 'color'), line0: v('--p0-line'), line1: v('--p1-line'), arrow: document.querySelector('.arrow.p1') ? c('.arrow.p1', 'stroke') : null }; });
    assert.equal(colours.p0, 'rgb(108, 198, 238)'); assert.equal(colours.p1, 'rgb(246, 247, 251)');
    if (colours.arrow) assert.equal(colours.arrow, 'rgb(244, 245, 250)', 'Player 2 is drawn in white, not red');
  }
  await host.getByLabel('Theme').or(host.locator('.settings')).first().getByRole('button', { name: 'Light', exact: true }).click();
  await host.locator('.viewbar-host').getByRole('button', { name: 'Rulebook' }).click();
  await shot(host, '11-host-light-rulebook');
  await host.locator('.settings').getByRole('button', { name: 'Dark', exact: true }).first().click();

  // ---------------------------------------------------------------------------------------------- another person cannot take a seat
  const eve = await (await browser.newContext()).newPage();
  await eve.goto(url);
  const status = await eve.evaluate(async () => {
    const post = (path, body) => fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-SLAI-Chronos': '1' }, body: JSON.stringify(body) }).then((r) => r.status);
    return [await fetch('/api/table/sync').then((r) => r.status), await post('/api/table/plan', { command: 'c-12345678', seat: 0, plan: [] }), await fetch('/api/rooms').then((r) => r.status), await fetch('/api/bootstrap').then((r) => r.status)];
  });
  assert.deepEqual(status, [401, 401, 404, 404]);
  await join(eve, pin, 'ada');
  await eve.getByText('Somebody in the room already uses that name.').waitFor();
  await eve.close();
  step('without a session nothing can be read or sent, and the administration does not exist on the network');

  // ---------------------------------------------------------------------------------------------- losing and finding the connection; the interrupted server
  await bo.evaluate(() => 0);
  await phone.setOffline(true);
  await bo.getByText('CONNECTION LOST').waitFor({ timeout: 25000 });
  await shot(bo, '12-offline-phone');
  await phone.setOffline(false);
  await planning(bo, 2);
  step('a phone that loses the network says so and comes back to its seat');
  const plan2 = async (page) => { await page.locator('.piece.own:not(.gone)').nth(3).click(); await page.locator('.board-wrap .cell.reach:not(.reach-friend)').first().click(); };
  await plan2(ada); await lockIn(ada); await ada.getByText('Plan locked in.').waitFor();
  await stop();
  await serve();
  await host.goto(HOST);
  await host.getByText('A multiplayer match was interrupted.').waitFor();
  await host.getByRole('button', { name: 'Show', exact: true }).click();
  await host.getByRole('dialog', { name: 'Host a multiplayer match' }).getByRole('button', { name: 'Continue' }).click();
  for (const page of [ada, bo]) await page.locator('.newslist li', { hasText: 'The match continues.' }).first().waitFor({ timeout: 20000 });
  await planning(bo, 2);
  await ada.getByText('Plan locked in.').waitFor();
  assert.equal((await ada.locator('.you .pl').first().innerText()).trim(), 'Player 1 Ada');
  await plan2(bo); await lockIn(bo);
  await planning(ada, 3); await planning(bo, 3);
  step('after the server was killed in the middle of a turn the room continued: same seats, the committed plan still in place');

  // ---------------------------------------------------------------------------------------------- pausing, resigning, rematch
  await host.getByRole('button', { name: 'Pause', exact: true }).click();
  await bo.getByText('The host has paused the match.').first().waitFor();
  assert.equal(await bo.getByRole('button', { name: 'Lock in plan', exact: true }).isDisabled(), true);
  await host.getByRole('button', { name: 'Resume', exact: true }).click();
  await planning(bo, 3);
  await bo.getByRole('button', { name: 'Resign' }).click();
  await bo.getByRole('dialog', { name: 'Resign this game?' }).getByRole('button', { name: 'Resign' }).click();
  await bo.getByRole('dialog', { name: 'You lose' }).waitFor();
  await ada.getByRole('dialog', { name: 'You win' }).waitFor();
  const over = host.getByRole('dialog', { name: 'Player 1 (Ada) wins' });
  await over.waitFor();
  assert.equal(await over.locator('.winner.p0').count(), 1);
  await shot(host, '13-victory-host');
  await over.getByRole('button', { name: 'Rematch, swap sides' }).click();
  for (const page of [ada, bo]) await page.getByRole('dialog').getByRole('button', { name: 'Close', exact: true }).last().click();
  await ada.getByRole('button', { name: 'I am ready' }).waitFor();
  assert.ok((await ada.locator('.cover-card .big').first().innerText()).startsWith('Player 2'));
  step('pause, resignation, victory in the winner\'s colour, rematch with swapped sides');
  await host.getByRole('button', { name: 'Close the room' }).last().click();
  await host.getByRole('dialog', { name: 'Close this room?' }).getByRole('button', { name: 'Close room' }).click();
  await ada.getByText('The host has closed the room.').waitFor();
  await bo.getByText('The host has closed the room.').waitFor();
  await host.getByRole('button', { name: 'New game', exact: true }).first().waitFor();

  // ---------------------------------------------------------------------------------------------- Cavalry on the largest board against a computer seat, with a timer
  const second = await openRoom(host, { size: 15, slots: 6, cavalry: true, seats: ['player', 'npc:rookie'], planning: 30 });
  await bo.goto(second.url);
  await join(bo, second.pin, 'Bo');
  await second.lobby.locator('li.asking').getByRole('button', { name: 'Seat as P1' }).click();
  await ada.setViewportSize({ width: 820, height: 1180 });                                   // a tablet that only watches
  await ada.goto(second.url);
  await ada.getByLabel('Only watch').check();
  await join(ada, second.pin, 'Ada');
  await second.lobby.locator('li.asking').getByRole('button', { name: 'Let watch' }).click();
  await bo.getByRole('button', { name: 'I am ready' }).tap();
  const watched = adaSeen.length;
  await second.lobby.getByRole('button', { name: 'Start the match' }).click();
  await bo.getByRole('combobox', { name: 'Starting army' }).waitFor();
  const army = await bo.locator('select[aria-label="Starting army"] option', { hasText: '2 Cavalry' }).first().getAttribute('value');
  await bo.getByRole('combobox', { name: 'Starting army' }).selectOption(army);
  assert.equal(await bo.locator('.piece.p0.cavalry:not(.gone)').count(), 2);
  await shot(bo, '14-cavalry-phone');
  await confirmDeployment(bo);
  await planning(bo, 1);
  await ada.getByRole('heading', { name: 'Blind first turn' }).waitFor();
  assert.ok(matches(adaSeen.slice(watched)).every((m) => m.board.pieces.every((p) => p.tile === -1)), 'a spectator is not sent the armies');
  assert.equal(await ada.getByRole('button', { name: 'Lock in plan' }).count(), 0);
  assert.match(await bo.locator('.countdown').first().innerText(), /^0:(30|2\d)$/);
  for (let k = 0; k < 30 && await bo.locator('.piece.planned:not(.gone)').count() < 6; k++) {
    await bo.locator('.piece.p0:not(.gone)').nth(29 - k).click({ force: true });
    const free = bo.locator('.board-wrap .cell.reach:not(.reach-friend):not(.dest)');
    if (await free.count()) await free.first().click(); else await bo.keyboard.press('Escape');
  }
  assert.equal(await bo.locator('.piece.planned:not(.gone)').count(), 6);
  await lockIn(bo);
  await planning(bo, 2);
  await shot(host, '15-host-15x15'); await shot(ada, '16-spectator-tablet');
  assert.ok(await ada.locator('.board-wrap .piece:not(.gone)').count() > 50);
  assert.equal(await host.locator('.board-wrap .piece:not(.gone)').count() > 50, true);
  step('15 × 15 with Cavalry, six slots, a planning timer, a computer seat and a spectator on a tablet');
  await host.getByRole('button', { name: 'End the match' }).first().click();
  await host.getByRole('dialog', { name: 'End this match?' }).getByRole('button', { name: 'End match' }).click();
  await ada.getByText('The host has closed the room.').waitFor();

  // ---------------------------------------------------------------------------------------------- both Strategoi fall in one slot: the secret choice
  const third = await openRoom(host, { size: 9, slots: 3 });
  for (const [page, name, seat] of [[ada, 'Ada', 'Seat as P1'], [bo, 'Bo', 'Seat as P2']]) {
    await page.goto(third.url);
    await join(page, third.pin, name);
    await third.lobby.locator('li.asking', { hasText: name }).getByRole('button', { name: seat }).click();
    await page.getByRole('button', { name: 'I am ready' }).click();
  }
  await third.lobby.getByRole('button', { name: 'Start the match' }).click();
  for (const page of [ada, bo]) { await page.getByRole('combobox', { name: 'Opening formation' }).waitFor(); await confirmDeployment(page); }
  for (let turn = 1; turn <= 4; turn++) for (const [page, side, to] of [[ada, 'p0', 9 * turn + 4], [bo, 'p1', 9 * (8 - turn) + 4]]) {
    await planning(page, turn);
    await page.locator(`.piece.${side}.strategos:not(.gone)`).click({ force: true });
    await tile(page, to).click({ force: true });
    await lockIn(page);
  }
  const choice = (page) => page.getByRole('dialog').filter({ hasText: /continue/i });
  await choice(ada).waitFor({ timeout: 20000 }); await choice(bo).waitFor({ timeout: 20000 });
  await shot(bo, '17-secret-choice-phone');
  const asked = boSeen.length;
  await choice(ada).getByRole('button', { name: /^Continue/ }).first().click();
  await host.locator('.seat-row.p0', { hasText: 'locked in' }).first().waitFor();
  assert.ok(!JSON.stringify(boSeen.slice(asked)).includes('"choices":['), 'the first choice is not sent to the other player');
  await choice(bo).getByRole('button', { name: /^Continue/ }).first().click();
  await planning(ada, 5); await planning(bo, 5);
  step('both Strategoi fell in one slot: each player chose in secret and the match went on');
  assert.deepEqual(failures, [], 'no errors in any browser');
  await writeFile(resolve(output, 'results.json'), JSON.stringify({ steps, browserErrors: failures }, null, 2));
  console.log(`Verified ${steps.length} multiplayer steps in Chromium.`);
} catch (error) {
  await writeFile(resolve(output, 'failure.txt'), `${error.stack ?? error}\n${failures.join('\n')}\n${sent.slice(-12).join('\n')}\n${serverLog}`);
  if (browser) for (const [n, page] of browser.contexts().flatMap((c) => c.pages()).entries()) await page.screenshot({ path: resolve(output, `failure-${n}.png`) }).catch(() => undefined);
  console.error(failures.join('\n'), serverLog.slice(-1500));
  throw error;
} finally {
  if (browser) await browser.close();
  if (server.exitCode === null) await stop();
}
