const byId = (id) => document.getElementById(id);
const portSelect = byId('port-select');
const connectButton = byId('connect-button');
const notice = byId('notice');
let connected = false;
let lastState = null;
let lastNotice = {message: "", isError: false, source: ''};
let devMode = false;
let serialBusy = false;
let connectionBusy = false;
let nextAutoAttempt = 0;
const autoConnectToggle = byId('auto-connect');
try { autoConnectToggle.checked = sessionStorage.getItem('sensor-auto-connect') !== 'off'; } catch {}
function setAutoConnect(enabled) {
  autoConnectToggle.checked = enabled;
  try { sessionStorage.setItem('sensor-auto-connect', enabled ? 'on' : 'off'); } catch {}
}
autoConnectToggle.addEventListener('change', () => {
  setAutoConnect(autoConnectToggle.checked);
  nextAutoAttempt = 0;
  if (autoConnectToggle.checked) tryAutoConnect();
});

// Online mode: the browser reads the USB port (Web Serial) and sends the raw text to the server.
const browserSerial = document.body.dataset.serialMode === 'browser';
const serverUnreachable = browserSerial
  ? 'Cannot reach the server. Check your internet connection.'
  : 'The local reader is not running. Close and reopen the Start file.';
const web = {port: null, reader: null, loop: null, keepReading: false, baudRate: 115200,
  label: '', outbox: '', lastSent: 0, sending: false, ports: [],
  // What the board sends, tracked here so the page can tell "no data" from "data we don't understand".
  lineBuffer: '', recentLines: [], openedAt: 0, recognisedAt: 0, detectTried: false, detecting: false, detectScope: 'all', noticeUntil: 0};
const WEB_OUTBOX_LIMIT = 200000;
const WEB_BATCH_LIMIT = 60000;
const usbNames = {0x2341: 'Arduino', 0x2a03: 'Arduino', 0x303a: 'ESP32', 0x10c4: 'USB serial (CP210x)',
  0x1a86: 'USB serial (CH340)', 0x0403: 'USB serial (FTDI)', 0x239a: 'Adafruit'};

function webSupported() {
  return 'serial' in navigator && window.isSecureContext;
}

function webPortLabel(port) {
  const info = port.getInfo ? port.getInfo() : {};
  if (!info.usbVendorId) return 'Serial port';
  const hex = value => value.toString(16).padStart(4, '0').toUpperCase();
  // Known chips get a short name that fits the port list; others show their USB ids.
  return usbNames[info.usbVendorId] || `USB device (${hex(info.usbVendorId)}:${hex(info.usbProductId || 0)})`;
}

