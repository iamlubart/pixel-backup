/* Pixel Backup — переклад інтерфейсу.
   Сторінки написані українською; цей скрипт замінює українські фрагменти тексту на обрану мову
   (словник — /assets/i18n.json), зокрема й ті, що сторінка дописує пізніше (MutationObserver).
   Мову обирають у футері; вона зберігається в налаштуваннях програми (POST /api/lang). */
(function () {
  var SUP = ['uk', 'en', 'pl', 'de', 'es', 'fr', 'pt', 'it'];
  function pick() {
    var l = window.PB_LANG || '';
    if (SUP.indexOf(l) >= 0) return l;
    var n = (navigator.language || 'en').slice(0, 2).toLowerCase();
    return SUP.indexOf(n) >= 0 ? n : 'en';
  }
  var L = pick(), MAP = null, RE = null, LANGS = null;
  window.PB_L = L;
  document.documentElement.lang = L;
  var CYR = /[А-Яа-яІіЇїЄєҐґ]/;
  var seen = new WeakMap();

  function tr(s) {
    if (!RE || !s || !CYR.test(s)) return s;
    return s.replace(RE, function (m, pre, key) { var v = MAP[key]; return pre + (v == null ? key : v); });
  }
  function walk(n) {
    if (n.nodeType === 3) {
      if (seen.get(n) === n.data) return;
      if (n.parentElement && n.parentElement.closest('[translate="no"]')) return;
      var t = tr(n.data); if (t !== n.data) n.data = t;
      seen.set(n, n.data);
    } else if (n.nodeType === 1) {
      if (n.tagName === 'SCRIPT' || n.tagName === 'STYLE' || n.closest('[translate="no"]')) return;
      ['title', 'placeholder', 'aria-label'].forEach(function (a) {
        var v = n.getAttribute(a); if (v) { var t = tr(v); if (t !== v) n.setAttribute(a, t); }
      });
      for (var c = n.firstChild; c; c = c.nextSibling) walk(c);
    }
  }
  function translateAll() { walk(document.documentElement); if (document.title) document.title = tr(document.title); }

  function picker() {
    var box = document.querySelector('.pbfoot .links');
    if (!box || !LANGS || document.getElementById('pbLang')) return;
    var s = document.createElement('select');
    s.id = 'pbLang'; s.title = 'Language';
    s.style.cssText = 'font:inherit;font-size:12px;font-weight:600;color:var(--ink2);background:transparent;border:1px solid var(--line);border-radius:99px;padding:4px 10px;cursor:pointer';
    SUP.forEach(function (k) { var o = document.createElement('option'); o.value = k; o.textContent = LANGS[k]; if (k === L) o.selected = true; s.appendChild(o); });
    s.onchange = function () {
      fetch('/api/lang', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ lang: s.value }) })
        .then(function () { tellApp(s.value); location.reload(); });
    };
    box.insertBefore(s, box.firstChild);
  }
  function tellApp(l) {
    try { window.webkit.messageHandlers.pb.postMessage('lang:' + l); } catch (e) { /* не у вікні програми */ }
  }

  var reveal = function () { document.documentElement.classList.remove('pb-i18n'); };
  if (L !== 'uk') {
    var st = document.createElement('style'); st.textContent = 'html.pb-i18n body{visibility:hidden}';
    document.head.appendChild(st);
    document.documentElement.classList.add('pb-i18n');
    setTimeout(reveal, 1500);   // словник не завантажився — показуємо як є
  }
  fetch('/assets/i18n.json').then(function (r) { return r.json(); }).then(function (d) {
    LANGS = d.langs;
    if (L !== 'uk') {
      MAP = d.tr[L] || {};
      var keys = Object.keys(MAP).sort(function (a, b) { return b.length - a.length; });
      var esc = function (k) { return k.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); };
      // фрагмент замінюється лише цілим: до і після нього — не літера
      RE = new RegExp('(^|[^\\p{L}])(' + keys.map(esc).join('|') + ')(?![\\p{L}])', 'gu');
    }
    var go = function () {
      if (RE) {
        translateAll();
        new MutationObserver(function (ms) {
          ms.forEach(function (m) {
            if (m.type === 'characterData') walk(m.target);
            else if (m.type === 'attributes') walk(m.target);
            else m.addedNodes.forEach(walk);
          });
        }).observe(document.documentElement, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['title', 'placeholder', 'aria-label'] });
      }
      picker(); reveal(); tellApp(L);
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go); else go();
  }).catch(reveal);
})();
