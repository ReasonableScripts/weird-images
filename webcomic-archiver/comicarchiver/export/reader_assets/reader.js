(function () {
  'use strict';
  var S = window.COMIC_SERIES;
  var stage = document.getElementById('stage');
  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = text; return n; }
  function fail(message) { stage.innerHTML = ''; var box = el('div', 'empty'); box.appendChild(el('p', null, message)); var a = el('a', 'button', 'Back to the library'); a.href = 'index.html'; box.appendChild(a); stage.appendChild(box); }
  if (!S) { fail('data/series.js is missing - export the HTML reader again.'); return; }

  var NS = 'comicarchiver:' + S.id + ':';
  function load(key, fallback) { try { var v = localStorage.getItem(NS + key); return v === null ? fallback : JSON.parse(v); } catch (e) { return fallback; } }
  function save(key, value) { try { localStorage.setItem(NS + key, JSON.stringify(value)); } catch (e) { /* private mode: fine */ } }

  var params = new URLSearchParams(location.search);
  var volIndex = -1;
  S.volumes.forEach(function (v, i) { if (v.key === params.get('v')) volIndex = i; });
  if (volIndex < 0) { volIndex = 0; }
  var vol = S.volumes[volIndex];
  if (!vol) { fail('This library has no volumes yet.'); return; }

  var prefs = load('prefs', {});
  var FITS = ['width', 'narrow', 'original'];
  var FIT_LABEL = { width: 'Fit width', narrow: 'Narrow', original: 'Full size' };
  var state = { c: 0, p: 0, i: 0 };  // chapter, post, flat image index (page mode)
  var data = null, flat = [], observer = null, restoring = false;

  function applyPrefs() {
    var theme = prefs.theme || (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
    document.documentElement.setAttribute('data-theme', theme);
    document.body.setAttribute('data-fit', prefs.fit || 'width');
    document.body.setAttribute('data-details', prefs.details === false ? 'off' : 'on');
    document.getElementById('theme').textContent = theme === 'light' ? 'Dark' : 'Light';
    document.getElementById('fit').textContent = FIT_LABEL[prefs.fit || 'width'];
    document.getElementById('mode').textContent = prefs.mode === 'page' ? 'Page mode' : 'Scroll mode';
  }

  function readHash() {
    var m = /c=(\d+)/.exec(location.hash), p = /p=(\d+)/.exec(location.hash);
    if (!m) return null;
    return { c: +m[1], p: p ? +p[1] : 0, i: 0 };
  }
  function writeHash() {
    var hash = '#c=' + state.c + '&p=' + state.p;
    if (location.hash !== hash) { try { history.replaceState(null, '', location.pathname + location.search + hash); } catch (e) { /* file:// in some browsers */ } }
  }
  function chapter() { return data.chapters[state.c]; }
  function pageNumber() {
    var ch = chapter(), post = ch.posts[state.p];
    if (prefs.mode === 'page' && flat[state.i]) return flat[state.i].img.n;
    if (post && post.images.length) return post.images[0].n;
    return Math.max(0, ch.first_page - 1);
  }
  function remember() {
    save('pos:' + vol.key, { c: state.c, p: state.p, n: pageNumber() });
    save('last', vol.key);
    writeHash();
    var n = pageNumber(), ch = chapter();
    document.getElementById('counter').textContent = 'Chapter ' + (state.c + 1) + ' of ' + data.chapters.length +
      (vol.pages ? ' · page ' + n + ' of ' + vol.pages : '') + (ch.from ? ' · ' + ch.from : '');
    document.getElementById('progress').style.width = (vol.pages ? Math.round(100 * n / vol.pages) : 0) + '%';
  }

  function metaLine(post) {
    var meta = el('div', 'meta');
    if (post.date) meta.appendChild(el('span', null, post.date));
    if (post.url) { var a = el('a', null, 'original post'); a.href = post.url; a.target = '_blank'; a.rel = 'noopener noreferrer'; meta.appendChild(a); }
    if (post.reblog) meta.appendChild(el('span', null, 'reblogged from ' + post.reblog));
    if (post.missing) meta.appendChild(el('span', 'gap', post.missing + (post.missing === 1 ? ' image' : ' images') + ' of this post not in the library'));
    if (post.tags && post.tags.length) meta.appendChild(el('span', 'tags', '#' + post.tags.join(' #')));
    return meta;
  }
  function textBlock(post, open) {
    if (!post.html && !post.ask && !post.title) return null;
    var d = el('details', 'text'); d.open = !!open;
    d.appendChild(el('summary', null, post.title || 'Post text'));
    if (post.ask) d.appendChild(el('div', 'ask', post.ask));
    if (post.html) { var body = el('div'); body.innerHTML = post.html; d.appendChild(body); }  // sanitised at export time
    return d;
  }
  function imageNode(img, eager) {
    var node = el('img');
    node.src = img.src; node.alt = 'Page ' + img.n; node.decoding = 'async';
    if (!eager) node.loading = 'lazy';
    if (img.w && img.h) { node.width = img.w; node.height = img.h; }
    return node;
  }
  function endcap() {
    var box = el('div', 'endcap');
    var next = state.c + 1 < data.chapters.length ? data.chapters[state.c + 1] : null;
    if (next) {
      box.appendChild(el('p', null, 'End of ' + chapter().label));
      var b = el('button', 'button primary', 'Next: ' + next.label + ' ›'); b.type = 'button';
      b.addEventListener('click', function () { go(state.c + 1, 0); }); box.appendChild(b);
    } else {
      var nv = S.volumes[volIndex + 1];
      box.appendChild(el('p', null, 'End of ' + vol.title));
      if (nv) { var a = el('a', 'button primary', 'Next volume: ' + nv.title + ' ›'); a.href = 'reader.html?v=' + encodeURIComponent(nv.key) + '#c=0&p=0'; box.appendChild(a); }
      else { box.appendChild(el('p', null, 'You have reached the end of the reading order.')); }
      var home = el('a', 'button quiet', 'Back to the library'); home.href = 'index.html'; box.appendChild(home);
    }
    return box;
  }

  function renderScroll() {
    var ch = chapter();
    if (observer) { observer.disconnect(); observer = null; }
    stage.innerHTML = '';
    var head = el('div', 'chapter-head');
    if (ch.group) head.appendChild(el('p', 'group', ch.group));
    head.appendChild(el('h1', null, ch.title));
    head.appendChild(el('p', 'span', ch.pages + ' pages' + (ch.from ? ' · ' + (ch.from === ch.to ? ch.from : ch.from + ' to ' + ch.to) : '')));
    stage.appendChild(head);
    if (!ch.posts.length) stage.appendChild(el('p', 'empty', 'No pages of this chapter are in the library yet.'));
    ch.posts.forEach(function (post, idx) {
      var art = el('article', 'post' + (post.images.length ? '' : ' textonly')); art.id = 'p' + idx; art.setAttribute('data-p', idx);
      if (post.images.length) {
        var pages = el('div', 'pages');
        post.images.forEach(function (img, k) { pages.appendChild(imageNode(img, idx === state.p && k === 0)); });
        art.appendChild(pages);
      }
      art.appendChild(metaLine(post));
      var t = textBlock(post, !post.images.length); if (t) art.appendChild(t);
      stage.appendChild(art);
    });
    stage.appendChild(endcap());
    restoring = true;
    var target = document.getElementById('p' + state.p);
    if (target && state.p > 0) { target.scrollIntoView(); } else { window.scrollTo(0, 0); }
    setTimeout(function () { restoring = false; }, 400);
    if ('IntersectionObserver' in window) {
      observer = new IntersectionObserver(function (entries) {
        if (restoring) return;
        var best = null;
        entries.forEach(function (e) { if (e.isIntersecting && (!best || e.boundingClientRect.top < best.boundingClientRect.top)) best = e; });
        if (best) { state.p = +best.target.getAttribute('data-p'); remember(); }
      }, { rootMargin: '-15% 0px -70% 0px' });
      stage.querySelectorAll('article.post').forEach(function (a) { observer.observe(a); });
    }
  }

  function buildFlat() {
    flat = [];
    chapter().posts.forEach(function (post, p) { post.images.forEach(function (img) { flat.push({ p: p, img: img, post: post }); }); });
    var at = 0;
    for (var k = 0; k < flat.length; k++) { if (flat[k].p >= state.p) { at = k; break; } at = k; }
    state.i = Math.min(Math.max(0, state.i || at), Math.max(0, flat.length - 1));
    if (flat[state.i] && flat[state.i].p !== state.p) state.i = at;
  }
  function renderPage() {
    if (observer) { observer.disconnect(); observer = null; }
    stage.innerHTML = '';
    if (!flat.length) { stage.appendChild(el('p', 'empty', 'No pages of this chapter are in the library yet.')); stage.appendChild(endcap()); return; }
    var cur = flat[state.i]; state.p = cur.p;
    var box = el('div', 'single');
    var img = imageNode(cur.img, true);
    img.addEventListener('click', function (e) { var r = img.getBoundingClientRect(); step(e.clientX - r.left < r.width * 0.35 ? -1 : 1); });
    box.appendChild(img);
    var prev = el('button', 'zone prev', '‹'); prev.type = 'button'; prev.setAttribute('aria-label', 'Previous page'); prev.addEventListener('click', function () { step(-1); });
    var next = el('button', 'zone next', '›'); next.type = 'button'; next.setAttribute('aria-label', 'Next page'); next.addEventListener('click', function () { step(1); });
    box.appendChild(prev); box.appendChild(next);
    var under = el('div', 'under'); under.appendChild(metaLine(cur.post)); box.appendChild(under);
    stage.appendChild(box);
    window.scrollTo(0, 0);
    if (flat[state.i + 1]) { var pre = new Image(); pre.src = flat[state.i + 1].img.src; }
  }
  function step(delta) {
    if (prefs.mode !== 'page') { go(state.c + delta, 0); return; }
    var to = state.i + delta;
    if (to >= 0 && to < flat.length) { state.i = to; renderPage(); remember(); return; }
    if (delta > 0 && state.c + 1 < data.chapters.length) { go(state.c + 1, 0); }
    else if (delta < 0 && state.c > 0) { go(state.c - 1, 0, true); }
  }
  function stepPost(delta) {
    var ch = chapter(), to = state.p + delta;
    if (to < 0 || to >= ch.posts.length) return;
    state.p = to;
    if (prefs.mode === 'page') { state.i = 0; buildFlat(); renderPage(); }
    else { var t = document.getElementById('p' + to); if (t) t.scrollIntoView(); }
    remember();
  }
  function render() {
    document.getElementById('chapter').value = String(state.c);
    document.getElementById('prev-ch').disabled = state.c === 0;
    document.getElementById('next-ch').disabled = state.c >= data.chapters.length - 1;
    if (prefs.mode === 'page') { buildFlat(); renderPage(); } else { renderScroll(); }
    remember();
  }
  function go(c, p, toEnd) {
    if (c < 0 || c >= data.chapters.length) return;
    state.c = c; state.p = p || 0; state.i = 0;
    if (toEnd) { var posts = data.chapters[c].posts; state.p = Math.max(0, posts.length - 1); state.i = 1e9; }
    render();
  }

  function start() {
    data = (window.COMIC_VOLUMES || {})[vol.key];
    if (!data || !data.chapters.length) { fail('Nothing from "' + vol.title + '" is in the library yet.'); return; }
    document.title = vol.title + ' – ' + S.title;
    document.getElementById('vol-title').textContent = vol.number + '. ' + vol.title;
    var select = document.getElementById('chapter'), group = null, parent = select;
    data.chapters.forEach(function (ch, i) {
      if (ch.group !== group) { group = ch.group; parent = select; if (group) { parent = document.createElement('optgroup'); parent.label = group; select.appendChild(parent); } }
      var o = el('option', null, ch.title + (ch.pages ? '' : ' (not in library)')); o.value = String(i); parent.appendChild(o);
    });
    select.addEventListener('change', function () { go(+select.value, 0); select.blur(); });
    document.getElementById('prev-ch').addEventListener('click', function () { go(state.c - 1, 0); });
    document.getElementById('next-ch').addEventListener('click', function () { go(state.c + 1, 0); });
    document.getElementById('mode').addEventListener('click', toggleMode);
    document.getElementById('fit').addEventListener('click', cycleFit);
    document.getElementById('theme').addEventListener('click', toggleTheme);
    var help = document.getElementById('help-box');
    document.getElementById('help').addEventListener('click', function () { if (help.showModal) help.showModal(); });
    var from = readHash() || load('pos:' + vol.key, null) || { c: 0, p: 0 };
    state.c = Math.min(Math.max(0, from.c || 0), data.chapters.length - 1);
    state.p = Math.min(Math.max(0, from.p || 0), Math.max(0, data.chapters[state.c].posts.length - 1));
    render();
  }
  function toggleMode() { prefs.mode = prefs.mode === 'page' ? 'scroll' : 'page'; save('prefs', prefs); applyPrefs(); state.i = 0; render(); }
  function cycleFit() { prefs.fit = FITS[(FITS.indexOf(prefs.fit || 'width') + 1) % FITS.length]; save('prefs', prefs); applyPrefs(); }
  function toggleTheme() { prefs.theme = document.documentElement.getAttribute('data-theme') === 'light' ? 'dark' : 'light'; save('prefs', prefs); applyPrefs(); }

  document.addEventListener('keydown', function (e) {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    var tag = (e.target && e.target.tagName) || '';
    if (tag === 'SELECT' || tag === 'INPUT' || tag === 'TEXTAREA') return;
    var help = document.getElementById('help-box');
    if (help.open) return;
    switch (e.key) {
      case 'ArrowRight': step(1); break;
      case 'ArrowLeft': step(-1); break;
      case 'j': stepPost(1); break;
      case 'k': stepPost(-1); break;
      case 'm': toggleMode(); break;
      case 'f': cycleFit(); break;
      case 't': toggleTheme(); break;
      case 'i': prefs.details = prefs.details === false; save('prefs', prefs); applyPrefs(); break;
      case '?': if (help.showModal) help.showModal(); break;
      default: return;
    }
    e.preventDefault();
  });
  window.addEventListener('hashchange', function () { var h = readHash(); if (h && data && (h.c !== state.c || h.p !== state.p)) go(h.c, h.p); });

  applyPrefs();
  var script = document.createElement('script');
  script.src = 'data/' + encodeURIComponent(vol.key) + '.js';
  script.onload = start;
  script.onerror = function () { fail('Could not load the data for "' + vol.title + '". Export the HTML reader again.'); };
  document.head.appendChild(script);
})();
