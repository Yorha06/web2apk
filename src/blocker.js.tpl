// WebToApk custom element remover ("Elements to remove"). Standalone on purpose: it needs neither the
// native bridge nor the uBlock scriptlets, so nothing else can stop it from running.
(function () {
  'use strict';
  try {
    if (window.__w2aRmTriggers) return;
    // Baked by native_build.py: [[candidate selector, ...], ...] — one list per pasted block.
    const ENTRIES = /*__W2A_HIDE__*/[];
    if (!Array.isArray(ENTRIES) || !ENTRIES.length) return;
    window.__w2aRmTriggers = true;

    const PROTECTED = el => !el || el === document.documentElement || el === document.body || el === document.head;
    const hitCss = new Set();
    let hitStyle = null;
    function pushHitCss(sel) {
      if (hitCss.has(sel)) return;
      hitCss.add(sel);
      try {
        if (!hitStyle) {
          hitStyle = document.createElement('style');
          hitStyle.setAttribute('data-w2a-rm', '');
          (document.documentElement || document.head).appendChild(hitStyle);
        }
        // Anti-flash for elements re-inserted before the next sweep runs.
        hitStyle.textContent = Array.from(hitCss).map(x => x + '{display:none!important}').join('\n');
      } catch (e) {}
    }

    // Per page, per sweep: first candidate that matches wins (same as the manual tool).
    function run() {
      if (!document.documentElement) return 0;
      let removed = 0;
      for (const cands of ENTRIES) {
        for (const sel of cands) {
          let list;
          try { list = Array.from(document.querySelectorAll(sel)); } catch (e) { continue; }
          list = list.filter(el => !PROTECTED(el) && !el.contains(document.body) && !el.contains(document.head));
          if (!list.length) continue;
          for (const el of list) { try { el.remove(); removed++; } catch (e) {} }
          pushHitCss(sel);
          break;
        }
      }
      if (removed) { try { console.log('[w2a-remover] removed ' + removed + ' @ ' + location.href); } catch (e) {} }
      return removed;
    }

    let observer = null, raf = 0, tmo = 0, running = false, burstTimers = [];
    const runNow = () => {
      raf = 0; tmo = 0;
      if (running) return;
      running = true;
      try { run(); } catch (e) {}
      running = false;
      if (observer) observer.takeRecords();      // ignore mutations caused by our own removals
    };
    const schedule = () => {
      if (!raf && typeof requestAnimationFrame === 'function') raf = requestAnimationFrame(runNow);
      if (!tmo) tmo = setTimeout(runNow, 60);    // rAF is paused while the view is hidden
    };
    // After a URL change the new view often renders late: sweep several times over ~5s.
    const burst = () => {
      burstTimers.forEach(clearTimeout); burstTimers = [];
      [0, 80, 250, 600, 1200, 2500, 5000].forEach(ms => burstTimers.push(setTimeout(runNow, ms)));
    };

    const attach = () => {
      if (!document.documentElement) { setTimeout(attach, 5); return; }
      runNow();
      observer = new MutationObserver(schedule);
      observer.observe(document.documentElement, { childList: true, subtree: true });
    };
    attach();

    // SPA route changes (no page load happens)
    for (const m of ['pushState', 'replaceState']) {
      const orig = history[m];
      if (typeof orig !== 'function') continue;
      history[m] = function () {
        const r = orig.apply(this, arguments);
        try { burst(); } catch (e) {}
        return r;
      };
    }
    window.addEventListener('popstate', burst, true);
    window.addEventListener('hashchange', burst, true);
    window.addEventListener('pageshow', burst, true);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) burst(); }, true);
    document.addEventListener('DOMContentLoaded', burst, { once: true });
    window.addEventListener('load', burst, { once: true });
    try {
      if (window.navigation && window.navigation.addEventListener) {
        window.navigation.addEventListener('navigatesuccess', burst);
        window.navigation.addEventListener('currententrychange', burst);
      }
    } catch (e) {}
    // Last resort for URL changes the hooks above missed.
    let lastHref = location.href;
    setInterval(() => { if (location.href !== lastHref) { lastHref = location.href; burst(); } }, 400);

    window.__w2aRemoverRun = runNow;
  } catch (e) {}
})();

