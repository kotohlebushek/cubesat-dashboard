/* CubeSat XXV Dashboard — live-обновление UI без перезагрузки страницы.
 *
 * Каждые N секунд делаем fetch /panels.html и подменяем только панельный
 * контент (#panels): Stat/Gauge/Timeseries/BarGauge/Table/Hexdump
 * перерисовываются, Plotly-графики переинициализируются из newPlot-скриптов
 * в полученном HTML, Grafana-iframe перезагружаются точечно (без мигания).
 * Форма приёма кадра и панель фильтров — статичны и не затрагиваются.
 */
(function () {
  'use strict';

  const config = window.DASHBOARD_CONFIG || {};
  let refreshSeconds = Number(config.refreshSeconds) || 0;
  let minutes = Number(config.minutes) || 0;
  let packetType = config.packetType || '';
  let selectedPacket = config.selectedPacket === undefined ? '' : String(config.selectedPacket);

  const statusDot = document.getElementById('refresh-status');
  let timerId = null;
  let refreshing = false;

  function panelsParams(packetOverride) {
    const params = new URLSearchParams();
    if (minutes) params.set('minutes', minutes);
    if (packetType) params.set('type', packetType);
    const packet = packetOverride !== undefined ? packetOverride : selectedPacket;
    if (packet) params.set('packet', packet);
    return params.toString();
  }

  function setStatus(state, text) {
    if (!statusDot) return;
    statusDot.className = 'refresh-status ' + state;
    statusDot.textContent = text || '●';
    statusDot.title = {
      ok: 'UI обновлён: ' + new Date().toLocaleTimeString(),
      loading: 'Обновление UI…',
      error: 'Ошибка обновления UI — повтор через несколько секунд',
      off: 'Автообновление выключено',
    }[state] || '';
  }

  /* Перерендер Plotly-графиков из свежего HTML панелей.
   * replaceWith() вставляет <script> как «already started» — они не исполнятся,
   * поэтому каждый newPlot-скрипт копируем в новый элемент, чтобы он выполнился. */
  function redrawPlots(container) {
    if (typeof Plotly === 'undefined') return;
    container.querySelectorAll('div.js-plotly-plot').forEach(function (div) {
      try { Plotly.purge(div); } catch (e) { /* noop */ }
    });
    const scripts = Array.prototype.slice.call(container.querySelectorAll('script'));
    scripts.forEach(function (script) {
      const text = script.textContent || '';
      if (text.indexOf('Plotly.newPlot') === -1) return;
      const fresh = document.createElement('script');
      fresh.text = text;
      script.parentNode.replaceChild(fresh, script);
    });
  }

  /* Grafana-iframe перезагружаем точечно: если src не изменился — не трогаем
   * (иначе мигание), если изменился (сменили интервал/фильтр) — обновляем src. */
  function reloadGrafanaIframes(newPanelsEl, oldPanelsEl) {
    if (!oldPanelsEl) return;
    const oldFrames = {};
    oldPanelsEl.querySelectorAll('.grafana-panel iframe').forEach(function (frame, index) {
      oldFrames[index] = frame.getAttribute('src');
    });
    newPanelsEl.querySelectorAll('.grafana-panel iframe').forEach(function (frame, index) {
      const wanted = frame.getAttribute('src');
      if (oldFrames[index] !== undefined && oldFrames[index] !== wanted) {
        frame.setAttribute('src', wanted); // браузер перезагрузит только этот iframe
      }
    });
  }

  async function refreshUI(options) {
    options = options || {};
    if (refreshing && !options.force) return;
    refreshing = true;
    setStatus('loading');
    try {
      const response = await fetch('/panels.html?' + panelsParams(options.packet), {
        headers: { 'Accept': 'text/html' },
        cache: 'no-store',
      });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const html = await response.text();
      const doc = new DOMParser().parseFromString(html, 'text/html');
      const freshPanels = doc.getElementById('panels');
      const currentPanels = document.getElementById('panels');
      if (!freshPanels || !currentPanels) throw new Error('Разметка панелей не найдена');

      // Точечно синхронизируем заголовок «последний приём» в шапке.
      const subtitle = document.querySelector('header.topbar .subtitle');
      const freshSubtitle = freshPanels.querySelector('[data-subtitle]');
      if (subtitle && freshSubtitle) subtitle.innerHTML = freshSubtitle.innerHTML;

      const scrollY = window.scrollY;
      const previousPanels = currentPanels.cloneNode(true); // для сравнения src у iframe
      currentPanels.replaceWith(document.importNode(freshPanels, true));
      const livePanels = document.getElementById('panels');
      reloadGrafanaIframes(livePanels, previousPanels);
      window.scrollTo(0, scrollY);

      redrawPlots(livePanels);

      if (options.packet !== undefined) selectedPacket = String(options.packet);
      setStatus('ok');
    } catch (error) {
      console.error('Dashboard refresh failed:', error);
      setStatus('error');
    } finally {
      refreshing = false;
    }
  }

  function restartTimer() {
    if (timerId) clearInterval(timerId);
    timerId = null;
    if (refreshSeconds > 0) {
      timerId = setInterval(refreshUI, refreshSeconds * 1000);
      setStatus('ok');
    } else {
      setStatus('off');
    }
  }

  /* ── Фильтры (интервал / тип пакета): меняем параметры и обновляем UI,
        страницу не перезагружаем. ── */
  const filters = document.getElementById('filters');
  if (filters) {
    filters.addEventListener('submit', function (event) {
      event.preventDefault();
      const data = new FormData(filters);
      minutes = Number(data.get('minutes')) || 0;
      packetType = data.get('type') || '';
      selectedPacket = '';
      const url = new URL(window.location.href);
      url.search = '?' + panelsParams('');
      history.replaceState(null, '', url);
      refreshUI({ force: true });
    });
  }

  /* ── Выбор пакета для hexdump: клик по ссылке в таблице без перезагрузки. ── */
  document.addEventListener('click', function (event) {
    const link = event.target.closest('a[data-packet]');
    if (!link) return;
    event.preventDefault();
    const packetId = link.getAttribute('data-packet');
    const url = new URL(window.location.href);
    url.search = '?' + panelsParams(packetId);
    history.replaceState(null, '', url);
    refreshUI({ force: true, packet: packetId });
  });

  /* ── Интервал автообновления. ── */
  const refreshSelect = document.getElementById('refresh-interval');
  if (refreshSelect) {
    refreshSelect.addEventListener('change', function () {
      refreshSeconds = Number(refreshSelect.value) || 0;
      restartTimer();
    });
  }

  /* ── Приём кадра: POST /ingest через fetch, затем обновление UI. ── */
  const ingestForm = document.getElementById('ingest-form');
  if (ingestForm) {
    ingestForm.addEventListener('submit', async function (event) {
      event.preventDefault();
      const button = ingestForm.querySelector('button[type=submit]');
      const original = button.textContent;
      button.disabled = true;
      button.textContent = 'Декодирую…';
      try {
        const response = await fetch('/ingest', {
          method: 'POST',
          body: new FormData(ingestForm),
          redirect: 'follow',
        });
        if (response.redirected && /[?&]error=/.test(response.url)) {
          alert('Ошибка приёма кадра:\n' + decodeURIComponent(response.url.split('error=')[1] || 'неизвестно'));
        } else {
          ingestForm.reset();
          await refreshUI({ force: true });
        }
      } catch (error) {
        console.error('Ingest failed:', error);
        alert('Не удалось принять кадр: ' + error.message);
      } finally {
        button.disabled = false;
        button.textContent = original;
      }
    });
  }

  restartTimer();
})();
