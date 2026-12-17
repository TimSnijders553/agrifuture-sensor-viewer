// Online mode end to end: real server (online mode, test accounts), headless Chrome, simulated USB port.
// Run: node tests/test_online_browser.cjs   (needs Python 3, Node.js and Google Chrome)
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const assert = require('node:assert/strict');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

// Replaces navigator.serial before the page scripts run.
const FAKE_SERIAL = `(() => {
  const encoder = new TextEncoder();
  let controller = null;
  const port = new EventTarget();
  port.readable = null;
  port.getInfo = () => ({usbVendorId: 0x1a86, usbProductId: 0x7523});
  port.open = async options => {
    if (port.readable) throw new DOMException('Already open', 'InvalidStateError');
    window.__opens = (window.__opens || []).concat(options.baudRate);
    port.readable = new ReadableStream({start(c) { controller = c; }});
  };
  port.close = async () => { port.readable = null; };
  const serial = new EventTarget();
  let granted = JSON.parse(sessionStorage.getItem('fake-granted') || 'false') ? [port] : [];
  serial.getPorts = async () => granted;
  serial.requestPort = async () => {
    window.__requests = (window.__requests || 0) + 1;
    granted = [port];
    sessionStorage.setItem('fake-granted', 'true');
    return port;
  };
  Object.defineProperty(navigator, 'serial', {value: serial, configurable: true});
  window.__push = text => controller.enqueue(encoder.encode(text));
  window.__unplug = () => {
    const c = controller; port.readable = null; granted = [];
    c.error(new DOMException('The device has been lost.', 'NetworkError'));
  };
})();`;

const AIR = 'Air  #1: 24.5 C 50 %   #2: 23.8 C 55 %   difference: 0.7 C -5 %\n';
const WATER = 'Water #1: 20.1 C   #2: 19.8 C   difference: 0.30 C\n';

