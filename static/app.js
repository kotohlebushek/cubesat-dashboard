const $ = id => document.getElementById(id);
const gauge = echarts.init($('cGauge')), egauge = echarts.init($('cEngGauge')),
  temps = echarts.init($('cTemps')),
  d1 = echarts.init($('cD1')), d2 = echarts.init($('cD2')), d3 = echarts.init($('cD3')),
  eng = echarts.init($('cEng'));
const zoom = [{type:'inside'},{type:'slider'}];
let page = 1, epage = 1, timer = null;
const hD = {1: echarts.init($('hD1')), 2: echarts.init($('hD2')), 3: echarts.init($('hD3'))};
const drumTab = {1: 'line', 2: 'line', 3: 'line'};
const AX = {axisLine:{lineStyle:{color:'#6c7a89'}},axisLabel:{color:'#a9b4c0'},splitLine:{lineStyle:{color:'#2a3542'}}};
const TT = {backgroundColor:'#161e27',borderColor:'#2a3542',textStyle:{color:'#e6edf3'}};
const fmtDT = iso => {
  const d = new Date(iso), p = n => String(n).padStart(2,'0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())} ${p(d.getDate())}.${p(d.getMonth()+1)}.${d.getFullYear()}`;
};
function autoY(pad) {
  return {...AX, scale: true,
    min: v => Math.floor(v.min - (pad || 1)), max: v => Math.ceil(v.max + (pad || 1))};
}
function lineChart(ch, t, data, color) {
  ch.setOption({textStyle:{color:'#e6edf3'},tooltip:{trigger:'axis',...TT},
    xAxis:{type:'category',data:t,...AX},yAxis:autoY(1),
    dataZoom:zoom.map(z=>({...z,textStyle:{color:'#a9b4c0'}})),
    series:[{type:'line',showSymbol:false,data,lineStyle:{color},
      markLine:{symbol:'none',label:{color:'#a9b4c0'},lineStyle:{color:'#6c7a89'},data:[{type:'average'}]}}]}, true);
}
function probeChart(ch, t, matrix) {
  ch.setOption({textStyle:{color:'#e6edf3'},
    tooltip:{trigger:'axis',...TT},legend:{show:false},
    xAxis:{type:'category',data:t,...AX},yAxis:autoY(50),
    dataZoom:zoom.map(z=>({...z,textStyle:{color:'#a9b4c0'}})),
    series:(matrix||[]).map((row,i)=>({name:'Проба №'+(i+1),type:'line',showSymbol:false,data:row}))}, true);
}
function lerp(a, b, t) { return Math.round(a + (b - a) * t); }
function mix(c1, c2, t) {
  return `rgb(${lerp(c1[0],c2[0],t)},${lerp(c1[1],c2[1],t)},${lerp(c1[2],c2[2],t)})`;
}
// Непрерывный градиент холод→тепло, от данных не зависит: 100 стопов синий→зелёный→красный.
const TEMP_GRAD = (() => {
  const cold = [32,107,196], mid = [47,179,68], hot = [201,42,42], out = [], N = 100;
  for (let i = 0; i < N; i++) {
    const f = i / (N - 1);
    out.push([f, f < 0.5 ? mix(cold, mid, f * 2) : mix(mid, hot, (f - 0.5) * 2)]);
  }
  out[N - 1][0] = 1;
  return out;
})();
const ENG_GRAD = [[1/3, '#206bc4'], [2/3, '#2fb344'], [1, '#c92a2a']];
// Центры третей шкалы [-1, 1]: стрелка стоит в середине своего сектора.
const ENG_POS = {'Переохлаждение': -2/3, 'Норма': 0, 'Перегрев': 2/3};
const ENG3 = {v: 0, label: 'Норма', color: '#2fb344'};

async function refresh() {
  const [ov, s] = await Promise.all([fetch('/api/overview').then(r=>r.json()),
    fetch('/api/series?limit=500').then(r=>r.json())]);
  const tl = s.t.map(fmtDT);
  $('kCount').textContent = ov.count;
  if (ov.last) {
    $('kLast').textContent = `#${ov.last.id} ${ov.last.packet_type}`;
    const av = s.t_avg.filter(v => v != null);
    if (av.length >= 2) {
      const d = +(av[av.length - 1] - av[av.length - 2]).toFixed(2);
      $('kTempDelta').innerHTML = `<span class="badge ${d > 0 ? 'bg-red-lt' : d < 0 ? 'bg-blue-lt' : 'bg-secondary-lt'}">${d > 0 ? '▲' : d < 0 ? '▼' : '='} ${Math.abs(d)}</span>`;
    } else {
      $('kTempDelta').innerHTML = '';
    }
    const b = $('kEng');
    b.textContent = 'Состояние шагового двигателя: ' + ov.last.engine_label;
    b.className = 'badge ' + (ov.last.engine_label === 'Норма' ? 'bg-green-lt' : 'bg-red-lt');
    ENG3.label = ov.last.engine_label === 'Норма' ? 'Норма'
      : ov.last.engine_label.includes('Перегрев') ? 'Перегрев' : 'Переохлаждение';
    ENG3.v = ENG_POS[ENG3.label];
    ENG3.color = ENG3.label === 'Перегрев' ? '#c92a2a' : ENG3.label === 'Переохлаждение' ? '#206bc4' : '#2fb344';
  }
  const g = s.gauge;
  gauge.setOption({series:[{type:'gauge',startAngle:180,endAngle:0,min:g.min,max:g.max,
    axisLine:{lineStyle:{width:14,color:TEMP_GRAD}},
    axisLabel:{show:false},axisTick:{show:false},splitLine:{show:false},title:{show:false},
    pointer:{itemStyle:{color:'#e6edf3'}},detail:{formatter:'{value} °C',color:'#e6edf3'},
    data:[{value:g.last}]}]}, true);
  egauge.setOption({series:[{type:'gauge',startAngle:180,endAngle:0,min:-1,max:1,
    splitNumber:3,
    axisLine:{lineStyle:{width:14,color:ENG_GRAD}},
    axisLabel:{show:false},axisTick:{show:false},splitLine:{show:false},
    title:{show:false},pointer:{itemStyle:{color:'#e6edf3'}},
    detail:{formatter:ENG3.label,textStyle:{color:ENG3.color,fontSize:18}},
    data:[{value:ENG3.v}]}]}, true);
  lineChart(temps, tl, s.t_avg, '#4c6ef5');
  const dh = s.drums || {};
  const charts = {1: d1, 2: d2, 3: d3};
  for (const did of [1, 2, 3]) {
    const dd = dh[String(did)] || {t: [], rows: []};
    const tdd = (dd.t || []).map(fmtDT);
    probeChart(charts[did], tdd, dd.rows);
    const cells = [];
    (dd.rows || []).forEach((row, pi) => row.forEach((v, ti) => cells.push([ti, pi, v])));
    let vmax = 1;
    (dd.rows || []).forEach(row => row.forEach(v => { if (v > vmax) vmax = v; }));
    hD[did].setOption({textStyle: {color: '#e6edf3'}, tooltip: {...TT, formatter: p =>
        `${tdd[p.value[0]] || ''}<br>Проба №${p.value[1] + 1}: ${p.value[2]}`},
      grid: {left: 44, right: 8, top: 8, bottom: 56},
      xAxis: {type: 'category', data: tdd, axisLabel: {show: false}, ...AX},
      yAxis: {type: 'category', data: Array.from({length: 10}, (_, i) => '№' + (i + 1)), ...AX},
      visualMap: {min: 0, max: vmax, calculable: true, orient: 'horizontal', left: 'center', bottom: 0,
        textStyle: {color: '#a9b4c0'}, inRange: {color: ['#0f141b', '#206bc4', '#2fb344', '#fab005', '#c92a2a']}},
      series: [{type: 'heatmap', data: cells,
        emphasis: {itemStyle: {borderColor: '#fff', borderWidth: 1}}}]}, true);
  }
  const nCool = s.eng.filter(v=>v===-1).length, nOk = s.eng.filter(v=>v===0).length,
    nHot = s.eng.filter(v=>v===1).length;
  eng.setOption({textStyle:{color:'#e6edf3'},tooltip:{...TT,formatter:p=>`${p.name}: ${p.value} кадров (${(p.percent||0).toFixed(1)}%)`},
    legend:{bottom:0,textStyle:{color:'#a9b4c0'}},
    series:[{type:'pie',radius:['45%','70%'],center:['50%','45%'],
      label:{color:'#e6edf3',formatter:'{b}\n{c}'},
      data:[{value:nCool,name:'Переохлаждение',itemStyle:{color:'#206bc4'}},
            {value:nOk,name:'Норма',itemStyle:{color:'#2fb344'}},
            {value:nHot,name:'Перегрев',itemStyle:{color:'#c92a2a'}}]}]}, true);
  loadPage(page); loadEngPage(epage);
}

const ENG_BADGE = {'Норма': 'bg-green-lt', 'Перегрев': 'bg-red-lt',
  'Переохлаждение': 'bg-blue-lt', 'Перегрев и переохлаждение': 'bg-orange-lt'};
const ENG_SHORT = {'Норма': 'Норма', 'Перегрев': 'Перегрев',
  'Переохлаждение': 'Переохл.', 'Перегрев и переохлаждение': 'Перегр.+переохл.'};

function pagerHTML(pages, cur) {
  // Всегда 7 элементов: ‹ + 5 номеров + ›, ширина строки не меняется.
  let start = Math.min(Math.max(cur - 2, 1), Math.max(pages - 4, 1));
  const nums = [0, 1, 2, 3, 4].map(k => {
    const i = start + k;
    const dis = i > pages ? ' disabled' : '';
    const act = i === cur ? ' active' : '';
    return `<li class="page-item${act}${dis}"><a class="page-link" href="#" data-p="${i}">${i}</a></li>`;
  }).join('');
  return `<li class="page-item${cur <= 1 ? ' disabled' : ''}"><a class="page-link" href="#" data-p="${cur - 1}">‹</a></li>` +
    nums +
    `<li class="page-item${cur >= pages ? ' disabled' : ''}"><a class="page-link" href="#" data-p="${cur + 1}">›</a></li>`;
}
function bindPager(el, fn) {
  el.querySelectorAll('a').forEach(a => a.onclick = e => {
    e.preventDefault();
    const li = a.parentElement;
    if (li.classList.contains('disabled') || li.classList.contains('active')) return;
    fn(+a.dataset.p);
  });
}

async function loadPage(p) {
  page = p;
  const d = await fetch(`/api/packets?page=${p}&per_page=6`).then(r=>r.json());
  $('kTotal').textContent = `всего ${d.total}`;
  $('plist').innerHTML = d.items.map(x=>
    `<a href="#" class="list-group-item list-group-item-action py-2" data-id="${x.id}">
      <div class="d-flex justify-content-between align-items-center gap-2">
        <span class="font-monospace text-truncate">#${x.id} · ${x.packet_type}</span>
        <span class="badge bg-violet-lt flex-shrink-0">сеанс №${x.dataset_id}</span>
      </div>
      <div class="text-secondary small">${fmtDT(x.received_at)}</div>
    </a>`).join('');
  document.querySelectorAll('#plist a').forEach(a=>a.onclick=e=>{e.preventDefault();showPacket(a.getAttribute('data-id'));});
  $('pager').innerHTML = pagerHTML(d.pages, d.page);
  bindPager($('pager'), loadPage);
}

async function loadEngPage(p) {
  epage = p;
  const d = await fetch(`/api/packets?page=${p}&per_page=6`).then(r=>r.json());
  $('englist').innerHTML = d.items.map(x=>
    `<div class="list-group-item py-2">
      <div class="d-flex justify-content-between align-items-center gap-2">
        <span class="font-monospace text-truncate">#${x.id} · ${x.packet_type}</span>
        <span class="badge ${ENG_BADGE[x.engine_label] || 'bg-secondary-lt'} flex-shrink-0 text-nowrap" title="${x.engine_label}">${ENG_SHORT[x.engine_label] || x.engine_label}</span>
      </div>
      <div class="text-secondary small">${fmtDT(x.received_at)} · сеанс №${x.dataset_id}</div>
    </div>`).join('');
  $('engpager').innerHTML = pagerHTML(d.pages, d.page);
  bindPager($('engpager'), loadEngPage);
}

async function showPacket(id) {
  const d = await fetch(`/api/packet/${id}`).then(r=>r.json());
  $('mTitle').textContent = `Телеметрический кадр №${d.id} · ${d.packet_type}`;
  const FALL = {label:'Данные', color:'#868e96'};
  const segOf = i => d.segments.find(s=>i>=s.range[0]&&i<=s.range[1]) || FALL;
  $('mHex').innerHTML = d.raw_bytes.map((b,i)=>{const s=segOf(i);
    return `<span title="${s.label}" style="background:${s.color}22;border:1px solid ${s.color}">${b}</span>`;}).join('');
  $('mLegend').innerHTML = d.segments.map(s=>
    `<span class="badge" style="background:${s.color};color:#fff">${s.label}</span>`).join('');
  const x = d.decoded;
  $('mDecoded').textContent =
`Тип: ${d.packet_type} · Сеанс снятия проб: ${x.dataset_id}
Температура полезной нагрузки: ${(x.temperatures_c||[]).join(', ')} (средняя ${d.temp_avg} °C)
Состояние шагового двигателя: ${d.engine_label}
${(x.drums||[]).map(g=>`Барабан №${g.drum_id}: ${g.samples.join(', ')}`).join('\n')}`;
  new bootstrap.Modal($('mPacket')).show();
}

function armTimer() {
  if (timer) clearInterval(timer);
  const v = +$('ival').value;
  if (v > 0) timer = setInterval(refresh, v * 1000);
}
$('ival').addEventListener('change', armTimer);
document.querySelectorAll('[data-drum]').forEach(ul => {
  ul.querySelectorAll('a').forEach(a => a.onclick = e => {
    e.preventDefault();
    const did = ul.dataset.drum;
    drumTab[did] = a.dataset.tab;
    ul.querySelectorAll('a').forEach(x => x.classList.remove('active'));
    a.classList.add('active');
    $('cD' + did).classList.toggle('d-none', drumTab[did] !== 'line');
    $('hD' + did).classList.toggle('d-none', drumTab[did] !== 'heat');
    (did === '1' ? d1 : did === '2' ? d2 : d3).resize(); hD[did].resize();
  });
});
$('ingest').addEventListener('submit', async e => {
  e.preventDefault();
  const r = await fetch('/api/ingest',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({hex:$('hex').value})});
  $('msg').textContent = r.ok ? 'кадр принят, id='+(await r.json()).id : 'ошибка: '+(await r.text());
  if (r.ok) refresh();
});
refresh(); armTimer();
window.addEventListener('resize', ()=>[gauge.resize(),egauge.resize(),temps.resize(),d1.resize(),d2.resize(),d3.resize(),eng.resize(),hD[1].resize(),hD[2].resize(),hD[3].resize()]);
