/* dashboard_cards.js — Real-time stat card poller.
 *
 * Reads the poll endpoint URL from a data-url attribute on #dashboard-poll-meta
 * so no inline script (and no CSP 'unsafe-inline') is required.
 */
(function () {
  'use strict';

  var meta = document.getElementById('dashboard-poll-meta');
  if (!meta) { return; }
  var POLL_URL = meta.getAttribute('data-url');
  if (!POLL_URL) { return; }

  var INTERVAL = 10000; // 10 seconds

  function fmt(n) {
    return Number(n).toLocaleString();
  }

  function set(id, text) {
    var el = document.getElementById(id);
    if (el) { el.textContent = text; }
  }

  function updateCards(d) {
    var map = {
      'card-personnel-total': 'total_personnel', 'card-personnel-officers': 'officers_count',
      'card-personnel-enlisted': 'enlisted_count', 'card-personnel-inactive': 'inactive_personnel',
      'card-firearms-total': 'total_firearms',
      'card-firearms-pistol-total': 'total_pistols', 'card-firearms-pistol-avail': 'pistols_available',
      'card-firearms-pistol-issued': 'pistols_issued', 'card-firearms-pistol-other': 'pistols_other',
      'card-firearms-rifle-total': 'total_rifles', 'card-firearms-rifle-avail': 'rifles_available',
      'card-firearms-rifle-issued': 'rifles_issued', 'card-firearms-rifle-other': 'rifles_other',
      'card-issued-total': 'total_issued', 'card-issued-pistol': 'pistols_issued',
      'card-issued-rifle': 'rifles_issued', 'card-issued-tr': 'issued_TR', 'card-issued-par': 'issued_PAR',
      'card-txn-total': 'total_transactions_today', 'card-txn-withdrawals': 'withdrawals_today',
      'card-txn-returns': 'returns_today', 'card-txn-fw': 'firearms_withdrawn_today',
      'card-txn-fr': 'firearms_returned_today'
    };
    Object.keys(map).forEach(function (id) {
      if (d[map[id]] !== undefined) { set(id, fmt(d[map[id]] || 0)); }
    });
  }

  function poll() {
    fetch(POLL_URL, { credentials: 'same-origin' })
      .then(function (r) { if (r.ok) { return r.json(); } })
      .then(function (data) { if (data) { updateCards(data); } })
      .catch(function () {});
  }

  poll();
  setInterval(poll, INTERVAL);
}());