function freePort() {
  return new Promise(resolve => {
    const probe = net.createServer().listen(0, '127.0.0.1', () => {
      const {port} = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

(async () => {
  let python, chrome, ws, profile;
  try {
    // ONLINE_TEST_BASE tests an installed server instead (needs accounts admin/plovdiv with these passwords).
    let base = process.env.ONLINE_TEST_BASE;
    if (!base) {
      const appPort = await freePort();
      python = spawn(process.env.PYTHON || 'python3', [path.join(__dirname, 'online_fixture_server.py'), String(appPort)],
        {env: {...process.env, SENSOR_VIEWER_PORT: String(appPort)}, stdio: ['ignore', 'pipe', 'inherit']});
      await new Promise((resolve, reject) => {
        python.stdout.once('data', resolve);
        python.once('exit', code => reject(new Error(`Fixture server exited (${code})`)));
      });
      base = `http://127.0.0.1:${appPort}`;
    }

    const executable = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
    profile = fs.mkdtempSync(path.join(os.tmpdir(), 'sensor-online-qa-'));
    chrome = spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
      '--remote-debugging-port=0', `--user-data-dir=${profile}`,
      ...(process.env.CHROME_EXTRA_ARGS ? process.env.CHROME_EXTRA_ARGS.split('||') : []), 'about:blank'], {windowsHide: true, stdio: 'ignore'});
    const portFile = path.join(profile, 'DevToolsActivePort');
    for (let attempt = 0; attempt < 300 && !fs.existsSync(portFile); attempt++) await delay(100);
    const debugPort = fs.readFileSync(portFile, 'utf8').split('\n')[0];
    const target = await (await fetch(`http://127.0.0.1:${debugPort}/json/new?about:blank`, {method: 'PUT'})).json();
    ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
    let sequence = 0;
    const pending = new Map(), errors = [];
    ws.onmessage = event => {
      const result = JSON.parse(event.data);
      if (result.method === 'Runtime.exceptionThrown') errors.push(result.params.exceptionDetails.exception?.description);
      const waiter = pending.get(result.id);
      if (waiter) { pending.delete(result.id); result.error ? waiter.reject(result.error) : waiter.resolve(result.result); }
    };
    const command = (method, params = {}) => new Promise((resolve, reject) => {
      const id = ++sequence; pending.set(id, {resolve, reject}); ws.send(JSON.stringify({id, method, params}));
    });
    async function evaluate(expression) {
      const result = await command('Runtime.evaluate', {expression, returnByValue: true, awaitPromise: true});
      assert.ok(!result.exceptionDetails, JSON.stringify(result.exceptionDetails));
      return result.result.value;
    }
    async function until(expression, label = expression) {
      for (let i = 0; i < 100; i++) { try { if (await evaluate(expression)) return; } catch {} await delay(100); }
      throw new Error(`Timed out: ${label}`);
    }
    const text = id => `document.getElementById('${id}')?.textContent`;
    async function signIn(username, password) {
      await command('Page.navigate', {url: `${base}/login.html`});
      await until("document.getElementById('login-submit') && !document.getElementById('login-submit').disabled");
      // School accounts are picked from the dropdown; administrators use "Other account…".
      await until("!document.getElementById('account-choice').hidden", 'account dropdown');
      await evaluate(`(() => { const f = document.getElementById('login-form'); const picker = document.getElementById('login-account');
        const listed = [...picker.options].some(o => o.value === ${JSON.stringify(username)});
        picker.value = listed ? ${JSON.stringify(username)} : '__other__';
        picker.dispatchEvent(new Event('change'));
        if (!listed) f.elements.username.value = ${JSON.stringify(username)};
        f.elements.password.value = ${JSON.stringify(password)}; f.requestSubmit(); })()`);
      await until(`location.pathname === '/' && ${text('signed-in-user')}?.startsWith(${JSON.stringify(username)})`, 'signed in');
    }

    await command('Runtime.enable');
    await command('Page.enable');
    await command('Page.addScriptToEvaluateOnNewDocument', {source: FAKE_SERIAL});
    // School laptops often have a wrong clock: live readings must not depend on it.
    const skew = Number(process.env.CLOCK_SKEW_SECONDS ?? 75);
    await command('Page.addScriptToEvaluateOnNewDocument', {source:
      `(() => { const real = Date.now.bind(Date); Date.now = () => real() + ${skew * 1000}; })();`});

    // 0. The sign-in dropdown is a plain list of schools (one account each), then "Other user…".
    await command('Page.navigate', {url: `${base}/login.html`});
    await until("!document.getElementById('account-choice').hidden", 'account dropdown');
    const listed = await evaluate(`[...document.getElementById('login-account').options].map(o => [o.text, o.value])`);
    assert.equal(await evaluate("document.querySelectorAll('#login-account optgroup').length"), 0);
    assert.deepEqual(listed.slice(1, -1), [['Sadovo', 'plovdiv']], JSON.stringify(listed));
    assert.deepEqual(listed.at(-1), ['Other user…', '__other__']);
    assert.ok(!listed.some(([, value]) => value === 'admin'), 'admins are not listed');
    assert.equal(await evaluate("document.getElementById('username-field').hidden"), true);
    // An administrator signs in through "Other account…", then signs out again.
    await signIn('admin', 'admin-password-1');
    await evaluate("document.getElementById('sign-out').click()");
    await until("location.pathname.endsWith('login.html')", 'signed out');

    // 1. A school account: no port granted yet, so the page asks to find the Arduino.
    await signIn('plovdiv', 'school-password-1');
    assert.equal(await evaluate("document.body.dataset.serialMode"), 'browser');
    await until(`${text('notice')}.includes('Find Arduino')`, 'prompt to find the Arduino');

    // 2. Find Arduino opens the chooser and connects at 115200.
    await evaluate("document.getElementById('rescan-ports').click()");
    await until(`${text('live-label')} === 'Connected'`, 'connected after choosing');
    assert.deepEqual(await evaluate('window.__opens'), [115200]);
    assert.equal(await evaluate('window.__requests'), 1);

    // 3. Raw serial text in odd chunks reaches the server and comes back as readings.
    await evaluate(`window.__push(${JSON.stringify('ets Jun  8 2016 00:22:57\nrst:0x1 (POWERON_RESET)\n' + AIR.slice(0, 25))})`);
    await evaluate(`window.__push(${JSON.stringify(AIR.slice(25) + WATER)})`);
    await until(`${text('air1-temp')} === '24.5 °C'`, 'air reading shown');
    await until(`${text('water-diff')} === '0.30 °C'`, 'water difference shown');
    assert.equal(await evaluate(text('air2-humidity')), '55 %');

    // 4. Unplugging shows a clear message and frees the port.
    await evaluate('window.__unplug()');
    await until(`${text('live-label')} === 'Not connected'`, 'disconnected after unplug');
    assert.match(await evaluate(text('notice')), /Connection lost/);

    // 5. After a reload a remembered port reconnects automatically (no chooser).
    await evaluate('sessionStorage.setItem("fake-granted", "true")');
    await command('Page.reload');
    await until(`${text('live-label')} === 'Connected'`, 'auto-connect with remembered port');
    assert.equal(await evaluate('window.__requests || 0'), 0);
    await evaluate(`window.__push(${JSON.stringify(AIR)})`);
    await until(`${text('air1-temp')} === '24.5 °C'`, 'reading after reconnect');

    // 6. Disconnect button closes the port and turns auto-connect off.
    await evaluate("document.getElementById('connect-button').click()");
    await until(`${text('live-label')} === 'Not connected'`, 'manual disconnect');
    assert.equal(await evaluate("document.getElementById('auto-connect').checked"), false);
    await evaluate("document.getElementById('connect-button').click()");
    await until(`${text('live-label')} === 'Connected'`, 'manual reconnect');
    await evaluate(`window.__push(${JSON.stringify('hello from the board\n' + AIR)})`);
    await until(`${text('air1-temp')} === '24.5 °C'`, 'reading after manual reconnect');

    // 7. The same account on another computer (no Arduino there) sees the live readings too.
    const mainTarget = target.id;
    const viewer = await (await fetch(`http://127.0.0.1:${debugPort}/json/new?about:blank`, {method: 'PUT'})).json();
    const viewerWs = new WebSocket(viewer.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => { viewerWs.onopen = resolve; viewerWs.onerror = reject; });
    let viewerSeq = 0;
    const viewerPending = new Map();
    viewerWs.onmessage = event => {
      const result = JSON.parse(event.data);
      const waiter = viewerPending.get(result.id);
      if (waiter) { viewerPending.delete(result.id); waiter(result.result); }
    };
    const viewerCommand = (method, params = {}) => new Promise(resolve => {
      const id = ++viewerSeq; viewerPending.set(id, resolve); viewerWs.send(JSON.stringify({id, method, params}));
    });
    const viewerEval = async expression => (await viewerCommand('Runtime.evaluate',
      {expression, returnByValue: true, awaitPromise: true})).result.value;
    await viewerCommand('Page.enable');
    // This "computer" has Web Serial but no Arduino plugged in.
    await viewerCommand('Page.addScriptToEvaluateOnNewDocument', {source:
      `Object.defineProperty(navigator, 'serial', {value: Object.assign(new EventTarget(), {getPorts: async () => [], requestPort: async () => { throw new DOMException('none', 'NotFoundError'); }})});`});
    await viewerCommand('Page.navigate', {url: `${base}/`});
    await evaluate(`window.__push(${JSON.stringify(AIR + WATER)})`);
    let seen = false;
    for (let i = 0; i < 60 && !seen; i++) {
      await evaluate(`window.__push(${JSON.stringify(AIR)})`);
      seen = await viewerEval(`${text('air1-temp')} === '24.5 °C' && ${text('live-label')} === 'Connected'`);
      if (!seen) await delay(200);
    }
    assert.ok(seen, 'second computer shows the live readings of the same account');
    assert.equal(await viewerEval(`${text('connect-button')}`), 'Connect', 'only the computer with the board can disconnect it');
    viewerWs.close();
    await fetch(`http://127.0.0.1:${debugPort}/json/close/${viewer.id}`);
    void mainTarget;

    // 8. Admin in another browser profile sees the school's raw serial output.
    const adminCookie = await (async () => {
      const response = await fetch(`${base}/api/auth/login`, {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Requested-With': 'SensorViewer', Origin: base},
        body: JSON.stringify({username: 'admin', password: 'admin-password-1'})});
      assert.equal(response.status, 200);
      return response.headers.get('set-cookie').split(';')[0];
    })();
    const choices = await (await fetch(`${base}/api/serial`, {headers: {Cookie: adminCookie}})).json();
    const schoolId = choices.accounts.find(account => account.username === 'plovdiv').id;
    const monitor = await (await fetch(`${base}/api/serial?account_id=${schoolId}`, {headers: {Cookie: adminCookie}})).json();
    assert.ok(monitor.connected, 'admin sees the school board as connected');
    assert.match(monitor.output, /hello from the board/);
    assert.match(monitor.port, /CH340/);

    // 8. Other sensors ("Name: value unit" lines) get their own cards next to air and water.
    const customValue = name => `[...document.querySelectorAll('#custom-grid .custom-card')]
      .find(card => card.querySelector('.sensor-name').textContent === ${JSON.stringify(name)})?.querySelector('strong')?.textContent`;
    await evaluate(`window.__push(${JSON.stringify('TDS: 420 ppm\nFloat switch: 1\npH: 6.8; EC: 1.25 mS/cm\n' + AIR)})`);
    await until(`${customValue('TDS')} === '420 ppm'`, 'TDS card');
    // The page polls once a second and may catch the server between two lines: wait for each card.
    await until(`${customValue('Float switch')} === '1'`, 'float switch card');
    await until(`${customValue('EC')} === '1.25 mS/cm'`, 'EC card');
    assert.equal(await evaluate("document.getElementById('air-section').hidden"), false);

    // 9. A board that sends only other sensors hides the empty air/water cards.
    await evaluate("document.getElementById('connect-button').click()");
    await until(`${text('live-label')} === 'Not connected'`, 'disconnect before custom-only board');
    await until("document.getElementById('custom-section').hidden", 'custom cards cleared on disconnect');
    await evaluate("document.getElementById('connect-button').click()");
    await until(`${text('live-label')} === 'Connected'`, 'reconnect custom-only board');
    await evaluate(`window.__push(${JSON.stringify('Soil moisture = 35 %\n')})`);
    await until(`${customValue('Soil moisture')} === '35 %'`, 'soil moisture card');
    assert.equal(await evaluate("document.getElementById('air-section').hidden"), true);
    assert.equal(await evaluate("document.getElementById('water-section').hidden"), true);
    assert.doesNotMatch(await evaluate(text('notice')), /Sensors offline/);

    assert.deepEqual(errors, [], 'no uncaught page errors');
    console.log('Passed: online mode reads the Arduino in the browser, records it on the server, and recovers from unplugging.');
  } catch (error) {
    console.error(error);
    process.exitCode = 1;
  } finally {
    try { ws?.close(); } catch {}
    chrome?.kill();
    python?.kill();
    await delay(300);
    if (profile) { try { fs.rmSync(profile, {recursive: true, force: true}); } catch {} }
  }
})();
