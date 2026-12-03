(function () {
  'use strict';
  var S = window.COMIC_SERIES;
  if (!S) { document.body.insertAdjacentHTML('beforeend', '<p class="wrap">data/series.js is missing - export the HTML reader again.</p>'); return; }
  var NS = 'comicarchiver:' + S.id + ':';
  function load(key, fallback) { try { var v = localStorage.getItem(NS + key); return v === null ? fallback : JSON.parse(v); } catch (e) { return fallback; } }
  function save(key, value) { try { localStorage.setItem(NS + key, JSON.stringify(value)); } catch (e) { /* private mode: fine */ } }
  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = text; return n; }
  function link(href, text, cls) { var a = el('a', cls, text); a.href = href; return a; }
  function readerUrl(vol, chapter) { return 'reader.html?v=' + encodeURIComponent(vol.key) + (chapter === undefined ? '' : '#c=' + chapter + '&p=0'); }

  var prefs = load('prefs', {});
  function applyTheme() {
    var theme = prefs.theme || (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
    document.documentElement.setAttribute('data-theme', theme);
    document.getElementById('theme').textContent = theme === 'light' ? 'Dark theme' : 'Light theme';
  }
  document.getElementById('theme').addEventListener('click', function () {
    prefs.theme = document.documentElement.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
    save('prefs', prefs); applyTheme();
  });
  applyTheme();

  document.getElementById('series-title').textContent = S.title;
  var by = document.getElementById('byline');
  by.appendChild(document.createTextNode('by '));
  if (S.creator_url) { var c = link(S.creator_url, S.creator); c.target = '_blank'; c.rel = 'noopener noreferrer'; by.appendChild(c); }
  else { by.appendChild(document.createTextNode(S.creator)); }
  var pages = S.volumes.reduce(function (n, v) { return n + v.pages; }, 0);
  by.appendChild(document.createTextNode(' · ' + S.volumes.length + ' volumes · ' + pages + ' pages'));
  document.getElementById('description').textContent = S.description || '';

  var readable = S.volumes.filter(function (v) { return v.pages > 0 || v.posts > 0; });
  var start = document.getElementById('start');
  if (readable.length) { start.href = readerUrl(readable[0], 0); } else { start.hidden = true; }
  var last = load('last', null);
  var cont = document.getElementById('continue');
  if (last) {
    var lv = S.volumes.filter(function (v) { return v.key === last; })[0];
    if (lv) { cont.hidden = false; cont.href = readerUrl(lv); cont.textContent = 'Continue: ' + lv.title; }
  }

  var list = document.getElementById('volumes');
  S.volumes.forEach(function (v) {
    var li = el('li', 'volume');
    var cover = v.cover ? link(readerUrl(v), '', 'cover') : el('div', 'cover empty', 'Not in the library yet');
    if (v.cover) { cover.style.backgroundImage = 'url("' + encodeURI(v.cover).replace(/"/g, '%22') + '")'; cover.setAttribute('aria-label', 'Open ' + v.title); }
    li.appendChild(cover);
    var body = el('div');
    var h = el('h3'); h.appendChild(el('span', 'num', v.number + '.'));
    h.appendChild(v.pages ? link(readerUrl(v), v.title) : document.createTextNode(v.title));
    body.appendChild(h);
    var badges = el('div', 'badges');
    badges.appendChild(el('span', 'badge role-' + v.role, v.role.replace('-', ' ')));
    if (v.optional) badges.appendChild(el('span', 'badge', 'optional'));
    body.appendChild(badges);
    var span = v.from ? (v.from === v.to ? v.from : v.from + ' to ' + v.to) : '';
    body.appendChild(el('p', 'facts', v.pages + ' pages · ' + v.posts + ' posts · ' + v.chapters.length + (v.chapters.length === 1 ? ' chapter' : ' chapters') + (span ? ' · ' + span : '')));
    if (v.note) body.appendChild(el('p', 'note', v.note));
    var pos = load('pos:' + v.key, null);
    var row = el('div', 'row');
    if (v.pages) {
      row.appendChild(link(readerUrl(v), pos ? 'Resume' : 'Read', 'button' + (pos ? ' primary' : '')));
      if (pos) row.appendChild(link(readerUrl(v, 0), 'From the start', 'button quiet'));
    }
    var src = link(v.source, 'Original blog', 'button quiet'); src.target = '_blank'; src.rel = 'noopener noreferrer';
    row.appendChild(src);
    body.appendChild(row);
    if (pos && v.pages) {
      var meter = el('div', 'meter'); var fill = el('span');
      fill.style.width = Math.max(1, Math.min(100, Math.round(100 * (pos.n || 0) / v.pages))) + '%';
      meter.appendChild(fill); body.appendChild(meter);
    }
    if (v.chapters.length > 1) {
      var d = el('details'); d.appendChild(el('summary', null, 'Chapters'));
      var toc = el('ul', 'toc'); var group = null;
      v.chapters.forEach(function (ch, i) {
        if (ch.group && ch.group !== group) { group = ch.group; toc.appendChild(el('li', 'group', group)); }
        var item = el('li');
        item.appendChild(ch.posts ? link(readerUrl(v, i), ch.title) : el('span', null, ch.title));
        item.appendChild(el('span', 'pp', ch.pages ? ch.pages + ' pp' : '–'));
        toc.appendChild(item);
      });
      d.appendChild(toc); body.appendChild(d);
    }
    li.appendChild(body); list.appendChild(li);
  });

  if (S.related && S.related.length) {
    document.getElementById('related').hidden = false;
    var rl = document.getElementById('related-list');
    S.related.forEach(function (r) {
      var item = el('li'); item.appendChild(el('strong', null, r.title || ''));
      if (r.why) item.appendChild(document.createTextNode(' – ' + r.why));
      rl.appendChild(item);
    });
  }
  document.getElementById('attribution').textContent = S.attribution || ('All artwork and writing by ' + S.creator + '.');
  document.getElementById('usage').textContent = S.usage_note || '';
  var docs = document.getElementById('docs');
  (S.docs || []).forEach(function (name, i) {
    if (i) docs.appendChild(document.createTextNode(' · '));
    docs.appendChild(link(name, name === 'manifest.json' ? 'Manifest (sources, dates, checksums)' : 'Reading order and checks'));
  });
  var issues = S.issues || {};
  document.getElementById('generator').textContent = 'Built by ' + S.generator + '. Checks: ' + (issues.error || 0) + ' errors, ' + (issues.warning || 0) + ' warnings.';
})();