async function webPost(payload, keepalive = false) {
  const response = await fetch('/api/browser-serial', {method: 'POST', keepalive,
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
  if (!response.ok) {
    let message = 'Could not send readings to the server.';
    try { message = (await response.json()).error || message; } catch {}
    throw new Error(message);
  }
}

async function webFlush(force = false) {
  if (!web.port || web.sending) return;
  if (!force && !web.outbox && Date.now() - web.lastSent < 5000) return;
  const text = web.outbox.slice(0, WEB_BATCH_LIMIT);
  web.outbox = web.outbox.slice(text.length);
  web.sending = true;
  try {
    await webPost({connected: true, port: web.label, baudRate: web.baudRate, text});
    web.lastSent = Date.now();
  } catch {
    // Keep unsent text for the next attempt; the bounded outbox keeps memory small.
    web.outbox = (text + web.outbox).slice(-WEB_OUTBOX_LIMIT);
  } finally {
    web.sending = false;
  }
  if (web.outbox.length >= WEB_BATCH_LIMIT) webFlush(true);
}

async function webReadLoop(port) {
  const decoder = new TextDecoder();
  while (web.keepReading && web.port === port && port.readable) {
    const reader = port.readable.getReader();
    web.reader = reader;
    try {
      while (true) {
        const {value, done} = await reader.read();
        if (done) break;
        if (value && value.length) {
          const text = decoder.decode(value, {stream: true});
          webTrackLines(text);
          web.outbox = (web.outbox + text).slice(-WEB_OUTBOX_LIMIT);
          // Driven by incoming data, so it keeps working in a background tab.
          if (Date.now() - web.lastSent > 400) webFlush(true);
        }
      }
    } catch {
      // Framing/parity errors keep the port readable; an unplugged board does not.
    } finally {
      try { reader.releaseLock(); } catch {}
      if (web.reader === reader) web.reader = null;
    }
  }
  if (web.keepReading && web.port === port) await webLost(port);
}

async function webLost(port) {
  if (web.port !== port) return;
  web.keepReading = false;
  web.port = null;
  web.outbox = '';
  try { await port.close(); } catch {}
  nextAutoAttempt = Date.now() + 3000;
  try { await webPost({connected: false, lost: true}); } catch {}
  await refreshState();
  setNotice('Connection lost. Check the USB cable and reconnect.', true);
}

async function webClose(notify = true) {
  const port = web.port;
  if (!port) return;
  web.keepReading = false;
  web.port = null;
  try { if (web.reader) await web.reader.cancel(); } catch {}
  try { await web.loop; } catch {}
  try { await port.close(); } catch {}
  web.outbox = '';
  if (notify) {
    try { await webPost({connected: false}); } catch {}
  }
}

function webOpenError(error) {
  if (error && error.name === 'InvalidStateError') return 'This Arduino is already open in another tab or program. Close it there and try again.';
  return 'Could not open the Arduino. Close the Arduino IDE Serial Monitor and other tabs using it, then try again.';
}

async function webOpen(port, baudRate) {
  await webClose(false);
  try {
    await port.open({baudRate, bufferSize: 65536});
  } catch (error) {
    throw new Error(webOpenError(error));
  }
  web.port = port;
  web.baudRate = baudRate;
  web.label = webPortLabel(port);
  web.outbox = '';
  web.keepReading = true;
  web.lineBuffer = '';
  web.recentLines = [];
  web.openedAt = Date.now();
  web.recognisedAt = 0;
  try {
    await webPost({reset: true, connected: true, port: web.label, baudRate});
    web.lastSent = Date.now();
  } catch (error) {
    await webClose(false);
    throw error;
  }
  web.loop = webReadLoop(port);
  setNotice('Arduino connected. Sensors offline: no sensor readings yet.');
  await refreshState();
  await refreshPorts();
}

async function webChoosePort() {
  try {
    return await navigator.serial.requestPort();
  } catch (error) {
    if (error && error.name === 'NotFoundError') return null; // The chooser was closed.
    throw error;
  }
}

async function webConnectChosen(port, scope = 'all') {
  web.detectScope = scope;
  if (!port) {
    setNotice('No Arduino chosen. Click Find Arduino and choose your board.');
    return;
  }
  web.detectTried = false;
  await webOpen(port, webStartBaud(port));
}

async function webAutoConnect() {
  if (!webSupported() || !autoConnectToggle.checked || web.port || connectionBusy || devMode || Date.now() < nextAutoAttempt) return;
  const ports = await navigator.serial.getPorts();
  if (!ports.length) return;
  // Several ports (for example a Bluetooth port and the board): use the one that worked before,
  // otherwise search all of them for sensor data.
  const known = ports.filter(port => webRemembered(port));
  connectionBusy = true;
  connectButton.disabled = true;
  nextAutoAttempt = Date.now() + 3000;
  try {
    if (ports.length === 1 || known.length === 1) {
      web.detectTried = false;
      web.detectScope = 'all';
      await webOpen(known[0] || ports[0], webStartBaud(known[0] || ports[0]));
    } else {
      connectionBusy = false;
      await webDetect(ports);
    }
  } catch (error) {
    nextAutoAttempt = Date.now() + 30000;
    setNotice(error.message, true);
  } finally {
    connectionBusy = false;
    connectButton.disabled = false;
  }
}

if (browserSerial && 'serial' in navigator) {
  navigator.serial.addEventListener('connect', () => {
    nextAutoAttempt = 0;
    refreshPorts().then(tryAutoConnect);
  });
  navigator.serial.addEventListener('disconnect', event => {
    if (event.target === web.port) webLost(web.port);
    else refreshPorts();
  });
  window.addEventListener('pagehide', () => {
    if (!web.port) return;
    // keepalive lets this last message reach the server while the page closes.
    webPost({connected: false}, true).catch(() => {});
  });
  setInterval(() => webFlush(false), 500);
  setInterval(webWatchData, 1000);
}

// ---- Finding the right port and speed --------------------------------------------------
// The browser never shows COM numbers to a web page, so ports are numbered in the order they were
// allowed. A port "works" when it sends lines the server understands (same rules as server.py).
const DETECT_BAUDS = [115200, 9600, 57600, 74880, 38400, 19200, 230400];
const BOOT_RE = /^(ets\s+|rst:|boot:|configsip:|clk_drv:|mode:|load:|entry\s+)/i;
const LEGACY_RE = /(Air|Water)\s+#1:\s*\S+\s+C/i;
const PAIR_RE = /^[\p{L}][\p{L}\p{N}_ .#()\/-]{0,29}?\s*[:=]\s*([-+]?\d+(?:[.,]\d+)?|nan|on|off|high|low|true|false)(?:\s*[^\d\s,;|.:+-][^,;|]{0,9}?)?\s*$/iu;
const NO_DATA_SECONDS = 8;

function lineRecognised(line) {
  line = line.trim();
  if (!line || BOOT_RE.test(line)) return false;
  return LEGACY_RE.test(line) || line.split(/\s*(?:;|\||\t|,\s)\s*/).some(part => PAIR_RE.test(part));
}

function readableShare(text) {
  if (!text) return 0;
  const readable = text.match(/[\x20-\x7e\r\n\t\u00a0-\u024f\u0400-\u04ff°µ]/g) || [];
  return readable.length / text.length;
}

function webTrackLines(text) {
  web.lineBuffer = (web.lineBuffer + text).slice(-4000);
  const parts = web.lineBuffer.split('\n');
  web.lineBuffer = parts.pop();
  for (const line of parts) {
    const clean = line.replace(/\r/g, '');
    if (!clean.trim()) continue;
    web.recentLines = [...web.recentLines, clean].slice(-6);
    if (lineRecognised(clean)) {
      if (!web.recognisedAt && web.port) webRemember(web.port, web.baudRate);
      web.recognisedAt = Date.now();
    }
  }
}

function webPortKey(port) {
  const info = port.getInfo ? port.getInfo() : {};
  return `${info.usbVendorId || 0}:${info.usbProductId || 0}`;
}

function webRemembered(port) {
  try { return JSON.parse(localStorage.getItem('sensor-viewer-ports') || '{}')[webPortKey(port)] || null; } catch { return null; }
}

function webRemember(port, baudRate) {
  try {
    const saved = JSON.parse(localStorage.getItem('sensor-viewer-ports') || '{}');
    saved[webPortKey(port)] = baudRate;
    localStorage.setItem('sensor-viewer-ports', JSON.stringify(saved));
  } catch {}
}

function chosenBaud() {
  const value = byId('serial-baud').value;
  return value === 'auto' ? null : Number(value);
}

function webStartBaud(port) {
  return chosenBaud() || webRemembered(port) || 115200;
}

function webPortName(port) {
  const index = web.ports.indexOf(port);
  return index >= 0 ? `${t('Port')} ${index + 1} · ${webPortLabel(port)}` : webPortLabel(port);
}

// Open a port at one speed for a few seconds and report what came in. Never sends anything.
async function webProbe(port, baudRate, waitMs = 4000) {
  try {
    await port.open({baudRate, bufferSize: 65536});
  } catch (error) {
    return {error: webOpenError(error)};
  }
  const decoder = new TextDecoder();
  let text = '', recognised = false;
  const reader = port.readable.getReader();
  const deadline = Date.now() + waitMs;
  try {
    while (!recognised && Date.now() < deadline) {
      let timer;
      const timeout = new Promise(resolve => { timer = setTimeout(() => resolve({timeout: true}), deadline - Date.now()); });
      const result = await Promise.race([reader.read(), timeout]);
      clearTimeout(timer);
      if (result.timeout || result.done) break;
      if (result.value) text += decoder.decode(result.value, {stream: true});
      recognised = text.split('\n').slice(0, -1).some(lineRecognised);
    }
  } catch {
    // A wrong speed can raise framing errors; that only means "not this speed".
  } finally {
    try { await reader.cancel(); } catch {}
    try { reader.releaseLock(); } catch {}
    try { await port.close(); } catch {}
  }
  const lines = text.split('\n').map(line => line.replace(/\r/g, '')).filter(line => line.trim());
  return {recognised, readable: readableShare(text), lines, bytes: text.length};
}

// Try every allowed port (and every common speed when the speed is "Auto") until sensor data appears.
async function webDetect(ports, {baudRates} = {}) {
  if (web.detecting || !ports.length) return false;
  web.detecting = true;
  connectionBusy = true;
  connectButton.disabled = true;
  byId('detect-ports').disabled = true;
  const speeds = baudRates || (chosenBaud() ? [chosenBaud()] : DETECT_BAUDS);
  let best = null, busy = 0;
  try {
    await webClose(true);
    // Ports that worked before go first, then USB boards, then the rest (such as Bluetooth ports).
    const rank = port => (webRemembered(port) ? 2 : 0) + (port.getInfo && port.getInfo().usbVendorId ? 1 : 0);
    const ordered = [...ports].sort((a, b) => rank(b) - rank(a));
    for (const port of ordered) {
      const first = webRemembered(port);
      const order = first && speeds.includes(first) ? [first, ...speeds.filter(speed => speed !== first)] : speeds;
      for (const baudRate of order) {
        setNotice(`${t('Searching for sensor data:')} ${webPortName(port)}, ${baudRate} baud…`);
        const result = await webProbe(port, baudRate, baudRate === order[0] ? 5000 : 4000);
        if (result.error) { busy += 1; break; }
        // Nothing at all (not even garbage) means the port is silent at every speed: skip it.
        if (!result.bytes) break;
        if (result.recognised) {
          webRemember(port, baudRate);
          web.detectTried = true;
          await webOpen(port, baudRate);
          setNotice(`${t('Sensor data found on')} ${webPortName(port)}, ${baudRate} baud.`);
          web.noticeUntil = Date.now() + 15000;
          return true;
        }
        if (result.lines.length && result.readable > .9) {
          if (!best || result.lines.length > best.lines.length) best = {port, baudRate, lines: result.lines};
          // Clean text means this is the right speed for this port, only without sensor values.
          if (result.lines.length >= 2) break;
        }
      }
    }
    web.detectTried = true;
    if (best) {
      // Readable text but no sensor values: connect anyway so the text is visible below.
      await webOpen(best.port, best.baudRate);
      web.recentLines = best.lines.slice(-6);
      setNotice(`${t('The board on')} ${webPortName(best.port)} ${t('sends text, but no sensor values. See below what it sends.')}`, true);
    } else {
      setNotice(busy
        ? 'No sensor data found. A port is in use by another program: close the Arduino IDE Serial Monitor and try again.'
        : 'No sensor data found on any port. Click Add port and choose another port, or check that the board runs the sensor program.', true);
    }
    return false;
  } finally {
    web.detecting = false;
    connectionBusy = false;
    connectButton.disabled = false;
    byId('detect-ports').disabled = false;
    await refreshState();
    await refreshPorts();
  }
}

// After connecting, give the board a few seconds; with no sensor lines, search automatically once.
function webWatchData() {
  const box = byId('raw-preview');
  const quiet = web.port && !web.detecting && !web.recognisedAt && Date.now() - web.openedAt > NO_DATA_SECONDS * 1000;
  box.hidden = !quiet;
  if (!quiet) return;
  byId('raw-lines').textContent = web.recentLines.length ? web.recentLines.join('\n') : t('(nothing received yet)');
  if (!web.detectTried && !devMode && chosenBaud() === null) {
    web.detectTried = true;
    // A port picked from the list keeps that port and only tries other speeds; otherwise search all ports.
    if (web.detectScope === 'port') webDetect([web.port]);
    else navigator.serial.getPorts().then(ports => webDetect(ports));
  }
}

async function tryAutoConnect() {
  if (browserSerial) return webAutoConnect();
  if (!autoConnectToggle.checked || connected || connectionBusy || devMode || Date.now() < nextAutoAttempt) return;
  connectionBusy = true;
  connectButton.disabled = true;
  nextAutoAttempt = Date.now() + 3000;
  try {
    const response = await fetch('/api/auto-connect', {method:'POST'});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || result.message || 'Could not connect.');
    if (result.connected) {
      setNotice('');
      await refreshState();
      await refreshPorts();
    } else if (result.choosePort) {
      await refreshPorts();
      setNotice('Multiple boards found. Choose one and click Connect.');
    }
  } catch (error) {
    nextAutoAttempt = Date.now() + 30000;
    setNotice(error.message, true);
  } finally {
    connectionBusy = false;
    connectButton.disabled = false;
  }
}

function setDashboardView(view, focus = false) {
  document.body.dataset.dashboardView = view;
  for (const name of ['live', 'history']) {
    const selected = name === view;
    const tab = byId(`${name}-tab`);
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
    byId(`${name}-panel`).hidden = !selected;
    if (focus && selected) tab.focus();
  }
  document.dispatchEvent(new CustomEvent('dashboard-view-change', {detail: view}));
}
const viewTabs = [...document.querySelectorAll('[data-view]')];
viewTabs.forEach((tab, index) => {
  tab.addEventListener('click', () => setDashboardView(tab.dataset.view));
  tab.addEventListener('keydown', event => {
    let next;
    if (event.key === 'ArrowRight') next = (index + 1) % viewTabs.length;
    if (event.key === 'ArrowLeft') next = (index + viewTabs.length - 1) % viewTabs.length;
    if (event.key === 'Home') next = 0;
    if (event.key === 'End') next = viewTabs.length - 1;
    if (next !== undefined) {
      event.preventDefault();
      setDashboardView(viewTabs[next].dataset.view, true);
    }
  });
});
byId('open-history').addEventListener('click', () => setDashboardView('history', true));
if (browserSerial) {
  // Online extras: speed "Auto" (the default), a search button and switching ports from the list.
  const baud = byId('serial-baud');
  const auto = new Option(t('Auto'), 'auto');
  auto.dataset.i18n = 'Auto';
  baud.prepend(auto);
  baud.value = 'auto';
  byId('baud-control').hidden = false;
  byId('detect-ports').hidden = false;
  byId('detect-ports').addEventListener('click', async () => {
    if (connectionBusy || web.detecting) return;
    setNotice('');
    const ports = await navigator.serial.getPorts();
    if (!ports.length) {
      setNotice('Plug in the Arduino, then click Find Arduino and choose your board.');
      return;
    }
    await webDetect(ports);
  });
  portSelect.addEventListener('change', async () => {
    if (connectionBusy || web.detecting) return;
    connectionBusy = true;
    connectButton.disabled = true;
    setNotice('');
    try {
      // "Add port…" opens the browser's port window; this change event counts as the needed click.
      const port = portSelect.value === 'add' ? await webChoosePort() : web.ports[Number(portSelect.value)];
      if (port && port !== web.port) {
        await webConnectChosen(port, portSelect.value === 'add' ? 'all' : 'port');
      } else if (!port && portSelect.value === 'add') {
        setNotice('No Arduino chosen. Click Find Arduino and choose your board.');
      }
    } catch (error) {
      setNotice(error.message, true);
    } finally {
      connectionBusy = false;
      connectButton.disabled = false;
      await refreshPorts();
    }
  });
}

byId('rescan-ports').addEventListener('click', async () => {
  if (!browserSerial) return refreshPorts();
  if (!webSupported()) return refreshPorts();
  if (connectionBusy) return;
  connectionBusy = true;
  connectButton.disabled = true;
  setNotice('');
  try {
    // Must run directly from the click: browsers only show the port chooser after a user action.
    await webConnectChosen(await webChoosePort());
  } catch (error) {
    setNotice(error.message, true);
  } finally {
    connectionBusy = false;
    connectButton.disabled = false;
  }
});

async function refreshSerial() {
  if (!devMode || serialBusy) return;
  serialBusy = true;
  const selectedUser = byId('serial-user').value;
  try {
    const response = await fetch('/api/serial' + (selectedUser ? `?account_id=${encodeURIComponent(selectedUser)}` : ''), {cache: 'no-store'});
    if (!response.ok) throw new Error('Serial monitor unavailable');
    const data = await response.json();
    if (selectedUser !== byId('serial-user').value) return;
    const selector = byId('serial-user');
    const choices = data.accounts || [];
    const signature = JSON.stringify(choices);
    if (selector.dataset.choices !== signature) {
      selector.replaceChildren(new Option(t('This computer'), ''), ...choices.map(account =>
        new Option(`${account.username} (${account.school})`, String(account.id))));
      selector.value = selectedUser;
      selector.dataset.choices = signature;
    }
    const output = byId('serial-output');
    if (output.textContent !== data.output) {
      output.textContent = data.output;
      if (byId('serial-autoscroll').checked) output.scrollTop = output.scrollHeight;
    }
    byId('serial-status').textContent = data.connected
      ? `${t('Connected')} · ${data.port} · ${data.baudRate} baud`
      : t(selectedUser ? (data.message || 'No Arduino connected for this user.') : 'Not connected');
    byId('serial-status').classList.toggle('error', !data.connected);
    byId('serial-clear').disabled = Boolean(selectedUser) && !data.connected;
  } catch {
    if (selectedUser !== byId('serial-user').value) return;
    byId('serial-output').textContent = '';
    byId('serial-status').textContent = t(serverUnreachable);
    byId('serial-status').classList.add('error');
  } finally {
    serialBusy = false;
  }
}

byId('serial-user').addEventListener('change', () => {
  byId('serial-output').textContent = '';
  byId('serial-status').textContent = t('Loading serial monitor…');
  byId('serial-clear').disabled = true;
  refreshSerial();
});

function setSerialMode(active) {
  devMode = active && document.body.dataset.userRole === 'admin';
  document.body.classList.toggle('dev-mode', devMode);
  byId('serial-panel').hidden = !devMode;
  byId('baud-control').hidden = !devMode && !browserSerial;
  if (devMode && connected && lastState && !browserSerial) byId('serial-baud').value = String(lastState.baudRate);
  byId('dev-mode-button').setAttribute('aria-expanded', String(devMode));
  byId('dev-mode-button').dataset.i18n = devMode ? 'Back to sensors' : 'Serial monitor';
  byId('dev-mode-button').textContent = t(devMode ? 'Back to sensors' : 'Serial monitor');
  refreshSerial();
}

byId('dev-mode-button').addEventListener('click', () => setSerialMode(!devMode));

byId('serial-clear').addEventListener('click', async () => {
  const button = byId('serial-clear');
  button.disabled = true;
  try {
    const selectedUser = byId('serial-user').value;
    const response = await fetch('/api/serial/clear', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(selectedUser ? {account_id: Number(selectedUser)} : {})});
    if (!response.ok) throw new Error('Could not clear output');
    byId('serial-output').textContent = '';
    await refreshSerial();
  } catch {
    byId('serial-status').textContent = t('Could not clear output. Try again.');
  } finally {
    button.disabled = false;
  }
});

byId('serial-autoscroll').addEventListener('change', () => {
  if (byId('serial-autoscroll').checked) {
    const output = byId('serial-output');
    output.scrollTop = output.scrollHeight;
  }
});

byId('serial-baud').addEventListener('change', async () => {
  if (!connected) return;
  const selector = byId('serial-baud');
  if (connectionBusy) return;
  connectionBusy = true;
  selector.disabled = true;
  connectButton.disabled = true;
  setNotice('');
  try {
    if (browserSerial) {
      if (!web.port) throw new Error('Choose an Arduino port first.');
      if (selector.value === 'auto') {
        connectionBusy = false;
        await webDetect([web.port], {baudRates: DETECT_BAUDS});
      } else {
        await webOpen(web.port, Number(selector.value));
      }
    } else {
      const response = await fetch('/api/connect', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({port: lastState.port, baudRate: Number(selector.value)})
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.message || 'Could not connect.');
      setNotice(result.message);
    }
  } catch (error) {
    setNotice(error.message, true);
  } finally {
    await refreshState();
    await refreshSerial();
    selector.disabled = false;
    connectButton.disabled = false;
    connectionBusy = false;
  }
});

function setNotice(message, isError = false, source = '') {
  lastNotice = {message, isError, source};
  notice.textContent = t(message) || '';
  notice.classList.toggle('error', isError);
}

function fmt(value, digits = 1, unit = '') {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return `${value.toFixed(digits)}${unit}`;
}

function status(id, kind, label) {
  const tag = byId(id);
  tag.className = `status-tag ${kind}`;
  tag.textContent = t(label);
}

function sensorStatus(kind) {
  return kind ? ['ok', 'OK'] : ['error', 'Sensor offline'];
}

// A sensor sent as "Name: value unit" counts as offline when it has been quiet this long.
const CUSTOM_SENSOR_TIMEOUT = 30;

function formatCustom(value, unit) {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  const shown = Math.abs(value) >= 100 ? value.toFixed(0) : String(Number(value.toFixed(2)));
  return unit ? `${shown} ${unit}` : shown;
}

function paintCustom(sensors, live, now) {
  const entries = Object.entries(sensors || {}).sort(([, a], [, b]) => a.name.localeCompare(b.name));
  const grid = byId('custom-grid');
  byId('custom-section').hidden = !entries.length;
  grid.replaceChildren(...entries.map(([key, sensor]) => {
    const fresh = live && Number.isFinite(sensor.updatedAt) && now - sensor.updatedAt <= CUSTOM_SENSOR_TIMEOUT;
    const ok = fresh && Number.isFinite(sensor.value);
    const card = document.createElement('article');
    card.className = 'sensor-card custom-card';
    card.dataset.sensor = key;
    const top = document.createElement('div');
    top.className = 'card-top';
    const name = document.createElement('span');
    name.className = 'sensor-name';
    name.textContent = sensor.name;  // As written in the sketch; never HTML.
    const tag = document.createElement('span');
    const [kind, label] = fresh ? sensorStatus(ok) : ['waiting', 'Sensor offline'];
    tag.className = `status-tag ${kind}`;
    tag.textContent = t(label);
    top.append(name, tag);
    const reading = document.createElement('div');
    reading.className = 'water-reading';
    const value = document.createElement('strong');
    value.textContent = ok ? formatCustom(sensor.value, sensor.unit) : '—';
    reading.append(value);
    card.append(top, reading);
    return card;
  }));
  return entries.some(([, sensor]) => live && Number.isFinite(sensor.updatedAt) && now - sensor.updatedAt <= CUSTOM_SENSOR_TIMEOUT);
}

function paint(state) {
  // Network/authentication failures still need a complete offline display.
  state = {air1: {}, air2: {}, water1: {}, water2: {}, airDifference: {}, ...state};
  // Online, the board may be plugged into this computer or into another computer signed in
  // with the same account. Readings show either way; the USB controls only act on this computer.
  const live = Boolean(state.connected);
  const ownsPort = browserSerial ? Boolean(web.port) : live;
  const elsewhere = browserSerial && live && !web.port;
  byId('live-empty').hidden = live;
  byId('rescan-ports').disabled = ownsPort || (browserSerial && !webSupported());
  const recording = byId('recording-status');
  recording.textContent = state.recording
    ? `${t(state.recording.message)}${state.recording.pending ? ` ${t('Pending measurements:')} ${state.recording.pending}.` : ''}`
    : t('Recording status unavailable.');
  lastState = structuredClone(state);
  // Readings carry server timestamps; a wrong clock on this computer must not hide them.
  const now = Number.isFinite(state.serverTime) ? state.serverTime : Date.now() / 1000;
  const airOffline = !live || !state.airUpdatedAt || now - state.airUpdatedAt > 10;
  const waterOffline = !live || !state.waterUpdatedAt || now - state.waterUpdatedAt > 10;
  const customFresh = paintCustom(state.sensors, live, now);
  // A board that only sends other sensors should not show four empty air/water cards.
  const onlyCustom = live && Object.keys(state.sensors || {}).length > 0;
  byId('air-section').hidden = onlyCustom && !state.airUpdatedAt;
  byId('water-section').hidden = onlyCustom && !state.waterUpdatedAt;
  if (airOffline) {
    state.air1 = {temperature: null, humidity: null};
    state.air2 = {temperature: null, humidity: null};
    state.airDifference = {temperature: null, humidity: null};
  }
  if (waterOffline) {
    state.water1 = {temperature: null};
    state.water2 = {temperature: null};
    state.waterDifference = null;
  }
  connected = ownsPort;
  const help = byId('help-text');
  help.dataset.i18n = elsewhere
    ? 'The Arduino is connected to another computer signed in with this account.'
    : live
      ? 'Keep the Arduino connected to save readings for your school.'
      : 'Plug it into this computer with USB, then choose it below.';
  help.textContent = t(help.dataset.i18n);
  const pill = byId('live-pill');
  pill.classList.toggle('connected', live);
  byId('live-label').textContent = t(live ? 'Connected' : 'Not connected');
  connectButton.textContent = t(ownsPort ? 'Disconnect' : 'Connect');
  // Online the port can be switched while connected; locally the Python reader owns it.
  portSelect.disabled = browserSerial ? web.detecting : ownsPort;

  if (!live) {
    ['air1-status','air2-status','water1-status','water2-status'].forEach(id => status(id, 'waiting', 'Sensor offline'));
  } else if (state.updatedAt) {
    const air1ok = state.air1.temperature !== null && state.air1.humidity !== null;
    const air2ok = state.air2.temperature !== null && state.air2.humidity !== null;
    const water1ok = state.water1.temperature !== null && state.water1.temperature !== -127;
    const water2ok = state.water2.temperature !== null && state.water2.temperature !== -127;
    const [a1kind,a1label] = sensorStatus(air1ok);
    const [a2kind,a2label] = sensorStatus(air2ok);
    const [w1kind,w1label] = sensorStatus(water1ok);
    const [w2kind,w2label] = sensorStatus(water2ok);
    status('air1-status', a1kind, a1label); status('air2-status', a2kind, a2label);
    status('water1-status', w1kind, w1label); status('water2-status', w2kind, w2label);
  }

  if (airOffline) ['air1-status', 'air2-status'].forEach(id => status(id, 'waiting', 'Sensor offline'));
  if (waterOffline) ['water1-status', 'water2-status'].forEach(id => status(id, 'waiting', 'Sensor offline'));

  byId('air1-temp').textContent = fmt(state.air1.temperature, 1, ' °C');
  byId('air1-humidity').textContent = fmt(state.air1.humidity, 0, ' %');
  byId('air2-temp').textContent = fmt(state.air2.temperature, 1, ' °C');
  byId('air2-humidity').textContent = fmt(state.air2.humidity, 0, ' %');
  byId('water1-temp').textContent = state.water1.temperature === -127 ? '\u2014' : fmt(state.water1.temperature, 1, ' °C');
  byId('water2-temp').textContent = state.water2.temperature === -127 ? '\u2014' : fmt(state.water2.temperature, 1, ' °C');
  byId('air-diff-temp').textContent = fmt(state.airDifference.temperature, 1, ' °C');
  byId('air-diff-humidity').textContent = fmt(state.airDifference.humidity, 0, ' %');
  byId('water-diff').textContent = fmt(state.waterDifference, 2, ' °C');
  if (state.updatedAt) {
    byId('updated').textContent = `${t('Last reading:')} ${new Date(state.updatedAt * 1000).toLocaleTimeString(language === 'bg' ? 'bg-BG' : 'en-GB', {hour:'2-digit',minute:'2-digit',second:'2-digit'})}`;
  } else {
    byId('updated').textContent = t('Readings update about every 2 seconds.');
  }
  // A search result stays readable for a while before the regular status line returns.
  if (!notice.classList.contains('error') && !(browserSerial && Date.now() < web.noticeUntil)) {
    if (live && airOffline && waterOffline && !customFresh) {
      setNotice('Arduino connected. Sensors offline: no recent sensor readings. Startup text is not sensor data.');
    } else if (state.message) {
      setNotice(state.message);
    }
  }
}

async function webRefreshPorts() {
  portSelect.innerHTML = '';
  if (!webSupported()) {
    const option = new Option(t('No Arduino found'), '');
    option.dataset.i18n = 'No Arduino found';
    portSelect.append(option);
    byId('rescan-ports').disabled = true;
    connectButton.disabled = true;
    autoConnectToggle.disabled = true;
    setNotice(window.isSecureContext
      ? 'This browser cannot read USB. Use Chrome, Edge or Firefox on a computer.'
      : 'Reading USB needs a secure https:// address.', true, 'support');
    return [];
  }
  const ports = await navigator.serial.getPorts();
  web.ports = ports;
  if (!ports.length) {
    const option = new Option(t('No Arduino found'), '');
    option.dataset.i18n = 'No Arduino found';
    portSelect.append(option);
    byId('detect-ports').disabled = true;
    if (!connected) setNotice('Plug in the Arduino, then click Find Arduino and choose your board.');
    return ports;
  }
  byId('detect-ports').disabled = web.detecting;
  ports.forEach((port, index) => {
    const name = webPortName(port);
    portSelect.append(new Option(port === web.port ? `${name} ✓` : name, String(index)));
  });
  const add = new Option(t('Add port…'), 'add');
  add.dataset.i18n = 'Add port…';
  portSelect.append(add);
  const current = ports.indexOf(web.port);
  if (current >= 0) portSelect.value = String(current);
  if (!connected && ports.length === 1 && !autoConnectToggle.checked) setNotice('Arduino found. Click Connect to show the readings.');
  return ports;
}

async function refreshPorts() {
  if (browserSerial) return webRefreshPorts();
  try {
    const response = await fetch('/api/ports', {cache:'no-store'});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Could not connect.');
    const previous = portSelect.value;
    portSelect.innerHTML = '';
    if (data.ports.length === 0) {
      const option = document.createElement('option');
      option.value = '';
      option.dataset.i18n = data.error || 'No Arduino found';
      option.textContent = t(option.dataset.i18n);
      portSelect.append(option);
      if (!connected) setNotice('Plug in an Arduino. Auto-connect will detect it, or use Find Arduino.');
      return [];
    }
    for (const port of data.ports) {
      const option = document.createElement('option');
      option.value = port.device;
      option.textContent = `${port.name} (${port.device})`;
      portSelect.append(option);
    }
    if (data.ports.some(port => port.device === previous)) portSelect.value = previous;
    if (!connected) setNotice('Arduino found. Click Connect to show the readings.');
    return data.ports;
  } catch {
    paint({connected: false, message: ''});
    setNotice(serverUnreachable, true);
    return null;
  }
}

async function refreshState() {
  try {
    const response = await fetch('/api/state', {cache:'no-store'});
    if (!response.ok) throw new Error('State unavailable');
    const state = await response.json();
    if (lastNotice.source === 'state') setNotice('');
    paint(state);
  } catch {
    paint({connected: false, message: ''});
    setNotice(serverUnreachable, true, 'state');
  }
}

connectButton.addEventListener('click', async () => {
  if (connectionBusy) return;
  connectionBusy = true;
  connectButton.disabled = true;
  setNotice('');
  try {
    if (browserSerial) {
      if (web.port) {
        setAutoConnect(false);
        await webClose(true);
        setNotice('Disconnected. Connect the Arduino to begin.');
      } else {
        const chosen = web.ports[Number(portSelect.value)];
        // Without a remembered port, open the browser's chooser (needs this click).
        await webConnectChosen(chosen || await webChoosePort());
      }
      await refreshState();
      return;
    }
    if (connected) {
      setAutoConnect(false);
      const response = await fetch('/api/disconnect', {method:'POST'});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || result.message || 'Could not connect.');
    } else {
      const previousPort = portSelect.value;
      const ports = await refreshPorts();
      if (ports === null) return;
      if (!ports.length) throw new Error('Choose an Arduino port first.');
      if (!ports.some(port => port.device === previousPort) && ports.length > 1) {
        portSelect.value = '';
        throw new Error('Multiple boards found. Choose one and click Connect.');
      }
      const response = await fetch('/api/connect', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({port:portSelect.value, baudRate: devMode ? Number(byId('serial-baud').value) : 115200})
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || result.message || 'Could not connect.');
      setNotice(result.message);
    }
    await refreshState();
  } catch (error) {
    setNotice(error.message, true);
  } finally {
    connectButton.disabled = false;
    connectionBusy = false;
  }
});

document.addEventListener('sensor-language-change', () => {
    const previousNotice = {...lastNotice};
    if (lastState) paint(structuredClone(lastState));
    setNotice(previousNotice.message, previousNotice.isError, previousNotice.source);
});
translatePage();

async function startConnection() {
  await refreshState();
  await refreshPorts();
  await tryAutoConnect();
}
startConnection();
setInterval(refreshState, 1000);
setInterval(refreshSerial, 500);
setInterval(tryAutoConnect, 3000);
