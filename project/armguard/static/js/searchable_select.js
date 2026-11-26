/* searchable_select.js — type-to-search for the Personnel, Pistol and Rifle pickers
 * on the New Transaction form.
 *
 * The original <select> stays in the page (hidden) and remains the real form field,
 * so every existing behaviour (status banners, auto-fill, QR scan, validation) keeps
 * working: picking a result sets select.value and fires a normal 'change' event, and
 * any code that changes the select is reflected back in the search box.
 *
 * Search matches every word you type anywhere in the option text — e.g. name, rank,
 * AFSN or Personnel ID for personnel; model, serial or item number for firearms.
 */
(function () {
  'use strict';

  var CSS = ''
    + '.ss-wrap{position:relative;width:100%}'
    + '.ss-input{width:100%;box-sizing:border-box;padding:.5rem 2rem .5rem .75rem;border-radius:.4rem;'
    + 'border:1px solid var(--border,#475569);background:var(--input-bg,var(--card,#0f172a));color:var(--text,#e2e8f0);font-size:.88rem}'
    + '.ss-input:focus{outline:none;border-color:#3b82f6;box-shadow:0 0 0 2px rgba(59,130,246,.25)}'
    + '.ss-clear{position:absolute;right:.45rem;top:50%;transform:translateY(-50%);background:none;border:0;'
    + 'color:var(--muted,#94a3b8);font-size:1rem;cursor:pointer;padding:.1rem .3rem;line-height:1}'
    + '.ss-list{position:absolute;z-index:1200;left:0;right:0;top:calc(100% + 2px);max-height:280px;overflow-y:auto;'
    + 'background:var(--card,#1e293b);border:1px solid var(--border,#475569);border-radius:.4rem;'
    + 'box-shadow:0 10px 28px rgba(0,0,0,.45);display:none}'
    + '.ss-list.open{display:block}'
    + '.ss-opt{padding:.42rem .75rem;cursor:pointer;font-size:.84rem;color:var(--text,#e2e8f0);border-bottom:1px solid rgba(255,255,255,.04)}'
    + '.ss-opt:hover,.ss-opt.active{background:rgba(59,130,246,.18)}'
    + '.ss-opt.sel{font-weight:700}'
    + '.ss-opt mark{background:rgba(250,204,21,.35);color:inherit;border-radius:2px;padding:0 1px}'
    + '.ss-empty{padding:.6rem .75rem;font-size:.8rem;color:var(--muted,#94a3b8)}'
    + '.ss-count{padding:.3rem .75rem;font-size:.7rem;color:var(--muted,#94a3b8);border-bottom:1px solid var(--border,#475569)}'
    + '.ss-hidden-select{position:absolute!important;opacity:0!important;pointer-events:none!important;height:0!important;width:0!important;}';

  function injectCss() {
    if (document.getElementById('ss-css')) { return; }
    var st = document.createElement('style');
    st.id = 'ss-css';
    st.textContent = CSS;
    document.head.appendChild(st);
  }

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function highlight(text, words) {
    var out = esc(text);
    words.forEach(function (w) {
      if (!w) { return; }
      var re = new RegExp('(' + esc(w).replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + ')', 'ig');
      out = out.replace(re, '<mark>$1</mark>');
    });
    return out;
  }

  function enhance(select, placeholder) {
    if (!select || select.dataset.ssDone) { return; }
    select.dataset.ssDone = '1';

    var wrap = document.createElement('div');
    wrap.className = 'ss-wrap';
    var input = document.createElement('input');
    input.type = 'text';
    input.className = 'ss-input';
    input.placeholder = placeholder;
    input.autocomplete = 'off';
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-expanded', 'false');
    var clear = document.createElement('button');
    clear.type = 'button';
    clear.className = 'ss-clear';
    clear.title = 'Clear';
    clear.innerHTML = '&times;';
    var list = document.createElement('div');
    list.className = 'ss-list';
    list.setAttribute('role', 'listbox');

    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(input);
    wrap.appendChild(clear);
    wrap.appendChild(list);
    wrap.appendChild(select);
    select.classList.add('ss-hidden-select');
    select.tabIndex = -1;

    var matches = [];
    var active = -1;

    function options() {
      return Array.prototype.filter.call(select.options, function (o) { return o.value !== ''; });
    }

    function selectedText() {
      var o = select.options[select.selectedIndex];
      return (o && o.value) ? o.text.trim() : '';
    }

    function syncFromSelect() {
      if (document.activeElement !== input) { input.value = selectedText(); }
      clear.style.display = select.value ? '' : 'none';
    }

    function render() {
      var words = input.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
      // When the box just shows the current selection, list everything.
      if (input.value.trim() === selectedText()) { words = []; }
      matches = options().filter(function (o) {
        var t = o.text.toLowerCase();
        return words.every(function (w) { return t.indexOf(w) !== -1; });
      });
      var html = '<div class="ss-count">' + matches.length + ' of ' + options().length + ' — type to search</div>';
      if (!matches.length) {
        html += '<div class="ss-empty">No match for “' + esc(input.value.trim()) + '”.</div>';
      } else {
        matches.slice(0, 200).forEach(function (o, i) {
          html += '<div class="ss-opt' + (o.value === select.value ? ' sel' : '') + (i === active ? ' active' : '')
            + '" role="option" data-i="' + i + '">' + highlight(o.text.trim(), words) + '</div>';
        });
        if (matches.length > 200) {
          html += '<div class="ss-empty">' + (matches.length - 200) + ' more — keep typing to narrow down.</div>';
        }
      }
      list.innerHTML = html;
    }

    function open() {
      active = -1;
      render();
      list.classList.add('open');
      input.setAttribute('aria-expanded', 'true');
    }

    function close() {
      list.classList.remove('open');
      input.setAttribute('aria-expanded', 'false');
      input.value = selectedText();
    }

    function choose(opt) {
      var changed = select.value !== (opt ? opt.value : '');
      select.value = opt ? opt.value : '';
      input.value = selectedText();
      list.classList.remove('open');
      clear.style.display = select.value ? '' : 'none';
      if (changed) { select.dispatchEvent(new Event('change', { bubbles: true })); }
    }

    input.addEventListener('focus', function () { input.select(); open(); });
    input.addEventListener('input', function () { active = matches.length ? 0 : -1; render(); list.classList.add('open'); active = 0; render(); });
    input.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowDown') { e.preventDefault(); if (!list.classList.contains('open')) { open(); } active = Math.min(active + 1, Math.min(matches.length, 200) - 1); render(); scrollActive(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); active = Math.max(active - 1, 0); render(); scrollActive(); }
      else if (e.key === 'Enter') {
        if (list.classList.contains('open')) {
          e.preventDefault();  // never submit the form from the search box
          if (matches[active] || matches.length === 1) { choose(matches[active] || matches[0]); }
        }
      } else if (e.key === 'Escape') { close(); input.blur(); }
      else if (e.key === 'Tab') { if (matches.length === 1 && input.value.trim() !== selectedText()) { choose(matches[0]); } close(); }
    });
    function scrollActive() {
      var el = list.querySelector('.ss-opt.active');
      if (el) { el.scrollIntoView({ block: 'nearest' }); }
    }
    list.addEventListener('mousedown', function (e) {
      var el = e.target.closest('.ss-opt');
      if (el) { e.preventDefault(); choose(matches[+el.dataset.i]); }
    });
    input.addEventListener('blur', function () { setTimeout(close, 120); });
    clear.addEventListener('click', function () { choose(null); input.focus(); });

    // Keep the search box in step with any code that changes the select
    // (QR scan, auto-select of issued firearms on Return, purpose rules, form reset).
    select.addEventListener('change', syncFromSelect);
    var _desc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
    if (_desc && _desc.set) {
      Object.defineProperty(select, 'value', {
        configurable: true,
        get: function () { return _desc.get.call(this); },
        set: function (v) { _desc.set.call(this, v); syncFromSelect(); }
      });
    }
    // If the hidden select is shown/hidden by purpose rules, follow its column.
    syncFromSelect();
  }

  function init() {
    injectCss();
    enhance(document.querySelector('#txn-form [name="personnel"]'), 'Search personnel — name, rank, AFSN or ID…');
    enhance(document.querySelector('#txn-form [name="pistol"]'), 'Search pistol — model, serial or number…');
    enhance(document.querySelector('#txn-form [name="rifle"]'), 'Search rifle — model, serial or number…');
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
}());
