/* Фіксована розкладка: одна «квадратна» версія сторінки розміром W×H.
   Вікно менше — сторінка пропорційно зменшується (як картинка), більше — стоїть по центру.
   Правила @media за шириною/висотою вікна вимикаються: вони обчислюються один раз для розміру W×H. */
(function () {
  if (location.pathname.indexOf('/mini') === 0 || document.querySelector('meta[name=pb-mobile]')) return;   // міні-вікно і мобільна версія мають власну розкладку   // міні-вікно має власну розкладку
  var W = 1120, H = 900;
  var root = document.documentElement;
  // кожна сторінка вміщається у вікно цілком і заповнює його; прокручуються лише списки всередині карток
  var page = location.pathname.replace(/\/+$/, '') || '/';
  root.classList.add('pbfix', 'pbfull', page === '/files' ? 'pb-files' : page === '/setup' ? 'pb-setup' : 'pb-progress');

  function match(text) {
    if (!/(width|height)/.test(text)) return null;          // prefers-color-scheme тощо — не чіпаємо
    return text.split(',').some(function (part) {
      return part.split(/\band\b/).every(function (c) {
        var m = c.match(/(min|max)-(width|height)\s*:\s*([\d.]+)px/);
        if (!m) return true;
        var v = m[2] === 'width' ? W : H, n = +m[3];
        return m[1] === 'min' ? v >= n : v <= n;
      });
    });
  }
  function flatten(host) {
    var list = host.cssRules;
    for (var i = list.length - 1; i >= 0; i--) {
      var r = list[i];
      if (r.type !== 4) continue;                              // CSSMediaRule
      var ok = match(r.conditionText || r.media.mediaText);
      if (ok === null) { flatten(r); continue; }
      var inner = [].map.call(r.cssRules, function (x) { return x.cssText; });
      host.deleteRule(i);
      if (ok) for (var k = inner.length - 1; k >= 0; k--) { try { host.insertRule(inner[k], i); } catch (e) {} }
    }
  }
  // Шкала шрифтів macOS (HIG): основний текст 13, підписи 11–12, заголовки 15/17/22, великі числа 26
  function typeSize(px) {
    if (px <= 10) return 10; if (px <= 13) return Math.round(px);
    if (px <= 15) return 13; if (px <= 19) return 15; if (px <= 24) return 17;
    if (px <= 30) return 22; if (px <= 40) return 26; return 34;
  }
  function retype(host) {
    [].forEach.call(host.cssRules, function (r) {
      if (r.cssRules) { retype(r); return; }
      if (!r.style || !r.style.fontSize) return;
      var v = r.style.fontSize, m = v.match(/([\d.]+)px\s*\)?\s*$/);   // для clamp(...) беремо верхню межу
      if (!m) return;
      r.style.setProperty('font-size', typeSize(+m[1]) + 'px', r.style.getPropertyPriority('font-size'));
    });
  }
  function fixSheets() {
    [].forEach.call(document.styleSheets, function (s) {
      if (s.ownerNode && s.ownerNode.dataset && s.ownerNode.dataset.pbfixed) return;
      try { flatten(s); retype(s); if (s.ownerNode) s.ownerNode.dataset.pbfixed = '1'; } catch (e) {}
    });
  }
  function scale() {
    root.style.zoom = 1;
    // вікно завжди того ж співвідношення, що й сторінка: заповнюємо його повністю (і в більшу, і в меншу сторону)
    root.style.zoom = Math.min(innerWidth / W, innerHeight / H);
  }
  var css = document.createElement('style');
  css.dataset.pbfixed = '1';
  css.textContent =
    'html.pbfix body{min-width:0;overflow-x:hidden}' +
    'html.pbfix .wrap{width:' + W + 'px!important;max-width:none!important;margin:0 auto!important;' +
      'padding:16px 20px 14px!important;box-sizing:border-box}' +
    'html.pbfull .wrap{height:' + H + 'px!important;min-height:0!important;display:flex!important;flex-direction:column;overflow:hidden}' +
    'html.pbfull .wrap>.grid{flex:1 1 auto;min-height:0}' +
    'html.pbfull .wrap>.grid>.card{min-height:0;overflow:hidden}' +
    /* «Прогрес» у висоту 1000 px: превʼю займає те, що лишилось, мініатюри — один ряд, графік нижчий */
    'html.pbfull .left .pv{flex:1 1 0!important;aspect-ratio:auto!important;min-height:0!important;max-height:none!important;height:auto!important}' +
    'html.pbfull .left .pvlib{flex:none!important;contain:none!important;height:64px;min-height:0!important;overflow:hidden}' +
    'html.pbfull #chart{height:100px!important}html.pbfull .right .rs+.rs{margin-top:12px!important}' +
    'html.pbfull .tday{display:inline!important;float:right;margin-top:0!important}' +
    'html.pbfull body{overflow:hidden}' +
    /* «Файли»: як «Прогрес» — основне ліворуч (підсумок, папки, список, дати), джерела — праворуч 380 px */
    'html.pb-files .wrap{display:grid!important;grid-template-columns:minmax(0,1fr) 340px;column-gap:12px!important;' +
      'grid-template-rows:auto auto minmax(0,1fr) auto auto auto;align-items:stretch}' +
    'html.pb-files .wrap>header,html.pb-files .wrap>footer{grid-column:1/-1}' +
    'html.pb-files .wrap>header{grid-row:1}html.pb-files .wrap>footer{grid-row:6}' +
    'html.pb-files .wrap>.sum{grid-column:1;grid-row:2}' +
    'html.pb-files #dirCard{grid-column:1;grid-row:3;min-height:0;overflow:auto}' +
    'html.pb-files #fCard{grid-column:1;grid-row:4;max-height:360px;overflow:auto}' +
    'html.pb-files #dCard{grid-column:1;grid-row:5;max-height:360px;overflow:auto}' +
    'html.pb-files .srcgrid{grid-column:2;grid-row:2/6;display:flex!important;flex-direction:column;gap:12px!important;min-height:0;overflow:auto;margin-bottom:16px}' +
    'html.pb-files .srcgrid .card{margin:0!important;flex:none}' +
    'html.pb-files .srcgrid{overflow:hidden!important}' +
    'html.pb-files #iphCard{flex:1 1 0!important;min-height:0;overflow:auto}' +
    'html.pb-files #smsg{position:fixed;left:50%;bottom:16px;transform:translateX(-50%);z-index:5}' +
    /* «Налаштування»: дві колонки на всю висоту — телефон з інструкцією ліворуч, QR праворуч */
    'html.pb-setup .wrap{display:grid!important;grid-template-columns:1fr 1fr;grid-template-rows:auto auto auto 1fr auto;column-gap:14px;align-items:stretch!important}' +
    'html.pb-setup .wrap>header,html.pb-setup .wrap>footer,html.pb-setup .wrap>.thcard{grid-column:1/-1}' +
    'html.pb-setup #phCard{grid-column:1!important;grid-row:3/5;margin-bottom:14px}' +
    'html.pb-setup #fillCard{grid-column:2;grid-row:4;margin-bottom:12px}' +
    'html.pb-setup #faqCard{grid-column:2;grid-row:4;margin-bottom:14px;min-height:0;overflow:auto}' +
    'html.pb-setup #lanCard{grid-column:2;grid-row:3;margin-bottom:14px;display:flex;flex-direction:column}' +
    'html.pb-setup #lanUrl>div{flex-direction:column;align-items:flex-start!important;margin-top:12px!important}' +
    'html.pb-setup #lanUrl>div>div{width:220px!important;height:220px!important}' +
    'html.pb-setup #lanUrl svg{width:220px;height:220px}' +
    'html.pb-setup #msg{grid-column:1/-1}' +
    'html.pb-setup .wrap>footer{grid-row:5}' +
    'html.pb-setup #phCard>*+*{margin-top:12px}html.pb-setup #phHow{margin-top:20px!important}html.pb-setup #phHow ol{margin-top:10px}html.pb-setup #phHow li{margin-bottom:6px}' +
    /* єдина сітка відступів (8 pt): 16 між картками, 24 всередині, однаково на всіх вкладках */
    'html.pbfix .wrap>header{margin-bottom:12px!important}' +
    'html.pbfix .card{padding:16px 20px!important}' +
    'html.pbfix .grid{gap:12px!important}' +
    'html.pb-files .wrap>.card,html.pb-files .wrap>.sum{margin:0 0 12px!important}' +
    'html.pb-setup .wrap{column-gap:12px!important}html.pb-setup .wrap>.card{margin:0 0 12px!important}' +
    'html.pbfix .wrap>footer{margin-top:auto!important;padding-top:12px!important}' +
    /* заголовок таблиці папок лишається на місці, коли список прокручується */
    'html.pb-files #dirCard thead th{position:sticky;top:-20px;background:var(--card);z-index:1}';
  document.head.appendChild(css);
  // великі розміри (rem, em, vw, clamp) зводимо до тієї самої шкали за фактичним розміром
  function retypeLive(root) {
    root = root || document.body;
    if (!root) return;
    var all = [root].concat([].slice.call(root.getElementsByTagName('*')));
    for (var i = 0; i < all.length; i++) {
      var e = all[i];
      if (!e.dataset) continue;
      if (e.dataset.pbt) continue;
      var f = parseFloat(getComputedStyle(e).fontSize);
      if (f < 14.5) continue;
      var t = typeSize(f);
      e.dataset.pbt = '1';
      if (t < f) e.style.setProperty('font-size', t + 'px', 'important');
    }
  }
  // нові елементи (сторінка перемальовує блоки кожні 5 с) зменшуємо одразу, ще до показу —
  // раніше це робилось через 50 мс, і блок на мить ставав вищим і «стрибав»
  function retypeSoon(ms) {
    for (var i = 0; i < ms.length; i++) {
      var n = ms[i].addedNodes;
      for (var j = 0; j < n.length; j++) if (n[j].nodeType === 1) retypeLive(n[j]);
    }
  }
  function run() {
    fixSheets(); scale(); retypeLive();
    if (!run.mo && document.body) { run.mo = new MutationObserver(retypeSoon); run.mo.observe(document.body, { childList: true, subtree: true }); }
    var how = document.getElementById('phHow'); if (how && !how.dataset.pbopen) { how.open = true; how.dataset.pbopen = '1'; }
  }
  run();
  document.addEventListener('DOMContentLoaded', run);
  addEventListener('load', run);
  [].forEach.call(document.querySelectorAll('link[rel=stylesheet]'), function (l) { l.addEventListener('load', run); });
  addEventListener('resize', scale);
})();
