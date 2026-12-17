// Online mode: finding the right USB port and speed. Real server (online fixture), headless Chrome,
// simulated ports: a silent Bluetooth port and a CH340 board whose sketch runs at 9600 baud.
// Run: node tests/test_port_detection.cjs   (needs Python 3, Node.js and Google Chrome)
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const assert = require('node:assert/strict');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

const FAKE_PORTS = `(() => {
  const encoder = new TextEncoder();
  const AIR = 'Air  #1: 21.5 C 61 %   #2: 22.0 C 58 %   difference: -0.5 C 3 %\\n';
  const scenario = sessionStorage.getItem('scenario') || 'board-9600';
  // Each port: its USB ids and what it sends at a given speed (null = nothing at all).
  const behaviour = {
    bluetooth: {info: {}, send: () => null},
    board: {info: {usbVendorId: 0x1a86, usbProductId: 0x7523}, send: baud =>
      scenario === 'text-only' ? (baud === 115200 ? 'Hello from setup\\nWaiting for button\\n' : '\\xff\\xfe\\x80\\x81')
      : baud === 9600 ? AIR : '\\xf0\\x81\\xfe\\x92\\x83'},
  };
  window.__opens = [];
  function makePort(name) {
    const port = new EventTarget();
    let timer = null;
    port.readable = null;
    port.getInfo = () => behaviour[name].info;
    port.open = async ({baudRate}) => {
      if (port.readable) throw new DOMException('Already open', 'InvalidStateError');
      window.__opens.push(name + '@' + baudRate);
      port.readable = new ReadableStream({start(controller) {
        timer = setInterval(() => {
          const text = behaviour[name].send(baudRate);
          if (text === null) return;
          const bytes = text.startsWith('\\xf0') || text.startsWith('\\xff')
            ? Uint8Array.from(text, c => c.charCodeAt(0)) : encoder.encode(text);
          try { controller.enqueue(bytes); } catch {}
        }, 300);
      }, cancel() { clearInterval(timer); }});
    };
    port.close = async () => { clearInterval(timer); port.readable = null; };
    return port;
  }
  const ports = [makePort('bluetooth'), makePort('board')];
  const serial = new EventTarget();
  serial.getPorts = async () => ports;  // Both already allowed earlier, Bluetooth first.
  serial.requestPort = async () => ports[1];
  Object.defineProperty(navigator, 'serial', {value: serial, configurable: true});
})();`;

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
    const appPort = await freePort();
    python = spawn(process.env.PYTHON || 'python3', [path.join(__dirname, 'online_fixture_server.py'), String(appPort)],
      {env: {...process.env, SENSOR_VIEWER_PORT: String(appPort)}, stdio: ['ignore', 'pipe', 'inherit']});
    await new Promise((resolve, reject) => {
      python.stdout.once('data', resolve);
      python.once('exit', code => reject(new Error(`Fixture server exited (${code})`)));
    });
    const base = `http://127.0.0.1:${appPort}`;
    const executable = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
    profile = fs.mkdtempSync(path.join(os.tmpdir(), 'sensor-ports-qa-'));
    chrome = spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
      '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank'], {windowsHide: true, stdio: 'ignore'});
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
    async function until(expression, label = expression, seconds = 40) {
      for (let i = 0; i < seconds * 10; i++) { try { if (await evaluate(expression)) return; } catch {} await delay(100); }
      throw new Error(`Timed out: ${label}\nnotice: ${await evaluate("document.getElementById('notice').textContent")}\nopens: ${await evaluate('JSON.stringify(window.__opens)')}`);
    }
    const text = id => `document.getElementById('${id}')?.textContent`;

    await command('Runtime.enable');
    await command('Page.enable');
    await command('Page.addScriptToEvaluateOnNewDocument', {source: FAKE_PORTS});
    await command('Page.navigate', {url: `${base}/login.html`});
    await until("!document.getElementById('account-choice').hidden", 'account dropdown');
    await evaluate(`(() => { const f = document.getElementById('login-form'); const p = document.getElementById('login-account');
      p.value = 'plovdiv'; p.dispatchEvent(new Event('change')); f.elements.password.value = 'school-password-1'; f.requestSubmit(); })()`);
    await until(`location.pathname === '/' && ${text('signed-in-user')}`, 'signed in');

    // 1. Two allowed ports, none known yet: the page searches and finds the board at 9600 baud.
    assert.equal(await evaluate("document.getElementById('serial-baud').value"), 'auto');
    assert.equal(await evaluate("document.getElementById('detect-ports').hidden"), false);
    await until(`${text('live-label')} === 'Connected' && ${text('air1-temp')} === '21.5 °C'`, 'auto-detected board');
    assert.match(await evaluate(text('notice')), /Port 2 · USB serial \(CH340\), 9600 baud/);
    const opens = await evaluate('window.__opens');
    // USB boards are tried before ports without USB ids (Bluetooth), so the board is found first.
    assert.deepEqual(opens, ['board@115200', 'board@9600', 'board@9600']);

    // 2. After a reload the remembered port and speed are used directly: no searching.
    await command('Page.reload');
    await until(`${text('live-label')} === 'Connected' && ${text('air1-temp')} === '21.5 °C'`, 'remembered port');
    assert.deepEqual(await evaluate('window.__opens'), ['board@9600']);

    // 3. Choosing Port 1 by hand keeps that port; it stays quiet, so the page shows what it receives.
    await evaluate("(() => { const s = document.getElementById('port-select'); s.value = '0'; s.dispatchEvent(new Event('change')); })()");
    await until("!document.getElementById('raw-preview').hidden", 'raw preview for a quiet port', 20);
    assert.match(await evaluate(text('raw-lines')), /nothing received yet/);
    // ...and only that port is searched, never the other one. A silent port is given up after one try.
    await until(`/No sensor data found/.test(${text('notice')})`, 'search of the chosen port ends');
    assert.deepEqual((await evaluate('window.__opens')).slice(1), ['bluetooth@115200', 'bluetooth@115200']);

    // 4. "Auto-detect" searches every port again and returns to the board.
    await evaluate("document.getElementById('detect-ports').click()");
    await until(`${text('air1-temp')} === '21.5 °C' && /Port 2/.test(${text('notice')})`, 'auto-detect button');

    // 5. A chosen speed is used as is.
    await evaluate("(() => { const s = document.getElementById('serial-baud'); s.value = '115200'; s.dispatchEvent(new Event('change')); })()");
    await until("window.__opens.at(-1) === 'board@115200'", 'manual speed');
    await until("!document.getElementById('raw-preview').hidden", 'garbage at the wrong speed is shown', 20);

    // 6. A board that sends text but no sensor values: connect anyway and show the text.
    await evaluate("sessionStorage.setItem('scenario', 'text-only'); localStorage.removeItem('sensor-viewer-ports')");
    await command('Page.reload');
    await until(`/sends text, but no sensor values/.test(${text('notice')})`, 'text-only board');
    await until(`/Hello from setup/.test(${text('raw-lines')})`, 'text shown');
    assert.equal(await evaluate(text('live-label')), 'Connected');

    assert.deepEqual(errors, [], 'no uncaught page errors');
    console.log('Passed: the page finds the right port and speed, remembers them, and shows what a board sends.');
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
