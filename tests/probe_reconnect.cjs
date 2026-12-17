// Regression checks for BUG-003/005 without touching real USB ports or data.
// Run from the repository root: node tests/probe_reconnect.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const nodes = new Map();
function element(id) {
  if (!nodes.has(id)) {
    const classes = new Set();
    const item = {value:'', dataset:{}, children:[], handlers:{}, textContent:'',
      addEventListener(event, handler) { this.handlers[event] = handler; },
      setAttribute(){},
      append(child) { this.children.push(child); if (!this.value) this.value = child.value; },
      replaceChildren(...children) { this.children = children; },
      classList:{contains:key=>classes.has(key),
        toggle(key, enabled) { enabled ? classes.add(key) : classes.delete(key); }}
    };
    Object.defineProperty(item, 'innerHTML', {set() {this.children=[]; this.value='';}});
    nodes.set(id,item);
  }
  return nodes.get(id);
}
let currentPort = 'COM7', serverConnected = false, started = false;
let availablePorts = null, failState = false;
const attempts = [];
const response = (data, ok=true) => ({ok,json:async()=>data});
const context = vm.createContext({
  document:{getElementById:element, createElement:()=>element(`option-${nodes.size}`),
    querySelectorAll:()=>[], addEventListener(){}, body:element('body')},
  sessionStorage:{getItem:()=>null,setItem(){}}, structuredClone, Date, Number,
  t:text=>text, translatePage(){}, setInterval(){},
  async fetch(url, options={}) {
    // Hold the automatic startup routine; drive the exact sequence below.
    if (!started) return new Promise(()=>{});
    if (url === '/api/state') return failState ? response({},false) : response({connected:serverConnected,port:currentPort});
    if (url === '/api/ports') return response({ports:(availablePorts ?? [currentPort]).map(device=>({device,name:'Arduino'}))});
    if (url === '/api/auto-connect') {serverConnected=true; return response({connected:true});}
    if (url === '/api/disconnect') {serverConnected=false; return response({ok:true});}
    if (url === '/api/connect') {
      const {port} = JSON.parse(options.body);
      attempts.push(port);
      serverConnected = port === currentPort;
      return response({message:serverConnected ? 'Connected' : `Could not connect: ${port} unavailable`}, serverConnected);
    }
    throw new Error(`Unexpected request ${url}`);
  }
});
vm.runInContext(fs.readFileSync('web/js/app.js','utf8'), context);
(async()=>{
  started=true;
  await vm.runInContext('tryAutoConnect()',context);
  assert.equal(serverConnected,true);
  assert.equal(element('port-select').value,'COM7');
  await element('connect-button').handlers.click();
  assert.equal(serverConnected,false);
  assert.equal(element('auto-connect').checked,false);
  await element('connect-button').handlers.click();
  assert.equal(serverConnected,true);
  assert.deepEqual(attempts,['COM7']);
  console.log('Control passed: manual reconnect works when the port stays COM7.');
  await element('connect-button').handlers.click();
  attempts.length=0;
  // USB is re-enumerated at a different port before the next manual Connect.
  currentPort='COM8';
  await element('connect-button').handlers.click();
  assert.deepEqual(attempts,['COM8']);
  assert.equal(serverConnected,true);
  console.log('Passed: reconnect refreshes ports and connects on COM8.');
  await element('connect-button').handlers.click();
  availablePorts=['COM9','COM10'];
  await element('connect-button').handlers.click();
  assert.equal(serverConnected,false);
  assert.deepEqual(attempts,['COM8']);
  assert.equal(element('port-select').value,'');
  assert.match(element('notice').textContent,/Multiple boards/);
  availablePorts=[];
  await element('connect-button').handlers.click();
  assert.equal(serverConnected,false);
  assert.deepEqual(attempts,['COM8']);
  availablePorts=null;
  await vm.runInContext('tryAutoConnect()',context);
  assert.equal(serverConnected,false);
  await element('rescan-ports').handlers.click();
  await element('connect-button').handlers.click();
  assert.equal(serverConnected,true);
  assert.deepEqual(attempts,['COM8','COM8']);
  console.log('Passed: missing/ambiguous ports do not open a board; manual disconnect keeps auto-connect off.');
  failState=true;
  await vm.runInContext('refreshState()',context);
  assert.equal(element('notice').classList.contains('error'),true);
  failState=false;
  await vm.runInContext('refreshState()',context);
  assert.equal(element('notice').classList.contains('error'),false);
  vm.runInContext("setNotice('Could not connect: port busy',true)",context);
  await vm.runInContext('refreshState()',context);
  assert.equal(element('notice').textContent,'Could not connect: port busy');
  console.log('Passed: recovered state clears polling errors and preserves unrelated errors.');
})().catch(error=>{console.error(error);process.exitCode=1;});
