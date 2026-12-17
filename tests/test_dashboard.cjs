// Headless Chrome checks with an isolated local API fixture; no real accounts or readings change.
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {spawn} = require('node:child_process');
const assert = require('node:assert/strict');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const root = path.join(__dirname, '..', 'web');
const artifacts = path.join(__dirname, '..', 'data');
let connected = false, failState = false, historyRequests = 0, role = 'admin';
let autoAvailable = false, autoConnections = 0;
let portDevice = 'COM_TEST', lastConnect = null;
let setupRequired = false, failChoices = false, lastLogin = null;
let lastHistoryQuery = null;
let lastAccountWrite = null;
const series = [['air1','temperature'],['air1','humidity'],['air2','temperature'],
  ['air2','humidity'],['water1','temperature'],['water2','temperature'],
  ['air_difference','temperature'],['air_difference','humidity'],['water_difference','temperature']];
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://localhost');
  let data;
  if (url.pathname === '/api/auth/status') data = {setup_required:setupRequired};
  if (url.pathname === '/api/auth/usernames') {
    if (failChoices) { res.writeHead(503, {'Content-Type':'application/json'}); res.end('{"error":"Unavailable"}'); return; }
    data = {accounts:[{username:'school-one',school:'1'},{username:'school-two',school:'2'}]};
  }
  if (url.pathname === '/api/schools') data = {schools:[{id:1,name:'1'},{id:2,name:'2'}]};
  if (url.pathname === '/api/auth/login') {
    let body='';
    req.on('data',chunk=>body+=chunk);
    req.on('end',()=>{lastLogin=JSON.parse(body);res.setHeader('Content-Type','application/json');res.end('{"user":{"username":"school-two"}}');});
    return;
  }
  if (url.pathname === '/api/auth/me') data = {user:{id:1, username:'School account', school:'1', school_id:1, role}};
  if (url.pathname === '/api/accounts') data = {accounts:[{id:2,username:'Sandanski',school:'Sandanski',school_id:1,role:'user',password:'fixture-password'}]};
  if (['/api/accounts/create','/api/accounts/update'].includes(url.pathname)) {
    let body='';
    req.on('data',chunk=>body+=chunk);
    req.on('end',()=>{lastAccountWrite={path:url.pathname,payload:JSON.parse(body)};res.setHeader('Content-Type','application/json');res.end('{"ok":true}');});
    return;
  }
  if (url.pathname === '/api/ports') data = {ports:[{device:portDevice, name:'Arduino (test)'}]};
  if (url.pathname === '/api/connect') {
    let body='';
    req.on('data',chunk=>body+=chunk);
    req.on('end',()=>{
      lastConnect=JSON.parse(body);
      connected=lastConnect.port===portDevice;
      res.writeHead(connected ? 200 : 400, {'Content-Type':'application/json'});
      res.end(JSON.stringify({ok:connected,message:connected ? 'Live readings' : 'Could not connect: stale port'}));
    });
    return;
  }
  if (url.pathname === '/api/auto-connect') {
    if (autoAvailable && !connected) { connected = true; autoConnections++; }
    data = {ok:connected, connected};
  }
  if (url.pathname === '/api/disconnect') { connected = false; data = {ok:true}; }
  if (url.pathname === '/api/state') {
    if (failState) { res.writeHead(503, {'Content-Type':'application/json'}); res.end('{"error":"Unavailable"}'); return; }
    data = {connected, port:portDevice, baudRate:115200, updatedAt:Date.now()/1000,
      airUpdatedAt:Date.now()/1000, waterUpdatedAt:Date.now()/1000, message:'Live readings',
      air1:{temperature:22.5,humidity:55}, air2:{temperature:23,humidity:57},
      water1:{temperature:20},water2:{temperature:20.5},
      airDifference:{temperature:-0.5,humidity:-2},waterDifference:-0.5,
      recording:{message:'Database connected. Valid readings are being recorded.',pending:0}};
  }
  if (url.pathname === '/api/serial') {
    const offline = url.searchParams.get('account_id') === '3';
    data = {output:offline ? '' : 'Air #1: 22.5 C 55 %\n',connected:connected && !offline,
      port:'COM_TEST',baudRate:115200, message:offline ? 'No Arduino connected for this user.' : '',
      accounts:[{id:2,username:'Sandanski',school:'1'},{id:3,username:'Offline user',school:'2'}]};
  }
  if (url.pathname === '/api/serial/clear') data = {ok:true};
  if (url.pathname === '/api/history') {
    const fetchedAt = Date.now();
    lastHistoryQuery = Object.fromEntries(url.searchParams);
    historyRequests++;
    data = {bucketSeconds:144,
      rangeStart: url.searchParams.has('start') ? Number(url.searchParams.get('start')) * 1000 : null,
      rangeEnd: url.searchParams.has('end') ? Number(url.searchParams.get('end')) * 1000 : null,
      series:series.map(([sensor,measurement],i) => ({sensor,measurement,
      points:Array.from({length:30}, (_,n) => [fetchedAt-(30-n)*144000, 22+i+Math.sin(n/4)]).filter((_,n)=>n!==15)}))};
  }
  if (data) { res.writeHead(200, {'Content-Type':'application/json'}); res.end(JSON.stringify(data)); return; }
  const name = url.pathname === '/' ? 'index.html' : url.pathname.slice(1);
  if (!['index.html','login.html','accounts.html','create-account.html','css/style.css','js/auth.js','js/app.js','js/graphs.js','js/i18n.js'].includes(name)) { res.writeHead(404); res.end(); return; }
  res.setHeader('Content-Type', name.endsWith('.css') ? 'text/css' : name.endsWith('.js') ? 'text/javascript' : 'text/html');
  let body = fs.readFileSync(path.join(root,name), 'utf8');
  if (name.endsWith('.html')) {
    body = body.replace(/<!-- include: ([a-z-]+\.html) -->/g, (_, partial) =>
      fs.readFileSync(path.join(root, 'partials', partial), 'utf8'));
    body = body.replace('{{accounts_current}}', name === 'accounts.html' ? ' aria-current="page"' : '')
      .replace('{{create_current}}', name === 'create-account.html' ? ' aria-current="page"' : '');
  }
  res.end(body);
});

