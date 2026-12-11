const feedStatusNode = document.getElementById('feed-status');
const activityNode = document.getElementById('activity-bubble');
const pauseNode = document.getElementById('pause');
const muteNode = document.getElementById('mute');
const MARKETS = {
  KRAKEN: {
    coin: 'BTC', title: 'BTC · Kraken spot', decimals: 2,
    alertsNode: document.getElementById('alerts-kraken'),
    emptyNode: document.getElementById('empty-kraken'),
    statusNode: document.getElementById('kraken-status')
  },
  HYPERLIQUID: {
    coin: 'HYPE', title: 'HYPE · Hyperliquid perp', decimals: 0,
    alertsNode: document.getElementById('alerts-hyperliquid'),
    emptyNode: document.getElementById('empty-hyperliquid'),
    statusNode: document.getElementById('hyperliquid-status')
  }
};
let snapshot = { alerts: [], venues: [], muted: false };
let socket;
let paused = false;
let initialized = false;
let freshIds = new Set();
const knownIds = new Set();
let activityTimeout;
const headerTimeouts = {};

function setLastActive(alert) {
  const direction = ['positive', 'negative'].includes(alert.direction) ? alert.direction : 'neutral';
  for (const market of Object.values(MARKETS)) {
    market.statusNode.closest('.tape-column').classList.remove('last-active', 'positive', 'negative', 'neutral');
  }
  MARKETS[alert.venue].statusNode.closest('.tape-column').classList.add('last-active', direction);
}

function showActivity(alert) {
  const direction = ['positive', 'negative'].includes(alert.direction) ? alert.direction : 'neutral';
  setLastActive(alert);
  clearTimeout(activityTimeout);
  activityNode.textContent = alert.venue === 'KRAKEN' ? 'B' : 'H';
  activityNode.className = `activity-bubble ${direction}`;
  void activityNode.offsetWidth;
  activityNode.classList.add('visible');
  activityTimeout = setTimeout(() => activityNode.classList.remove('visible'), 1800);

  const header = MARKETS[alert.venue].statusNode.parentElement;
  clearTimeout(headerTimeouts[alert.venue]);
  header.classList.remove('active', 'positive', 'negative', 'neutral');
  header.classList.add('active', direction);
  headerTimeouts[alert.venue] = setTimeout(() => {
    header.classList.remove('active', 'positive', 'negative', 'neutral');
  }, 1800);
}

function timeLabel(milliseconds) {
  return new Date(milliseconds).toLocaleTimeString('es-ES', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function amountLabel(value, market) {
  return market.decimals === 0 ? String(Math.round(value)) : value.toFixed(market.decimals);
}

function renderStatus() {
  const connected = socket && socket.readyState === WebSocket.OPEN;
  feedStatusNode.className = `feed-status ${connected ? 'live' : 'offline'}`;
  feedStatusNode.title = connected
    ? snapshot.venues.map(venue => `${MARKETS[venue.id].title}: ${venue.status}${venue.ready ? '' : ' · calentando'}`).join('\n')
    : 'Reconectando';
  for (const [venueId, market] of Object.entries(MARKETS)) {
    const venue = snapshot.venues.find(item => item.id === venueId);
    const live = connected && venue && venue.status === 'EN VIVO';
    market.statusNode.className = `venue-status ${live ? 'live' : 'offline'}`;
    market.statusNode.title = venue ? `${venue.status}${venue.ready ? '' : ' · calentando'}` : 'Conectando';
  }
  muteNode.textContent = snapshot.muted ? 'OFF' : 'ON';
  muteNode.title = snapshot.muted ? 'Activar sonido' : 'Silenciar';
  muteNode.setAttribute('aria-label', muteNode.title);
  muteNode.classList.toggle('active', snapshot.muted);
}

function alertKey(alert) {
  return `${alert.id}:${alert.revision || 0}`;
}

function renderAlerts() {
  if (paused) return;
  for (const [venueId, market] of Object.entries(MARKETS)) {
    const alerts = snapshot.alerts.filter(alert => alert.venue === venueId);
    market.emptyNode.style.display = alerts.length ? 'none' : 'block';
    market.alertsNode.replaceChildren(...alerts.map(alert => {
      const direction = ['positive', 'negative'].includes(alert.direction) ? alert.direction : 'neutral';
      const row = document.createElement('div');
      row.className = `alert-row ${direction}${freshIds.has(alertKey(alert)) ? ' fresh' : ''}`;
      const dominance = Math.round(alert.dominance * 100);
      row.title = `${timeLabel(alert.time)} · Delta ${alert.delta >= 0 ? '+' : ''}${amountLabel(alert.delta, market)} ${market.coin} (${dominance >= 0 ? '+' : ''}${dominance}%)`;
      row.innerHTML = [
        `<span class="relative">${alert.rvol.toFixed(2)}x</span>`,
        `<span class="coin">${amountLabel(alert.volume, market)} ${market.coin}</span>`
      ].join('');
      return row;
    }));
  }
  freshIds.clear();
}

function render() {
  renderStatus();
  renderAlerts();
}

function connect() {
  socket = new WebSocket(`ws://${location.host}/ws`);
  socket.onopen = renderStatus;
  socket.onmessage = event => {
    snapshot = JSON.parse(event.data);
    freshIds = new Set();
    const newAlerts = [];
    for (const alert of snapshot.alerts) {
      const key = alertKey(alert);
      if (initialized && !knownIds.has(key)) {
        freshIds.add(key);
        newAlerts.push(alert);
      }
      knownIds.add(key);
    }
    if (!initialized && snapshot.alerts.length) setLastActive(snapshot.alerts[0]);
    initialized = true;
    render();
    if (newAlerts.length) {
      showActivity(newAlerts.reduce((latest, alert) => alert.time > latest.time ? alert : latest));
    }
  };
  socket.onclose = () => {
    renderStatus();
    setTimeout(connect, 2000);
  };
}

pauseNode.addEventListener('click', () => {
  paused = !paused;
  pauseNode.textContent = paused ? '>' : 'II';
  pauseNode.title = paused ? 'Reanudar vista' : 'Pausar vista';
  pauseNode.setAttribute('aria-label', pauseNode.title);
  pauseNode.classList.toggle('active', paused);
  if (!paused) renderAlerts();
});
muteNode.addEventListener('click', () => {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({ type: 'config', muted: !snapshot.muted }));
  }
});
connect();
