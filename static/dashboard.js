/* CubeSat XXV — клиент дашборда.
 *
 * Обновление UI больше не передаётся HTML-фрагментами через параметры запроса:
 * страница раз в REFRESH секунд опрашивает JSON-эндпоинт /api/dashboard и сама
 * перерисовывает панели. Графики Plotly живут в стабильных div-контейнерах,
 * которые НИКОГДА не удаляются из DOM — их содержимое обновляется только через
 * Plotly.react/newPlot, поэтому графики не могут «пропасть» при автообновлении.
 */
(function () {
  'use strict';

  var state = window.__DASHBOARD__ || {};
  var refreshSeconds = state.refresh_seconds || 5;
  var selectedPacket = state.selected ? state.selected.record_id : null;

  function esc(value) {
    return String(value === null || value === undefined ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  /* ---------- Графики ---------- */

  // Стабильные id контейнеров графиков (совпадают с div_id на сервере).
  var CHART_IDS = ['ts-temp-per-c', 'ts-proby-barabanov-otschety', 'image-bargauge', 'avg-temp', 'temps-overview'];

  function renderChart(chart) {
    if (!chart || !window.Plotly) return;
    var el = document.getElementById(chart.id);
    if (!el) return;
    if (el.data && el.layout) {
      // график уже нарисован — обновляем данные на месте (без пересоздания div)
      Plotly.react(el, chart.data, chart.layout, chart.config || { responsive: true });
    } else {
      Plotly.newPlot(el, chart.data, chart.layout, chart.config || { responsive: true });
    }
  }

  function renderCharts(charts) {
    if (!charts) return;
    CHART_IDS.forEach(function (id) {
      for (var key in charts) {
        if (charts[key] && charts[key].id === id) { renderChart(charts[key]); }
      }
    });
  }

  /* ---------- Плитки обзора ---------- */

  function setText(id, value) {
    var el = document.getElementById(id);
    if (el) el.textContent = value;
  }

  function updateTiles(data) {
    var stats = data.stats || {};
    setText('stat-total', stats.total);
    setText('stat-science', stats.science_count);
    setText('stat-images', stats.image_count);
    setText('stat-last-time', stats.last_time || '—');

    var engine = (data.charts && data.charts.engine_state) || {};
    var engineTile = document.getElementById('engine-state-tile');
    if (engineTile && engine.label) {
      engineTile.innerHTML =
        '<div class="stat"><div class="value ' + esc(engine.cls) + '" style="font-size:22px;">' +
        esc(engine.label) + '</div><div class="label">Двигатель</div>' +
        (engine.state_hex ? '<div class="unit">состояние ' + esc(engine.state_hex) + '</div>' : '') +
        '</div>';
    }

    var tile = (data.charts && data.charts.avg_temp_tile) || {};
    var avgTile = document.getElementById('avg-temp-tile');
    if (avgTile) {
      if (tile.empty) {
        avgTile.innerHTML = '<div class="stat"><div class="value status-neutral">—</div>' +
          '<div class="label">Средняя температура, °C</div></div>';
      } else {
        var values = tile.spark || [];
        var width = 200, height = 46;
        var pts = values.map(function (v, i) {
          var x = 2 + i * (width - 4) / Math.max(values.length - 1, 1);
          var y = height - 4 - v * (height - 8);
          return x.toFixed(1) + ',' + y.toFixed(1);
        }).join(' ');
        avgTile.innerHTML =
          '<div class="stat"><div class="value ' + esc(tile.cls) + '" style="font-size:26px;">' +
          esc(tile.value) + '</div><div class="label">Средняя температура, °C</div>' +
          '<svg class="sparkline" viewBox="0 0 ' + width + ' ' + height + '" preserveAspectRatio="none">' +
          '<polyline points="' + pts + '" fill="none" stroke="' + esc(tile.color) + '" stroke-width="2"/></svg></div>';
      }
    }
  }

  /* ---------- Журнал пакетов и разбор кадра ---------- */

  function updateLogPanel(logHtml) {
    var panel = document.getElementById('log-panel');
    if (panel && typeof logHtml === 'string') panel.innerHTML = logHtml;
  }

  function updateImagesLegend(images) {
    var table = document.getElementById('images-legend');
    if (!table || !images) return;
    table.innerHTML = images.map(function (img) {
      var badge = img.complete
        ? '<span class="badge" style="background:#73bf69;">СОБРАНО</span>'
        : '<span class="badge" style="background:#ffcb57;">' + esc(img.percent) + '%</span>';
      return '<tr><td>№' + esc(img.image_id) + '</td><td>' + esc(img.received) + '/' + esc(img.total) +
        ' фрагм.</td><td>' + esc(img.packets) + ' пак.</td><td>' + badge + '</td>' +
        '<td style="color:var(--text-dim);">' + (img.missing && img.missing.length ? 'не хватает №: ' + esc(img.missing.join(', ')) : '') + '</td></tr>';
    }).join('');
  }

  function updateFramePanels(data) {
    var sel = data.selected;
    var title = document.getElementById('frame-title');
    if (title) {
      title.textContent = sel
        ? 'Разбор кадра №' + sel.record_id + ' (' + sel.packet_type + ', ' + (sel.time || '') + ' UTC)'
        : 'Разбор кадра';
    }

    var area = document.getElementById('hexdump-area');
    if (area) {
      var hd = data.hexdump;
      if (!hd || !hd.bytes || !hd.bytes.length) {
        area.innerHTML = '<div class="empty">Пакет не выбран</div>';
      } else {
        var fields = hd.fields || [];
        var html = '<div class="byte-dump">';
        for (var i = 0; i < hd.bytes.length; i++) {
          if (i % 16 === 0) html += '<div><span class="offset-label">' + ('0' + i.toString(16).toUpperCase()).slice(-2) + ':</span>';
          var color = null, tip = '';
          for (var f = 0; f < fields.length; f++) {
            if (fields[f].start <= i && i < fields[f].end) {
              color = fields[f].color;
              tip = fields[f].label + ': ' + fields[f].value;
            }
          }
          if (color) {
            html += '<span class="byte" style="background:' + color + '33; color:' + color +
              '; border:1px solid ' + color + ';" title="' + esc(tip) + '">' + esc(hd.bytes[i]) + '</span>';
          } else {
            html += '<span class="byte" title="' + esc(tip) + '">' + esc(hd.bytes[i]) + '</span>';
          }
          if (i % 16 === 15 || i === hd.bytes.length - 1) html += '</div>';
        }
        html += '</div><table class="legend-table">';
        fields.forEach(function (field) {
          html += '<tr><td class="off">[' + esc(field.offset) + ']</td>' +
            '<td><span class="swatch" style="background:' + esc(field.color) + ';"></span></td>' +
            '<td>' + esc(field.label) + '</td><td><b>' + esc(field.value) + '</b></td></tr>';
        });
        html += '</table>';
        area.innerHTML = html;
      }
    }

    var fieldsTable = document.getElementById('selected-fields');
    if (fieldsTable) {
      if (!sel || !sel.has_raw_hex) {
        var wrap = fieldsTable.parentElement;
        if (wrap) wrap.style.display = 'none';
      } else {
        var container = fieldsTable.parentElement;
        if (container) container.style.display = '';
        var rows = [
          ['Адрес получателя', '<b>' + esc(sel.destination) + '</b> (адрес подстанций 0x' + hexByte(sel.destination_ssid) + ')'],
          ['Позывной спутника', '<b>' + esc(sel.source) + '</b> (адрес подстанций 0x' + hexByte(sel.source_ssid) + ')'],
          ['Управление / протокол', '0x' + hexByte(sel.control) + ' / 0x' + hexByte(sel.pid)]
        ];
        if (sel.dataset_id !== null && sel.dataset_id !== undefined) {
          rows.push(['Набор данных', '№' + esc(sel.dataset_id) + ', пакет ' + esc(sel.packet_num) + ' из ' + esc(sel.packet_total)]);
        }
        if (sel.image_id !== null && sel.image_id !== undefined) {
          rows.push(['Изображение', '№' + esc(sel.image_id) + ', фрагмент ' + esc((sel.fragment_num || 0) + 1) + ' из ' + esc(sel.fragment_total)]);
        }
        fieldsTable.innerHTML = rows.map(function (r) {
          return '<tr><td class="off">' + r[0] + '</td><td>' + r[1] + '</td></tr>';
        }).join('');
      }
    }
  }

  function hexByte(value) {
    return (typeof value === 'number' ? value : parseInt(value, 16) || 0).toString(16).toUpperCase().padStart(2, '0');
  }

  /* ---------- Автообновление через JSON-API ---------- */

  var busy = false;

  async function refreshUI() {
    if (busy || document.hidden || !window.Plotly) return;
    busy = true;
    try {
      const params = new URLSearchParams(window.location.search);
      const query = new URLSearchParams({
        minutes: params.get('minutes') || '0',
        type: params.get('type') || '',
      });
      if (selectedPacket !== null && selectedPacket !== undefined) query.set('packet', selectedPacket);
      const resp = await fetch('/api/dashboard?' + query.toString(), { headers: { Accept: 'application/json' } });
      if (!resp.ok) return;
      const data = await resp.json();
      // Только точечные замены DOM — контейнеры графиков не удаляются,
      // поэтому Plotly-график физически не может исчезнуть со страницы.
      updateTiles(data);
      renderCharts(data.charts);
      updateLogPanel(data.log_html);
      updateImagesLegend(data.images);
      updateFramePanels(data);
    } catch (e) {
      /* сеть недоступна — попробуем на следующем тике */
    } finally {
      busy = false;
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    // Первоначальная отрисовка графиков из серверного состояния (SSR + один источник данных).
    if (window.Plotly && state.charts) {
      renderCharts(state.charts);
    }
    // Выбор пакета в журнале: без перезагрузки страницы — тот же /api/dashboard.
    document.addEventListener('click', function (event) {
      var link = event.target.closest ? event.target.closest('.packet-link') : null;
      if (!link || !window.Plotly) return;
      event.preventDefault();
      selectedPacket = link.getAttribute('data-packet');
      history.replaceState(null, '', link.getAttribute('href'));
      refreshUI();
    });
    setInterval(refreshUI, refreshSeconds * 1000);
  });
})();