// WebToApk native blocker — uBlock Origin 1.77.2 page-side runtime.
(function () {
  'use strict';
  if (window.__w2aBlockerInstalled) return;
  const bridge = window.__w2aFilter;
  if (!bridge) return;
  window.__w2aBlockerInstalled = true;

  let data = { css: '', proc: [], scriptlets: [] };
  try { data = JSON.parse(bridge.data(location.hostname)) || data; } catch (e) {}

  // ---- 0. Execute matched uBlock Origin 1.77.2 scriptlets at document-start ----------------
  if (Array.isArray(data.scriptlets) && data.scriptlets.length > 0 && window.__w2aUboScriptlets) {
    for (const sc of data.scriptlets) {
      if (sc && sc.n) window.__w2aUboScriptlets.run(sc.n, sc.a || []);
    }
  }

  const HIDE_ATTR = 'w2a-hidden';
  const root = () => document.documentElement || document.head;

  // ---- 1. Static cosmetic CSS --------------------------------------------------------------
  function installStyle() {
    const r = root();
    if (!r) return false;
    const style = document.createElement('style');
    style.setAttribute('data-w2a', '');
    style.textContent = (data.css || '') + '\n[' + HIDE_ATTR + ']{display:none!important}';
    r.appendChild(style);
    return true;
  }
  if (!installStyle()) {
    const t = setInterval(() => { if (installStyle()) clearInterval(t); }, 5);
  }

  // ---- 2. Extended procedural cosmetic filters ---------------------------------------------
  const PROTECTED = el => !el || el === document.documentElement || el === document.body || el === document.head;

  function textTest(arg) {
    const m = /^\/(.*)\/([a-z]*)$/.exec(arg);
    if (m) { try { const re = new RegExp(m[1], m[2]); return t => re.test(t); } catch (e) { return () => false; } }
    return t => t.indexOf(arg) >= 0;
  }

  function runProcedural() {
    for (const rule of data.proc || []) {
      let nodes;
      try { nodes = Array.from(document.querySelectorAll(rule.s)); } catch (e) { continue; }
      let action = 'hide', actionArg = '';
      for (const [name, arg] of rule.o) {
        if (name === 'has-text') {
          const test = textTest(arg);
          nodes = nodes.filter(n => test(n.textContent || ''));
        } else if (name === 'upward') {
          const n = /^\d+$/.test(arg) ? parseInt(arg, 10) : 0;
          nodes = nodes.map(el => {
            if (n > 0) { for (let i = 0; i < n && el; i++) el = el.parentElement; return el; }
            try { return el.parentElement ? el.parentElement.closest(arg) : null; } catch (e) { return null; }
          }).filter(Boolean);
        } else if (name === 'matches-path') {
          const test = textTest(arg);
          if (!test(location.pathname + location.search)) { nodes = []; break; }
        } else if (name === 'matches-attr') {
          const eq = arg.indexOf('=');
          const attrName = eq >= 0 ? arg.slice(0, eq).trim() : arg.trim();
          const valTest = eq >= 0 ? textTest(arg.slice(eq + 1).trim().replace(/^["']|["']$/g, '')) : () => true;
          nodes = nodes.filter(el => el.hasAttribute(attrName) && valTest(el.getAttribute(attrName) || ''));
        } else if (name === 'matches-css' || name === 'matches-css-before' || name === 'matches-css-after') {
          const pseudo = name === 'matches-css-before' ? '::before' : (name === 'matches-css-after' ? '::after' : null);
          const colon = arg.indexOf(':');
          if (colon > 0) {
            const prop = arg.slice(0, colon).trim();
            const valTest = textTest(arg.slice(colon + 1).trim());
            nodes = nodes.filter(el => {
              try {
                const cs = getComputedStyle(el, pseudo);
                return valTest(cs.getPropertyValue(prop) || '');
              } catch (e) { return false; }
            });
          }
        } else if (name === 'xpath') {
          const out = [];
          for (const ctx of nodes) {
            try {
              const snap = document.evaluate(arg, ctx, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
              for (let i = 0; i < snap.snapshotLength; i++) {
                const item = snap.snapshotItem(i);
                if (item && item.nodeType === 1) out.push(item);
              }
            } catch (e) {}
          }
          nodes = out;
        } else if (name === 'remove') {
          action = 'remove';
        } else if (name === 'remove-attr') {
          action = 'remove-attr'; actionArg = arg;
        } else if (name === 'remove-class') {
          action = 'remove-class'; actionArg = arg;
        }
      }
      for (const el of nodes) {
        if (PROTECTED(el)) continue;
        if (action === 'remove') el.remove();
        else if (action === 'remove-attr') {
          for (const a of actionArg.split(/\s+/)) if (a) el.removeAttribute(a);
        } else if (action === 'remove-class') {
          for (const c of actionArg.split(/\s+/)) if (c) el.classList.remove(c);
        } else {
          el.setAttribute(HIDE_ATTR, '');
        }
      }
    }
  }

  // ---- 3. Collapse blocked DOM resources (uBlock domCollapser) -----------------------------
  const TAG_TYPE = { img: 'image', iframe: 'sub_frame', embed: 'object', object: 'object', video: 'media', audio: 'media' };
  const SRC1 = { audio: 'currentSrc', embed: 'src', iframe: 'src', img: 'currentSrc', object: 'data', video: 'currentSrc' };
  const SRC2 = { audio: 'src', img: 'src', video: 'src' };
  const checked = new WeakMap();

  function srcOf(el) {
    const tag = el.localName;
    let v = SRC1[tag] && el[SRC1[tag]];
    if (!v && SRC2[tag]) v = el[SRC2[tag]];
    return typeof v === 'string' && /^https?:/i.test(v) ? v : '';
  }

  function collapse(elements) {
    const batch = [], targets = [];
    for (const el of elements) {
      const url = srcOf(el);
      if (!url || checked.get(el) === url) continue;
      checked.set(el, url);
      batch.push({ t: TAG_TYPE[el.localName], u: url });
      targets.push(el);
    }
    if (!batch.length) return;
    let answer;
    try { answer = JSON.parse(bridge.blocked(JSON.stringify(batch))); } catch (e) { return; }
    answer.forEach((hit, i) => { if (hit) targets[i].setAttribute(HIDE_ATTR, ''); });
  }

  const COLLAPSIBLE = 'img,iframe,embed,object,video,audio';
  function collapseIn(scope) {
    if (scope.nodeType !== 1 && scope.nodeType !== 9) return;
    const list = [];
    if (scope.nodeType === 1 && TAG_TYPE[scope.localName]) list.push(scope);
    scope.querySelectorAll && scope.querySelectorAll(COLLAPSIBLE).forEach(el => list.push(el));
    collapse(list);
  }

  // ---- Scheduling --------------------------------------------------------------------------
  const hasProc = (data.proc || []).length > 0;
  let timer = 0;
  let procRaf = 0;
  const added = new Set();
  function flush() {
    timer = 0;
    const batch = Array.from(added); added.clear();
    batch.forEach(n => { if (n.isConnected) collapseIn(n); });
    if (hasProc) runProcedural();
  }
  function scheduleProcNow() {
    if (!hasProc || procRaf) return;
    procRaf = 1;
    const run = () => { procRaf = 0; runProcedural(); };
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(run);
    else setTimeout(run, 0);
  }
  function schedule() {
    if (hasProc) scheduleProcNow();
    if (!timer) timer = setTimeout(flush, 40);
  }

  function start() {
    if (!document.documentElement) { setTimeout(start, 5); return; }
    if (hasProc) runProcedural();
    new MutationObserver(muts => {
      let sawStructuralOrAttr = false;
      for (const m of muts) {
        if (m.type === 'childList') {
          m.addedNodes.forEach(n => { if (n.nodeType === 1) { added.add(n); sawStructuralOrAttr = true; } });
        } else if (m.type === 'attributes' && m.target.nodeType === 1) {
          added.add(m.target);
          sawStructuralOrAttr = true;
        }
      }
      if (hasProc && sawStructuralOrAttr) runProcedural();
      schedule();
    }).observe(document.documentElement, {
      childList: true, subtree: true, characterData: hasProc,
      attributes: true
    });
    added.add(document);
    schedule();
    document.addEventListener('error', ev => {
      const el = ev.target;
      if (el && el.localName && TAG_TYPE[el.localName]) { checked.delete(el); added.add(el); schedule(); }
    }, true);
    document.addEventListener('DOMContentLoaded', () => { added.add(document); schedule(); }, { once: true });
    window.addEventListener('load', () => { added.add(document); schedule(); }, { once: true });
  }
  window.__w2aSweep = () => {
    added.add(document); schedule();
    if (window.__w2aRemoverRun) window.__w2aRemoverRun();
  };
  start();

})();