(async () => {
  let chrome, ws, profile;
  try {
    await new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
    const executable = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
    profile = fs.mkdtempSync(path.join(os.tmpdir(),'sensor-dashboard-qa-'));
    chrome = spawn(executable, ['--headless=new','--disable-gpu','--no-first-run','--no-default-browser-check',
      '--remote-debugging-port=0',`--user-data-dir=${profile}`,'about:blank'], {windowsHide:true,stdio:'ignore'});
    chrome.on('error', error => { console.error(error.message); });
    const portFile = path.join(profile,'DevToolsActivePort');
    for (let attempt=0;attempt<100 && !fs.existsSync(portFile);attempt++) await delay(100);
    assert.ok(fs.existsSync(portFile),'Chrome debugging endpoint must start');
    const port = fs.readFileSync(portFile,'utf8').split('\n')[0];
    const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`,{method:'PUT'})).json();
    ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve,reject) => {ws.onopen=resolve;ws.onerror=reject;});
    let sequence=0;
    const pending = new Map(), errors=[];
    ws.onmessage = event => {
      const result = JSON.parse(event.data);
      if (result.method === 'Runtime.exceptionThrown') errors.push(result.params.exceptionDetails.text);
      const waiter = pending.get(result.id);
      if (waiter) { pending.delete(result.id); result.error ? waiter.reject(result.error) : waiter.resolve(result.result); }
    };
    function command(method,params={}) {
      return new Promise((resolve,reject) => {const id=++sequence;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));});
    }
    async function evaluate(expression) {
      const result = await command('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
      assert.ok(!result.exceptionDetails, JSON.stringify(result.exceptionDetails));
      return result.result.value;
    }
    async function until(expression) {
      for (let i=0;i<80;i++) {if(await evaluate(expression)) return; await delay(100);}
      throw new Error(`Timed out: ${expression}`);
    }
    await command('Runtime.enable');
    await command('Emulation.setDeviceMetricsOverride',{width:1280,height:1000,deviceScaleFactor:1,mobile:false});
    await command('Page.navigate',{url:`http://127.0.0.1:${server.address().port}/`});
    await until("document.getElementById('signed-in-user')?.textContent === 'School account · admin'");
    assert.equal(await evaluate("document.getElementById('create-account').hidden"),false);
    assert.equal(historyRequests,0,'Live view must not fetch expensive history');
    assert.equal(await evaluate("document.getElementById('history-panel').hidden"),true);
    await evaluate("document.getElementById('rescan-ports').click()");
    await evaluate("document.getElementById('open-history').click()");
    await until("document.querySelectorAll('#history-panel svg').length === 9");
    assert.equal(historyRequests,1);
    assert.equal(await evaluate("(document.querySelector('#history-panel .graph-line').getAttribute('d').match(/M/g)||[]).length"),2,'A missing bucket must break the graph');
    await evaluate("document.querySelector('[data-language=bg]').click()");
    assert.equal(historyRequests,1,'Changing language must not refetch history');
    assert.equal(await evaluate("document.getElementById('signed-in-user').textContent.includes('Училище 1')"),false);
    await evaluate("document.querySelector('[data-language=en]').click(); document.getElementById('live-tab').click(); document.getElementById('connect-button').click()");
    await until("document.getElementById('live-empty').hidden && document.getElementById('air1-temp').textContent.includes('22.5')");
    await evaluate("document.getElementById('live-tab').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}))");
    assert.equal(await evaluate("document.activeElement.id"),'history-tab');
    await evaluate("document.getElementById('dev-mode-button').click()");
    assert.equal(await evaluate("getComputedStyle(document.getElementById('history-panel')).display"),'none');
    assert.equal(await evaluate("document.getElementById('baud-control').hidden"),false);
    await until("document.getElementById('serial-user').options.length === 3");
    await evaluate("document.getElementById('serial-user').value='2'; document.getElementById('serial-user').dispatchEvent(new Event('change'))");
    await until("document.getElementById('serial-output').textContent.includes('Air #1')");
    await evaluate("document.getElementById('serial-user').value='3'; document.getElementById('serial-user').dispatchEvent(new Event('change'))");
    await until("document.getElementById('serial-status').textContent === 'No Arduino connected for this user.'");
    assert.equal(await evaluate("document.getElementById('serial-output').textContent"),'');
    assert.equal(await evaluate("document.getElementById('serial-clear').disabled"),true);
    await evaluate("document.getElementById('dev-mode-button').click()");
    assert.equal(await evaluate("document.getElementById('history-tab').getAttribute('aria-selected')"),'true');
    await command('Page.captureScreenshot',{format:'png'}).then(result => {
      fs.mkdirSync(artifacts,{recursive:true});fs.writeFileSync(path.join(artifacts,'dashboard-history-desktop.png'),Buffer.from(result.data,'base64'));
    });
    await command('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
    assert.equal(await evaluate('document.documentElement.scrollWidth <= window.innerWidth'),true,'Mobile history must fit the viewport');
    await evaluate("document.getElementById('live-tab').click()");
    assert.equal(await evaluate('document.documentElement.scrollWidth <= window.innerWidth'),true,'Mobile live readings must fit the viewport');
    await command('Page.captureScreenshot',{format:'png'}).then(result => fs.writeFileSync(path.join(artifacts,'dashboard-live-mobile.png'),Buffer.from(result.data,'base64')));
    await evaluate("document.getElementById('history-tab').click(); document.getElementById('history-source').value='sample'; document.getElementById('history-source').dispatchEvent(new Event('change'))");
    await until("document.getElementById('history-status').textContent.startsWith('Sample data')");
    assert.equal(historyRequests,2);
    await evaluate("document.getElementById('history-date').value='2026-10-25'; document.getElementById('history-range').value='date'; document.getElementById('history-range').dispatchEvent(new Event('change'))");
    await until("!document.getElementById('history-refresh').disabled");
    assert.equal(await evaluate("document.getElementById('history-date-control').hidden"),false);
    assert.equal(Number(lastHistoryQuery.start), await evaluate("new Date(2026,9,25).getTime()/1000"));
    assert.equal(Number(lastHistoryQuery.end), await evaluate("new Date(2026,9,26).getTime()/1000"));
    assert.equal(await evaluate('document.documentElement.scrollWidth <= window.innerWidth'),true,'Date picker must fit on mobile');
    failState=true;
    await until("document.getElementById('notice').classList.contains('error')");
    assert.equal(await evaluate("document.getElementById('live-empty').hidden"),false);
    failState=false;
    await until("!document.getElementById('notice').classList.contains('error') && document.getElementById('live-empty').hidden");
    role='user';
    await command('Page.reload');
    await until("document.body.dataset.userRole === 'user'");
    assert.equal(await evaluate("document.getElementById('manage-accounts').hidden && document.getElementById('create-account').hidden && document.getElementById('dev-mode-button').hidden"),true);
    assert.equal(await evaluate("document.getElementById('live-tab').getAttribute('aria-selected')"),'true');
    // A board plugged in after sign-in is detected by the periodic check.
    connected=false;
    autoAvailable=true;
    await until("document.getElementById('connect-button').textContent === 'Disconnect'");
    await delay(3200);
    assert.equal(autoConnections,1,'A connected board must not be reopened');
    // A USB interruption reconnects, but an explicit Disconnect pauses auto-connect.
    connected=false;
    await until("document.getElementById('connect-button').textContent === 'Connect'");
    await until("document.getElementById('connect-button').textContent === 'Disconnect'");
    assert.equal(autoConnections,2);
    await evaluate("document.getElementById('connect-button').click()");
    await until("!document.getElementById('auto-connect').checked");
    await delay(3200);
    assert.equal(connected,false);
    assert.equal(autoConnections,2);
    await command('Page.reload');
    await until("document.body.dataset.userRole === 'user'");
    assert.equal(await evaluate("document.getElementById('auto-connect').checked"),false,'Manual disconnect persists across page refresh');
    portDevice='COM_CHANGED';
    await evaluate("document.getElementById('connect-button').click()");
    await until("document.getElementById('connect-button').textContent === 'Disconnect'");
    assert.equal(lastConnect.port,'COM_CHANGED','Reconnect must refresh a stale port');
    assert.equal(lastConnect.baudRate,115200);
    await evaluate("document.getElementById('connect-button').click()");
    await until("document.getElementById('connect-button').textContent === 'Connect' && !document.getElementById('connect-button').disabled");
    await evaluate("document.getElementById('auto-connect').click()");
    await until("document.getElementById('connect-button').textContent === 'Disconnect'");
    assert.equal(autoConnections,3);
    await command('Page.navigate',{url:`http://127.0.0.1:${server.address().port}/login.html`});
    await until("document.querySelectorAll('#login-accounts option').length === 2");
    assert.equal(await evaluate("document.querySelector('input[name=username]').list.id"),'login-accounts');
    assert.equal(await evaluate("document.querySelector('#login-accounts option').label"),'school-one (1)');
    await evaluate("document.querySelector('[data-language=bg]').click()");
    assert.equal(await evaluate("document.querySelector('#login-accounts option').label"),'school-one (1)');
    await evaluate("document.querySelector('[data-language=en]').click(); document.querySelector('input[name=username]').value='typed-admin'");
    assert.equal(await evaluate("document.querySelector('input[name=username]').checkValidity()"),true,'Typing a name outside the list remains valid');
    await evaluate("document.querySelector('input[name=username]').value=document.querySelectorAll('#login-accounts option')[1].value; document.querySelector('input[name=password]').value='test-password-only'; document.getElementById('login-form').requestSubmit()");
    await until("document.body.classList.contains('dashboard')");
    assert.equal(lastLogin.username,'school-two');
    assert.equal(lastLogin.password,'test-password-only');
    failChoices=true;
    await command('Page.navigate',{url:`http://127.0.0.1:${server.address().port}/login.html`});
    await until("document.getElementById('account-message')?.textContent.includes('You can still type')");
    assert.equal(await evaluate("document.getElementById('login-submit').disabled"),false);
    failChoices=false;
    setupRequired=true;
    await command('Page.reload');
    await until("document.getElementById('auth-title')?.textContent === 'Create your admin account'");
    assert.equal(await evaluate("document.querySelector('input[name=username]').hasAttribute('list')"),false);
    assert.equal(await evaluate("document.getElementById('username-help').hidden"),true);
    assert.deepEqual(errors,[],'There must be no browser runtime errors');
    role='admin';
    await command('Page.navigate',{url:`http://127.0.0.1:${server.address().port}/accounts.html`});
    await until("document.querySelectorAll('#accounts-list tr').length === 1");
    assert.equal(await evaluate("document.querySelector('#accounts-list tr td:nth-child(6) span').textContent.includes('fixture-password')"),false);
    await evaluate("document.querySelector('#accounts-list tr td:nth-child(6) button').click()");
    assert.equal(await evaluate("document.querySelector('#accounts-list tr td:nth-child(6) span').textContent"),'fixture-password');
    await evaluate("document.querySelector('#accounts-list tr td:nth-child(6) button').click()");
    assert.equal(await evaluate("document.querySelector('#accounts-list tr td:nth-child(6) span').textContent.includes('fixture-password')"),false);
    assert.equal(await evaluate("document.getElementById('account-editor').hidden"),true);
    await evaluate("document.querySelector('#accounts-list tr td:last-child button').click()");
    assert.equal(await evaluate("document.getElementById('account-editor').hidden"),false);
    assert.equal(await evaluate("document.getElementById('account-list-section').hidden"),true);
    await evaluate("document.getElementById('cancel-edit').click()");
    assert.equal(await evaluate("document.getElementById('account-list-section').hidden"),false);
    await evaluate("document.querySelector('#accounts-list tr td:last-child button').click()");
    await evaluate("document.querySelector('[name=username]').value='Renamed'; document.getElementById('account-form').requestSubmit()");
    await until("document.getElementById('account-message').textContent === 'Account saved.'");
    assert.equal(lastAccountWrite.path,'/api/accounts/update');
    assert.equal(lastAccountWrite.payload.username,'Renamed');
    assert.equal(lastAccountWrite.payload.password,'');
    assert.equal(await evaluate("document.getElementById('account-list-section').hidden"),false);
    assert.equal(await evaluate("document.getElementById('account-editor').hidden"),true);
    await evaluate("document.querySelector('nav a[href=\"/create-account.html\"]').click()");
    await until("document.body.dataset.accountPage === 'create' && document.querySelector('[name=school_id]').options.length === 2");
    assert.equal(await evaluate("document.getElementById('accounts-list') === null"),true);
    assert.equal(await evaluate('document.documentElement.scrollWidth <= window.innerWidth'),true);
    await evaluate("document.querySelector('[name=username]').value='New school'; document.querySelector('[name=password]').value='test-password-only'; document.getElementById('account-form').requestSubmit()");
    await until("document.getElementById('account-message').textContent === 'Account saved.'");
    assert.equal(lastAccountWrite.path,'/api/accounts/create');
    assert.equal(lastAccountWrite.payload.username,'New school');
    assert.equal(await evaluate("document.querySelector('[name=username]').value"),'');
    console.log('Passed: dashboard, auto-connect, sign-in, admin navigation, separate account creation, and account editing.');
    console.log('Screenshots: data/dashboard-history-desktop.png and data/dashboard-live-mobile.png');
    // This separate browser uses only the temporary QA profile.
    command('Browser.close').catch(()=>{});
    await delay(500);
  } finally {
    ws?.close();
    chrome?.kill();
    server.closeAllConnections();
    server.close();
    if (profile && path.resolve(profile).startsWith(path.resolve(os.tmpdir()) + path.sep + 'sensor-dashboard-qa-')) {
      await delay(300);
      fs.rmSync(profile,{recursive:true,force:true,maxRetries:5,retryDelay:200});
    }
  }
})().catch(error => {console.error(error);process.exitCode=1;});
