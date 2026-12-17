// All charts render locally without external scripts or services.
(() => {
  const definitions = [
    ['air1','temperature','AIR SENSOR 1'], ['air1','humidity','AIR SENSOR 1'],
    ['air2','temperature','AIR SENSOR 2'], ['air2','humidity','AIR SENSOR 2'],
    ['water1','temperature','WATER SENSOR 1'], ['water2','temperature','WATER SENSOR 2'],
    ['air_difference','temperature','Air difference'], ['air_difference','humidity','Air difference'],
    ['water_difference','temperature','Water difference']
  ];
  const source = document.getElementById('history-source');
  const range = document.getElementById('history-range');
  const date = document.getElementById('history-date');
  const today = new Date();
  date.value = `${today.getFullYear()}-${String(today.getMonth()+1).padStart(2,'0')}-${String(today.getDate()).padStart(2,'0')}`;
  const status = document.getElementById('history-status');
  const containers = Object.fromEntries(['air1', 'air2', 'water1', 'water2',
    'air-difference', 'water-difference'].map(key => [key, document.getElementById(`${key}-graphs`)]));
  const customGraphs = document.getElementById('custom-graphs');
  const customSection = document.getElementById('custom-history');
  let latest = null, request = 0, loading = false, lastError = '';
  const refresh = document.getElementById('history-refresh');
  const panel = document.getElementById('history-panel');
  const loadingText = 'Loading history. Larger time ranges may take a moment.';
  function updateStatus() {
    status.textContent = loading ? t(loadingText) : lastError ? t(lastError) : latest ? t(source.value === 'sample' ? 'Sample data — generated examples, not Arduino readings.' : 'Saved readings for your school. Times are local; points show time averages.') : '';
  }
  function svg(name, attrs, text) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', name);
    Object.entries(attrs).forEach(([key,value]) => node.setAttribute(key,value));
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function render() {
    Object.values(containers).forEach(container => container.replaceChildren());
    customGraphs.replaceChildren();
    const items = definitions.map(([sensor, metric, label]) => ({
      sensor, metric, unit: metric === 'humidity' ? '%' : '°C',
      title: `${t(label)} · ${t(metric === 'humidity' ? 'Humidity' : 'Temperature')}`,
      container: containers[sensor.replace('_', '-')],
      className: sensor.endsWith('_difference') ? 'sensor-card graph-card' : 'graph-card inline-graph',
      minPad: metric === 'humidity' ? 1 : .2,
    }));
    // Other sensors ("Name: value unit" lines): one graph each, named as in the sketch.
    const custom = (latest?.series || []).filter(entry => entry.custom);
    customSection.hidden = !custom.length;
    for (const entry of custom) {
      items.push({sensor: entry.sensor, metric: entry.measurement, unit: entry.unit,
        title: entry.unit ? `${entry.name} (${entry.unit})` : entry.name,
        container: customGraphs, className: 'sensor-card graph-card', minPad: .2});
    }
    for (const {sensor, metric, unit, title, container, className, minPad} of items) {
      const points = latest?.series.find(s => s.sensor === sensor && s.measurement === metric)?.points || [];
      const card = document.createElement('article');
      card.className = className;
      const heading = document.createElement('h3');
      heading.textContent = title;
      card.append(heading);
      const summary = document.createElement('p');
      summary.className = points.length ? 'graph-summary' : 'graph-empty';
      summary.textContent = points.length ? `${t('Latest average:')} ${points.at(-1)[1].toFixed(2)}${unit ? ` ${unit}` : ''}` : t(loading ? 'Loading graphs…' : lastError ? 'History unavailable.' : 'No readings in this time range.');
      card.append(summary);
      if (points.length) {
        const chart = svg('svg', {viewBox:'0 0 480 230', role:'img', 'aria-label':title});
        chart.append(svg('title', {}, title));
        const values = points.map(p => p[1]);
        const low = Math.min(...values), high = Math.max(...values);
        const pad = Math.max((high-low)*.15, minPad);
        const min = low-pad, max = high+pad;
        const end = latest.rangeEnd ?? latest.fetchedAt;
        const start = range.value === 'date' ? latest.rangeStart : range.value === 'all'
          ? Math.min(latest.rangeStart ?? Math.min(...latest.series.flatMap(s => s.points.map(p => p[0]))), end-1000)
          : end-Number(range.value)*3600000;
        const x = stamp => 62+(stamp-start)/(end-start)*396;
        const y = value => 182-(value-min)/(max-min)*160;
        for (let i=0; i<=4; i++) {
          const value = min+(max-min)*i/4;
          chart.append(svg('line', {x1:62,x2:458,y1:y(value),y2:y(value),class:'graph-grid'}));
          chart.append(svg('text', {x:54,y:y(value)+4,'text-anchor':'end'},value.toFixed(1)));
        }
        chart.append(svg('text', {x:62,y:13},unit));
        const format = new Intl.DateTimeFormat(document.documentElement.lang, {
          hour:'2-digit',minute:'2-digit',...(range.value === 'all' || Number(range.value)>24 ? {month:'short',day:'numeric'} : {}),
          ...(end-start>365*86400000 ? {year:'numeric'} : {})
        });
        for (let i=0; i<3; i++) {
          const stamp = start+(end-start)*i/2;
          chart.append(svg('text', {x:x(stamp),y:209,'text-anchor':i===0?'start':i===2?'end':'middle'},format.format(stamp)));
        }
        let previous = null;
        const path = points.map(([stamp,value]) => {
          const move = previous===null || stamp-previous>latest.bucketSeconds*1000;
          previous = stamp;
          return `${move?'M':'L'}${x(stamp).toFixed(2)},${y(value).toFixed(2)}`;
        }).join(' ');
        chart.append(svg('path', {d:path,class:'graph-line'}));
        for (const [stamp,value] of points) {
          const dot = svg('circle', {cx:x(stamp),cy:y(value),r:3,class:'graph-point'});
          dot.append(svg('title', {},`${new Date(stamp).toLocaleString(document.documentElement.lang)}: ${value.toFixed(2)}${unit ? ` ${unit}` : ''}`));
          chart.append(dot);
        }
        card.append(chart);
      }
      container.append(card);
    }
  }
  async function load() {
    if (range.value === 'date' && !date.reportValidity()) return;
    const id = ++request;
    latest = null;
    loading = true;
    lastError = '';
    refresh.disabled = true;
    panel.setAttribute('aria-busy', 'true');
    updateStatus();
    render();
    try {
      const params = new URLSearchParams({source: source.value, hours: range.value === 'date' ? '24' : range.value});
      if (range.value === 'date') {
        const [year, month, day] = date.value.split('-').map(Number);
        params.set('start', new Date(year, month-1, day).getTime()/1000);
        params.set('end', new Date(year, month-1, day+1).getTime()/1000);
      }
      const response = await fetch(`/api/history?${params}`, {cache:'no-store'});
      const data = await response.json();
      if (id !== request) return;
      if (!response.ok) throw new Error(data.error || 'History unavailable.');
      // End the time axis at the server's clock: this computer's clock may be wrong.
      latest = {...data,fetchedAt:Number.isFinite(data.serverTime) ? data.serverTime : Date.now()};
      loading = false;
      updateStatus();
      render();
    } catch (error) {
      if (id === request) { loading = false; lastError = error.message; updateStatus(); render(); }
    } finally {
      if (id === request) { refresh.disabled = false; panel.setAttribute('aria-busy', 'false'); }
    }
  }
  source.addEventListener('change',load);
  range.addEventListener('change', () => {
    document.getElementById('history-date-control').hidden = range.value !== 'date';
    load();
  });
  date.addEventListener('change', load);
  document.getElementById('history-refresh').addEventListener('click',load);
  document.addEventListener('sensor-language-change', () => { updateStatus(); render(); });
  document.addEventListener('dashboard-view-change', event => {
    if (event.detail === 'history' && !latest && !loading) load();
  });
  render();
})();
