/* dashboard_tables.js — live refresh of the four analytics tables.
 * Polls /dashboard/tables-json/ every 30 s and rewrites each table body/footer
 * using the SAME columns the template renders (kept in COLS below).
 */
(function () {
  'use strict';
  var meta = document.getElementById('dashboard-tables-poll-meta');
  if (!meta) { return; }
  var POLL_URL = meta.getAttribute('data-url');
  if (!POLL_URL) { return; }

  var COLS = {
    inventory: [['possessed',''],['on_stock','ok'],['issued','is'],['issued_par','is'],['issued_tr','is'],
                ['serviceable','ok'],['unserviceable','warn'],['lost','bad'],['tampered','bad']],
    ammo:      [['basic_load',''],['on_hand','ok'],['issued','is'],['issued_par','is'],['issued_tr','is'],
                ['serviceable','ok'],['unserviceable','warn'],['lost','bad']],
    magazine:  [['possessed',''],['on_stock','ok'],['issued','is'],['issued_par','is'],['issued_tr','is']],
    accessory: [['possessed',''],['on_stock','ok'],['issued','is'],['issued_par','is'],['issued_tr','is']]
  };

  function fmt(n) { return Number(n || 0).toLocaleString(); }
  function esc(s) { var d = document.createElement('div'); d.textContent = String(s == null ? '' : s); return d.innerHTML; }
  function cls(kind, v) { return 'n ' + kind + (Number(v) ? ' nz' : ' zero'); }

  function render(key, data) {
    var body = document.getElementById('tbl-' + key + '-body');
    var foot = document.getElementById('tbl-' + key + '-foot');
    if (!body || !foot || !data) { return; }
    var cols = COLS[key];
    body.innerHTML = (data.rows || []).map(function (r) {
      return '<tr><td class="nom"><a href="' + esc(r.list_url) + '" class="nom-link" title="' + esc(r.nomenclature) + '">'
        + esc(r.nomenclature) + '</a></td>'
        + cols.map(function (c) { return '<td class="' + cls(c[1], r[c[0]]) + '">' + fmt(r[c[0]]) + '</td>'; }).join('')
        + '</tr>';
    }).join('');
    var t = data.totals || {};
    foot.innerHTML = '<tr><td class="nom">Sub-total</td>'
      + cols.map(function (c) { return '<td class="n">' + fmt(t[c[0]]) + '</td>'; }).join('') + '</tr>';
  }

  // Style the server-rendered cells the same way (dim zeros, highlight non-zero).
  function decorate() {
    Object.keys(COLS).forEach(function (key) {
      var body = document.getElementById('tbl-' + key + '-body');
      if (!body) { return; }
      Array.prototype.forEach.call(body.rows, function (tr) {
        COLS[key].forEach(function (c, i) {
          var td = tr.cells[i + 1]; if (!td) { return; }
          var v = Number(td.textContent.replace(/[^0-9.-]/g, ''));
          td.className = cls(c[1], v);
        });
      });
    });
  }

  function poll() {
    fetch(POLL_URL, { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d) { Object.keys(COLS).forEach(function (k) { render(k, d[k]); }); } })
      .catch(function () {});
  }

  decorate();
  setInterval(poll, 30000);
}());
