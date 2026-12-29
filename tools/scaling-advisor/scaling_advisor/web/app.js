/* llm-d scaling advisor dashboard. Plain ES2018, no dependencies. */
(function () {
  'use strict';

  // ---------- small helpers ----------
  var SVGNS = 'http://www.w3.org/2000/svg';
  function $(id) { return document.getElementById(id); }
  function el(tag, attrs) {
    var n = document.createElement(tag);
    setAttrs(n, attrs);
    for (var i = 2; i < arguments.length; i++) append(n, arguments[i]);
    return n;
  }
  function sv(tag, attrs) {
    var n = document.createElementNS(SVGNS, tag);
    setAttrs(n, attrs);
    for (var i = 2; i < arguments.length; i++) append(n, arguments[i]);
    return n;
  }
  function setAttrs(n, attrs) {
    if (!attrs) return;
    Object.keys(attrs).forEach(function (k) {
      var v = attrs[k];
      if (v == null || v === false) return;
      if (k === 'text') n.textContent = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(n.style, v);
      else if (k.slice(0, 2) === 'on') listen(n, k.slice(2), v);
      else n.setAttribute(k, v === true ? '' : v);
    });
  }
  // A listener set through el() or sv() lives in n._on and runs through one dispatcher, so
  // patching a node hands it the fresh one. It finds its nodes from `this`, not from the
  // nodes it was built with: those may be dropped by the patch.
  function listen(n, type, fn) {
    if (!n._on) n._on = {};
    if (!(type in n._on)) n.addEventListener(type, dispatch);
    n._on[type] = fn;
  }
  function dispatch(e) { var f = this._on && this._on[e.type]; if (f) return f.call(this, e); }
  function append(n, c) {
    if (c == null || c === false) return;
    if (Array.isArray(c)) { c.forEach(function (x) { append(n, x); }); return; }
    n.appendChild(typeof c === 'string' || typeof c === 'number' ? document.createTextNode(String(c)) : c);
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }

  // ---------- patching: update the page in place ----------
  // A refresh builds the page's sections detached, then patches them into the live ones: a
  // node still there keeps its place, focus, open state, size and hover, and only what
  // changed is touched. Children match by key (id, data-panel, data-key, data-layout), else
  // by tag and first class, in order. A chart host keeps its drawing: the redraw replaces it.
  function nodeKey(n) {
    if (n.nodeType !== 1) return null;
    return n.getAttribute('id') || n.getAttribute('data-panel') || n.getAttribute('data-key') || n.getAttribute('data-layout');
  }
  function nodeKind(n) {
    return n.nodeType !== 1 ? '#' + n.nodeType : n.nodeName + '.' + (n.getAttribute('class') || '').split(' ')[0];
  }
  function patchChildren(live, fresh) {
    var olds = Array.prototype.slice.call(live.childNodes), byKey = {}, used = new Set(), cursor = 0;
    olds.forEach(function (o) { var k = nodeKey(o); if (k) byKey[nodeKind(o) + '#' + k] = o; });
    var want = Array.prototype.slice.call(fresh.childNodes).map(function (n) {
      var k = nodeKey(n), o = null;
      if (k) o = byKey[nodeKind(n) + '#' + k] || null;
      else {
        for (var i = cursor; i < olds.length; i++) {
          if (!used.has(olds[i]) && !nodeKey(olds[i]) && nodeKind(olds[i]) === nodeKind(n)) { o = olds[i]; cursor = i + 1; break; }
        }
      }
      if (!o || used.has(o)) return n;
      used.add(o);
      return patchNode(o, n);
    });
    olds.forEach(function (o) { if (!used.has(o)) live.removeChild(o); });
    want.forEach(function (n, i) { if (live.childNodes[i] !== n) live.insertBefore(n, live.childNodes[i] || null); });
  }
  function patchNode(o, n) {
    if (o.nodeType !== 1) { if (o.nodeValue !== n.nodeValue) o.nodeValue = n.nodeValue; return o; }
    patchAttrs(o, n);
    if ('_spec' in n) { o._spec = n._spec; o._id = n._id; }
    if (o._on) Object.keys(o._on).forEach(function (t) { o._on[t] = null; });
    if (n._on) Object.keys(n._on).forEach(function (t) { listen(o, t, n._on[t]); });
    if (!o.classList.contains('chart-host')) patchChildren(o, n);
    return o;
  }
  function patchAttrs(o, n) {
    var i, a;
    // A node whose title the styled tooltip took keeps it in data-tip (see tipTarget).
    var tipped = o.hasAttribute('data-tip') && !n.hasAttribute('data-tip');
    for (i = o.attributes.length - 1; i >= 0; i--) {
      a = o.attributes[i];
      if (n.hasAttribute(a.name) || (tipped && a.name === 'data-tip' && n.hasAttribute('title'))) continue;
      if (a.name === 'aria-describedby' && a.value === 'tip') continue;
      o.removeAttribute(a.name);
    }
    for (i = 0; i < n.attributes.length; i++) {
      a = n.attributes[i];
      var name = tipped && a.name === 'title' ? 'data-tip' : a.name;
      if (o.getAttribute(name) !== a.value) o.setAttribute(name, a.value);
    }
    if (tipped && n.hasAttribute('title') && o === tipFor && !$('tip').hidden) fillTip($('tip'), n.getAttribute('title'));
  }
  function isNum(v) { return typeof v === 'number' && isFinite(v); }
  function lastNum(a) { if (!a) return null; for (var i = a.length - 1; i >= 0; i--) if (isNum(a[i])) return a[i]; return null; }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function trimNum(s) { return s.indexOf('.') >= 0 && s.indexOf('e') < 0 ? s.replace(/\.?0+$/, '') : s; }
  function cleanFloat(x) { return String(parseFloat(x.toPrecision(12))); }

  // Numbers with SI suffixes: 1.2k, 3.4M. Small values keep 3 significant digits.
  function fmtSI(v) {
    if (!isNum(v)) return 'no data';
    var a = Math.abs(v);
    var units = [[1e12, 'T'], [1e9, 'G'], [1e6, 'M'], [1e3, 'k']];
    for (var i = 0; i < units.length; i++) {
      if (a >= units[i][0]) return trimNum((v / units[i][0]).toPrecision(3)) + units[i][1];
    }
    if (a === 0) return '0';
    if (a >= 100) return String(Math.round(v));
    if (a < 0.001) return v.toExponential(1);
    return trimNum(v.toPrecision(3));
  }
  function fmtReplicas(v) { return isNum(v) ? trimNum(v.toFixed(2)) : 'no data'; }
  function fmtInt(v) { return isNum(v) ? String(Math.round(v)) : 'no data'; }
  function fmtPct(v, digits) {
    if (!isNum(v)) return 'no data';
    var p = v * 100;
    var d = digits != null ? digits : (p >= 99.95 || p <= 0.05 ? 0 : 1);
    return trimNum(p.toFixed(d)) + '%';
  }
  // A quantile of a distribution, in its unit: seconds or tokens.
  function fmtQ(m, v) {
    if (!isNum(v)) return 'no data';
    if (m.unit === 'tokens') return v >= 10000 ? trimNum((v / 1000).toPrecision(3)) + 'k tokens' : Math.round(v) + ' tokens';
    return fmtLatency(v);
  }
  function qLatest(m, i) { return m && m.quantiles && m.quantiles[i] ? m.quantiles[i].latest : null; }
  function fmtLatency(seconds, unit) {
    if (!isNum(seconds)) return '';
    if (unit === 'ms' || seconds < 1) return trimNum((seconds * 1000).toPrecision(3)) + ' ms';
    return trimNum(seconds.toPrecision(3)) + ' s';
  }
  function fmtDuration(sec) {
    if (!isNum(sec)) return '';
    if (sec < 60) return 'under a minute';
    var m = Math.round(sec / 60);
    if (m < 60) return m + ' min';
    var h = Math.floor(m / 60), r = m % 60;
    return h + ' h' + (r ? ' ' + r + ' min' : '');
  }
  function pad2(n) { return n < 10 ? '0' + n : String(n); }
  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function fmtClock(t, secs) {
    var d = new Date(t * 1000);
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + (secs ? ':' + pad2(d.getSeconds()) : '');
  }
  function fmtDay(t) { var d = new Date(t * 1000); return MONTHS[d.getMonth()] + ' ' + d.getDate(); }
  function fmtDateTime(t) { return fmtDay(t) + ', ' + fmtClock(t, true); }
  function toLocalInput(t) {
    var d = new Date(t * 1000);
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + 'T' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }
  function fromLocalInput(s) { var t = new Date(s).getTime(); return isFinite(t) ? Math.round(t / 1000) : null; }

  // ---------- API ----------
  // Every /api call carries X-Scaling-Advisor: 1 (the server's CSRF guard).
  function api(path, body, signal) {
    var opts = { method: body === undefined ? 'GET' : 'POST', headers: { 'X-Scaling-Advisor': '1' }, signal: signal };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (r) {
      return r.text().then(function (txt) {
        var data = null;
        try { data = txt ? JSON.parse(txt) : null; } catch (e) { /* not JSON */ }
        if (!r.ok || (data && data.error)) {
          var err = new Error((data && data.error) || ('The server answered ' + r.status + ' ' + r.statusText + '.'));
          err.needProm = !!(data && data.needProm);
          throw err;
        }
        if (data == null) throw new Error('The server sent an empty or invalid answer.');
        return data;
      });
    });
  }

  // ---------- state ----------
  var STORE_KEY = 'llm-d-scaling-advisor.dashboard';
  var RANGES = [[900, '15m'], [3600, '1h'], [10800, '3h'], [21600, '6h'], [43200, '12h'], [86400, '24h']];
  var state = {
    cluster: null, model: null, template: null,   // cluster: a kube context; model: namespace/name
    context: null, // the saved context shown, or null when the selection is not one
    ns: {},       // cluster -> the namespace to search, '' for all
    mode: 'live', range: 3600, from: null, to: null, refresh: 30, paused: false,
    queue: null, itlMs: null, attPct: null, horizon: 30,
    overrides: {} // template name -> {param: value}
  };
  var SLO_KEYS = { 'slo.queue': 1, 'slo.itl': 1, 'slo.attainment': 1 };
  // An InferencePool (namespace/name) the page or a context named before models: the model
  // it serves is picked once the models load.
  var wantPool = null;

  function loadState() {
    try {
      var kept = JSON.parse(localStorage.getItem(STORE_KEY) || 'null');
      // Before contexts had that name, "context" held the cluster and "stack" the context.
      if (kept && typeof kept === 'object' && 'stack' in kept) {
        kept.cluster = kept.context; kept.context = kept.stack; delete kept.stack;
      }
      // Before models, the page watched an InferencePool: find the model it serves.
      if (kept && typeof kept === 'object' && 'pool' in kept) {
        if (kept.pool && !kept.model) wantPool = kept.pool;
        delete kept.pool;
      }
      if (kept && typeof kept === 'object') Object.assign(state, kept);
    } catch (e) { /* ignore */ }
    if (location.hash.length > 1) applyHash(location.hash.slice(1));
    if (typeof state.overrides !== 'object' || !state.overrides) state.overrides = {};
    if (typeof state.ns !== 'object' || !state.ns) state.ns = {};
  }
  function applyHash(h) {
    var p = new URLSearchParams(h);
    var num = function (k) { var v = p.get(k); return v != null && v !== '' && isFinite(+v) ? +v : null; };
    if (p.has('context')) state.context = p.get('context') || null;
    if (p.get('cluster')) state.cluster = p.get('cluster');
    if (p.get('model')) state.model = p.get('model');
    else if (p.get('pool')) { wantPool = p.get('pool'); state.model = null; }   // a link from before models
    if (p.has('ns') && state.cluster) { if (typeof state.ns !== 'object' || !state.ns) state.ns = {}; state.ns[state.cluster] = p.get('ns'); }
    if (p.get('tpl')) state.template = p.get('tpl');
    if (p.get('mode') === 'hist' || p.get('mode') === 'live') state.mode = p.get('mode');
    if (num('range')) state.range = num('range');
    if (num('from')) state.from = num('from');
    if (num('to')) state.to = num('to');
    if (num('every')) state.refresh = num('every');
    if (p.has('queue')) state.queue = num('queue');
    if (p.has('itl')) state.itlMs = num('itl');
    if (p.has('att')) state.attPct = num('att');
    if (num('ahead')) state.horizon = num('ahead');
    var ov = {}, any = false;
    p.forEach(function (v, k) { if (k.indexOf('set.') === 0) { ov[k.slice(4)] = v; any = true; } });
    if (state.template && (any || p.has('tpl'))) state.overrides[state.template] = ov;
  }
  function saveState() {
    try { localStorage.setItem(STORE_KEY, JSON.stringify(state)); } catch (e) { /* ignore */ }
    var p = new URLSearchParams();
    if (state.context) p.set('context', state.context);
    if (state.cluster) p.set('cluster', state.cluster);
    if (state.model) p.set('model', state.model);
    if (state.cluster && state.ns[state.cluster]) p.set('ns', state.ns[state.cluster]);
    if (state.template) p.set('tpl', state.template);
    p.set('mode', state.mode);
    if (state.mode === 'live') { p.set('range', state.range); p.set('every', state.refresh); }
    else { if (state.from) p.set('from', state.from); if (state.to) p.set('to', state.to); }
    if (state.queue != null) p.set('queue', state.queue);
    if (state.itlMs != null) p.set('itl', state.itlMs);
    if (state.attPct != null) p.set('att', state.attPct);
    p.set('ahead', state.horizon);
    var ov = currentOverrides();
    Object.keys(ov).sort().forEach(function (k) { p.set('set.' + k, ov[k]); });
    history.replaceState(null, '', '#' + p.toString());
  }
  // The parameter values set for a template: a saved context's own when the page shows one,
  // else this browser's for the unsaved selection.
  function overridesFor(tpl) {
    var x = savedContext();
    if (x) return (x.parameters && x.parameters[tpl]) || {};
    return state.overrides[tpl] || {};
  }
  function currentOverrides() { return state.template ? overridesFor(state.template) : {}; }
  function setOverrides(o) { if (state.template) setOverridesFor(state.template, o); }
  function setOverridesFor(tpl, o) {
    var x = savedContext();
    if (!x) { state.overrides[tpl] = o; saveState(); return; }
    x.parameters = Object.assign({}, x.parameters || {});
    x.parameters[tpl] = o;
    api('/api/contexts/parameters', { name: x.name, template: tpl, parameters: o })
      .then(function (r) { contexts = r.contexts || contexts; renderSaved(); })
      .catch(function (e) { showError('Cannot save the values with context ' + x.name + ': ' + e.message); });
  }

  // Server-side lists and the latest data.
  var clusters = [], models = [], templates = [], prom = null;
  var contexts = [];              // the saved contexts, from /api/contexts
  var modelScope = '';          // where the last pool search looked: a namespace, or '' for all
  var modelSeq = 0;             // the latest pool search: an older answer is dropped
  var data = null;             // the last good /api/timeline answer
  var dataKey = null;          // the model it belongs to
  var inflight = null, seq = 0, refreshTimer = null, promReady = false;

  function templateParam(name) {
    var t = templates.find(function (x) { return x.name === state.template; });
    return t && t.parameters ? t.parameters[name] : undefined;
  }
  function serverValue(name) {
    if (data && data.values) {
      var v = data.values.find(function (x) { return x.name === name; });
      if (v) return v.value;
    }
    return templateParam(name);
  }
  // Effective SLO settings: the user's choice, else what the template says.
  function slo() {
    var num = function (v, d) { var n = parseFloat(v); return isFinite(n) ? n : d; };
    return {
      queue: state.queue != null ? state.queue : num(templateParam('slo.queue'), 0.5),
      itlMs: state.itlMs != null ? state.itlMs : num(templateParam('slo.itl'), 0.05) * 1000,
      attPct: state.attPct != null ? state.attPct : num(templateParam('slo.attainment'), 0.95) * 100
    };
  }

  // ---------- UI: loading, banner ----------
  // A load the user asked for shows the progress bar. A background refresh only turns the
  // refresh icon, and the page updates in place.
  function setLoading(on, background) {
    if (background) { $('btn-refresh').classList.toggle('spinning', on); return; }
    $('progress').classList.toggle('on', on);
  }
  function showError(msg) {
    $('banner-text').textContent = msg instanceof Error ? msg.message : String(msg);
    $('banner').hidden = false;
  }
  function hideError() { $('banner').hidden = true; }
  function showEmpty(title, text) {
    var e = $('empty');
    clear(e);
    append(e, [el('h2', { text: title }), text ? el('p', { text: text }) : null]);
    e.hidden = false;
    $('content').hidden = true;
  }

  // ---------- selectors ----------
  function fillSelect(sel, items, value, placeholder) {
    clear(sel);
    if (!items.length) {
      sel.appendChild(el('option', { value: '', text: placeholder }));
      sel.disabled = true;
      return;
    }
    sel.disabled = false;
    items.forEach(function (it) { sel.appendChild(el('option', { value: it.value, text: it.label, title: it.title })); });
    sel.value = value;
  }
  // A selector with a blank first choice: picking it stops the page until something is
  // picked. With nothing to list, the placeholder alone, disabled.
  function fillChoice(sel, items, value, blank, placeholder) {
    if (!items.length) { fillSelect(sel, [], '', placeholder); return; }
    fillSelect(sel, [{ value: '', label: blank }].concat(items), value || '');
  }
  // A namespace list: all of them (blank), those the user may list, the one asked for when
  // it is not among them, and Other, which asks for a name. `scope` is where the server
  // searched when it could not search all of them.
  var OTHER_NS = '\u0000other';
  // `blank` labels the empty choice: all namespaces (or the user's own) unless given.
  function fillNamespaces(sel, names, value, scope, blank) {
    var items = names.slice();
    if (value && items.indexOf(value) < 0) items.push(value);
    items.sort();
    clear(sel);
    sel.disabled = false;
    sel.appendChild(el('option', { value: '', text: blank || (scope ? 'Only ' + scope + ' (yours)' : 'All namespaces') }));
    items.forEach(function (n) { sel.appendChild(el('option', { value: n, text: n })); });
    sel.appendChild(el('option', { value: OTHER_NS, text: 'Other namespace…' }));
    sel.value = value || '';
  }
  // Other namespace…: the name typed, or null when cancelled (the list goes back).
  function otherNamespace(sel, current) {
    if (sel.value !== OTHER_NS) return sel.value;
    var v = window.prompt('The namespace to search for models:', current || '');
    v = v == null ? null : v.trim();
    if (v == null || v === current) { sel.value = current || ''; return null; }
    if (v && ![].some.call(sel.options, function (o) { return o.value === v; })) sel.insertBefore(el('option', { value: v, text: v }), sel.lastChild);
    sel.value = v;
    return v;
  }
  // What is still to pick before there is anything to show, as a title and a sentence.
  function missingChoice() {
    if (!state.cluster) return ['Pick a cluster', 'Choose a cluster in the context bar, or open a saved context.'];
    if (!state.model) return ['Pick a model', 'Choose the model to watch on ' + state.cluster + '.'];
    if (!state.template) return ['Pick a scaling template', 'Choose the KEDA template to replay against ' + state.model.slice(state.model.indexOf('/') + 1) + '.'];
    return null;
  }
  // A LeaderWorkerSet's replica is a group of pods, and its GPUs are the group's.
  function gpuUnit(r) {
    var g = r.gpusPerPod + ' GPU' + (r.gpusPerPod === 1 ? '' : 's');
    return r.groupSize > 1 ? g + ' per group of ' + r.groupSize + ' pods' : g + ' per pod';
  }
  function fmtGpus(n, more) { return fmtInt(n) + (more ? ' more' : '') + ' GPU' + (n === 1 ? '' : 's'); }
  // What the recommendation does to the GPUs: g is a role's or the model's `gpus`.
  function gpuChange(g) {
    return g.change < 0 ? 'saves ' + fmtGpus(-g.change) : g.change > 0 ? 'needs ' + fmtGpus(g.change, true) : 'no GPU change';
  }
  function gpuLine(g) {
    return g.change ? fmtInt(g.current) + ' → ' + fmtGpus(g.recommended) + ', ' + gpuChange(g) : fmtGpus(g.current) + ', no change';
  }
  function workloadName(r) {
    return (r.kind && r.kind !== 'Deployment' ? r.kind + ' ' : '') + r.deployment + (r.owner ? ' of DisaggregatedSet ' + r.owner : '');
  }
  function modelKey(m) { return m.namespace + '/' + m.name; }
  // A model as the page shows it: its llm-d.ai/model value, with its namespace only when
  // another model in `list` has the same name.
  function modelName(m, list) {
    var twin = (list || []).some(function (o) { return o !== m && o.name === m.name; });
    return m.name + (twin ? ' (' + m.namespace + ')' : '');
  }
  // What fronts a model, in words: its Coordinators, and each InferencePool with the role
  // it serves and its EPP.
  function frontOf(m) {
    var pools = (m.pools || []).map(function (p) { return p.name + (p.role ? ' (' + p.role + ')' : '') + ', EPP ' + (p.epp || 'not named'); });
    var cos = m.coordinators || [];
    var out = (cos.length ? (cos.length === 1 ? 'Coordinator ' : 'Coordinators ') + cos.join(', ') + '; ' : '')
      + (pools.length ? (pools.length === 1 ? 'InferencePool ' : 'InferencePools ') + pools.join('; ') : 'No InferencePool or EPP in front of it');
    return (m.workloads ? m.workloads + '; ' : '') + out;
  }
  function currentModel() { return models.find(function (m) { return modelKey(m) === state.model; }) || null; }
  // The model an InferencePool (namespace/name, from before models) serves: the one whose
  // pools, Coordinators or name carry that name.
  function modelOfPool(list, key) {
    var i = key.indexOf('/'), ns = key.slice(0, i), name = key.slice(i + 1);
    var mine = list.filter(function (m) {
      return m.namespace === ns && (m.name === name || (m.coordinators || []).indexOf(name) >= 0
        || (m.pools || []).some(function (p) { return p.name === name; }));
    });
    return mine.length === 1 ? mine[0] : null;
  }
  function enc(v) { return encodeURIComponent(v); }

  // ---------- contexts ----------
  // A context names a cluster (a kube context), a model, the Prometheus to read (the
  // cluster's when it has none of its own) and a template. Picking one fills the selectors;
  // changing the cluster, namespace or model by hand leaves it. One saved before models
  // names an InferencePool (`pool`) until the server rewrites it with the model.
  function savedContext(name) {
    name = name === undefined ? state.context : name;
    return contexts.find(function (x) { return x.name === name; }) || null;
  }
  // A context as a tip: its name, then one setting per row (label TAB value).
  function describeContext(x) {
    return [x.name].concat([['Cluster', x.cluster], ['Namespace', x.namespace],
      x.model ? ['Model', x.model] : ['InferencePool', x.pool + ' (the model it serves, once opened)'],
      ['Prometheus', x.prometheus || 'the cluster\'s'],
      ['Template', x.template || 'the one the page shows']].map(function (r) { return r[0] + '\t' + r[1]; })).join('\n');
  }
  // The page's selection as the same tip, when it is no saved context: what the bar shows,
  // with what fronts the model and the Prometheus the last answer used.
  function describeSelection() {
    var m = currentModel(), st = (data && data.model) || {};
    if (!state.cluster) return 'Pick a context, or create one with the button next to this list.';
    return ['Unsaved selection'].concat([['Cluster', state.cluster], ['Namespace', m ? m.namespace : state.ns[state.cluster] || 'all'],
      ['Model', m ? m.name : 'none picked'],
      m ? ['In front', frontOf(m)] : null,
      ['Prometheus', st.prometheus || (prom && prom.selected ? prom.selected.describe : 'none chosen yet')],
      ['Template', state.template || 'none picked']].filter(Boolean).map(function (r) { return r[0] + '\t' + r[1]; }))
      .concat(['The button next to this list saves it as a context.']).join('\n');
  }
  function renderSaved() {
    var sel = $('sel-context');
    // Patched, not rebuilt: a refresh leaves the list open when it is.
    patchChildren(sel, el('select', null, el('option', { value: '', text: contexts.length ? 'No context' : 'No saved context' }),
      contexts.map(function (x) { return el('option', { value: x.name, text: x.name, title: describeContext(x) }); })));
    sel.value = savedContext() ? state.context : '';
    var cur = savedContext();
    sel.title = cur ? describeContext(cur) : describeSelection();
  }
  // Point the selectors at a context. False when its cluster is not in kubectl's.
  function applyContext(x) {
    state.context = x.name;
    if (clusters.indexOf(x.cluster) < 0) {
      showError('Context ' + x.name + ' is on cluster ' + x.cluster + ', which kubectl does not have.');
      state.context = null;
      return false;
    }
    state.cluster = x.cluster;
    state.ns[x.cluster] = x.namespace;
    state.model = x.model ? x.namespace + '/' + x.model : null;
    wantPool = x.model ? null : x.namespace + '/' + x.pool;
    if (x.template && templates.some(function (t) { return t.name === x.template; })) state.template = x.template;
    $('sel-cluster').value = state.cluster;
    $('sel-template').value = state.template;
    return true;
  }
  function contextPicked(name) {
    var x = savedContext(name);
    data = null;
    if (!x) {               // back to an unsaved selection: the cluster's Prometheus
      state.context = null; renderSaved(); saveState();
      promReady = false;
      loadProm(state.cluster).then(function () { if (promReady) loadTimeline(); else openProm(); }).catch(showError);
      return;
    }
    hideError();
    if (!applyContext(x)) { renderSaved(); return; }
    renderSaved(); saveState();
    clusterChanged();
  }
  // A selector changed by hand: the page no longer shows the context. True when it did.
  function leaveContext() {
    if (!state.context) return false;
    state.context = null;
    renderSaved();
    return true;
  }

  // ---------- context manager ----------
  // The saved contexts on the left; on the right, the one being edited, or a new one filled
  // in from the page. Each list below the form loads for the cluster picked in it.
  var CM_NO_NS = 'Pick a namespace';
  var cm = { editing: null, models: [], prom: null, promChoice: null, backend: 'mimir', modelSeq: 0, promSeq: 0, nsSeq: 0, topoSeq: 0, authError: null, recommended: '', reqs: {} };
  function openContexts(name) {
    var dlg = $('ctx-dialog');
    if (!dlg.open) { if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', ''); }
    editContext(name === undefined ? state.context : name);
    api('/api/contexts').then(function (r) { contexts = r.contexts || []; renderSaved(); renderContextList(); }).catch(cmError);
  }
  function renderContextList() {
    var ul = $('ctx-items');
    clear(ul);
    if (!contexts.length) ul.appendChild(el('li', { class: 'ctx-empty', text: 'No context yet. The form starts from the model the page shows.' }));
    contexts.forEach(function (x) {
      ul.appendChild(el('li', null, el('button', {
        type: 'button', class: 'ctx-item', 'aria-current': String(cm.editing === x.name), title: describeContext(x) + '\nDouble-click to open it.',
        onclick: function () { editContext(x.name); },
        ondblclick: function () { $('ctx-dialog').close(); contextPicked(x.name); }
      }, el('b', null, x.name, x.name === state.context ? el('span', { class: 'tag', text: 'open' }) : null),
        el('small', { text: x.cluster + ' · ' + (x.model || 'InferencePool ' + x.pool) }))));
    });
  }
  function cmError(e) {
    var p = $('ctx-error');
    p.classList.remove('form-ok');
    p.textContent = e instanceof Error ? e.message : String(e);
    p.hidden = false;
  }
  function cmNote(text) {
    var p = $('ctx-error');
    p.classList.add('form-ok');
    p.textContent = text;
    p.hidden = false;
  }
  function editContext(name) {
    var x = savedContext(name), p = currentModel();
    cm.editing = x ? x.name : null;
    cm.promChoice = null;
    // Mimir by default; a context saved with a plain Prometheus opens on Prometheus, and so
    // does one that reads the cluster's default when that is not a Mimir (see cmProm).
    cm.backend = x && x.prometheus && !x.mimir ? 'prometheus' : 'mimir';
    cm.backendPicked = false;
    $('ctx-tenant').value = (x && x.tenant) || '';
    renderBackend();
    $('ctx-error').hidden = true;
    renderContextList();
    var f = x || { name: p ? p.name : '', cluster: state.cluster, namespace: p ? p.namespace : (state.ns[state.cluster] || ''),
      model: p ? p.name : '', template: state.template };
    $('ctx-name').value = f.name;
    fillSelect($('ctx-cluster'), clusters.map(function (c) { return { value: c, label: c }; }), f.cluster, 'No cluster');
    cm.recommended = '';
    cm.reqs = {};
    cmTemplates(f.template || '');
    cm.namespaces = [];
    fillNamespaces($('ctx-ns'), [], f.namespace || '', '', CM_NO_NS);
    $('ctx-delete').hidden = !x;
    $('ctx-open').textContent = x && x.name === state.context ? 'Save and reopen' : 'Save and open';
    cm.ns = f.namespace || '';
    cmCluster({ namespace: f.namespace, name: f.model, pool: f.model ? null : f.pool });
  }
  function cmCluster(want) {
    var cluster = $('ctx-cluster').value, my = ++cm.nsSeq;
    cm.authError = null;
    $('ctx-error').hidden = true;
    // Expired credentials make every list below fail: say so first, and why.
    api('/api/auth?cluster=' + enc(cluster)).then(function (r) {
      if (my !== cm.nsSeq || r.ok) return;
      cm.authError = r.message;
      cmError(r.message);
    }).catch(function () { /* the lists below report their own errors */ });
    api('/api/namespaces?cluster=' + enc(cluster)).then(function (r) {
      if (my !== cm.nsSeq) return;
      cm.namespaces = r.namespaces || [];
      fillNamespaces($('ctx-ns'), cm.namespaces, $('ctx-ns').value, '', CM_NO_NS);
    }).catch(function () { /* the list then holds what is asked for, and Other */ });
    cmModels(want);
    cmProm();
  }
  function cmModels(want) {
    var cluster = $('ctx-cluster').value, ns = $('ctx-ns').value, my = ++cm.modelSeq;
    // Search one namespace of one cluster only: across all of them is slow, and rarely meant.
    if (!cluster || !ns) {
      cm.models = [];
      fillSelect($('ctx-model'), [], '', cluster ? 'Pick a namespace first' : 'Pick a cluster first');
      $('ctx-front').textContent = '';
      cmTopology(null);
      return;
    }
    fillSelect($('ctx-model'), [], '', 'Looking for models…');
    $('ctx-front').textContent = '';
    api('/api/models?cluster=' + enc(cluster) + '&namespace=' + enc(ns)).then(function (r) {
      if (my !== cm.modelSeq) return;
      cm.models = r.models || [];
      // A context saved before models names the pool: the model it serves.
      var was = want && !want.name && want.pool ? modelOfPool(cm.models, want.namespace + '/' + want.pool) : null;
      var key = was ? modelKey(was) : want && want.name ? want.namespace + '/' + want.name : null;
      var found = key && cm.models.some(function (m) { return modelKey(m) === key; });
      fillSelect($('ctx-model'), cm.models.map(function (m) { return { value: modelKey(m), label: modelName(m, cm.models) }; }),
        found ? key : cm.models.length ? modelKey(cm.models[0]) : '', ns ? 'No model in ' + ns : 'No model found');
      var lost = want && want.pool && !was ? 'No model on ' + cluster + ' is behind InferencePool ' + want.namespace + '/' + want.pool + ' any more.'
        : key && !found ? 'Model ' + key.slice(key.indexOf('/') + 1) + ' is not in ' + want.namespace + ' on ' + cluster + ' any more.' : null;
      cmFront(lost);
    }).catch(function (e) {
      if (my !== cm.modelSeq) return;
      cm.models = [];
      fillSelect($('ctx-model'), [], '', 'Cannot list the models');
      cmTopology(null);
      cmError(cm.authError || e);
    });
  }
  function cmFront(warning) {
    var m = cm.models.find(function (x) { return modelKey(x) === $('ctx-model').value; });
    // What fronts it is in the facts below; the hint keeps what discovery says about it.
    $('ctx-front').textContent = warning || (m ? (m.notes || []).map(function (n) { return n.charAt(0).toUpperCase() + n.slice(1) + '.'; }).join(' ') : '');
    cmTopology(m || null);
  }
  // The template list: the one the model fits marked, and those whose requirements it
  // does not meet.
  function cmTemplates(value) {
    fillSelect($('ctx-template'), [{ value: '', label: 'None: keep the one the page shows' }].concat(
      templates.map(function (t) {
        var q = cm.reqs[t.name];
        var tag = t.name === cm.recommended ? ' (recommended)' : q && q.met === false ? ' (requirements not met)' : '';
        return { value: t.name, label: t.name + tag,
          title: t.description + (q && q.problems.length ? '\nNot met: ' + q.problems.join('; ') + '.' : '') };
      })), value, '');
    cmTemplateHint();
  }
  function cmTemplateHint() {
    var r = cm.recommended, v = $('ctx-template').value, q = cm.reqs[v], out = [];
    if (q && q.met === false) out.push('This model does not meet its requirements: ' + q.problems.join('; ') + '.');
    else if (q && Object.keys(q.set || {}).length) out.push('Set ' + Object.keys(q.set).map(function (k) { return k + '=' + q.set[k]; }).join(', ') + ' to match the EPP.');
    if (r) out.push(v === r ? 'Recommended for this model.' : 'Recommended for this model: ' + r + '.');
    $('ctx-tpl-hint').textContent = out.join(' ');
  }
  // What the picked model is: prefill/decode or not, and run as what; the InferencePools in
  // front of it; Flow Control; what sends prefill its work. The template that fits it is
  // marked in the list.
  function cmTopology(p) {
    var box = $('ctx-topology'), my = ++cm.topoSeq;
    clear(box);
    box.hidden = !p;
    if (cm.recommended || Object.keys(cm.reqs).length) { cm.recommended = ''; cm.reqs = {}; cmTemplates($('ctx-template').value); }
    if (!p) return;
    // A saved context's parameter values count in the requirements, on its own cluster.
    var x = savedContext(cm.editing), use = x && x.cluster === $('ctx-cluster').value ? '&use=' + enc(x.name) : '';
    box.appendChild(el('dt', { text: 'Model' }));
    box.appendChild(el('dd', { text: 'Reading its workloads and EPPs…' }));
    api('/api/topology?cluster=' + enc($('ctx-cluster').value) + '&namespace=' + enc(p.namespace) + '&model=' + enc(p.name) + use).then(function (t) {
      if (my !== cm.topoSeq) return;
      renderTopology(t);
      cm.recommended = t.recommended || '';
      cm.reqs = t.templates || {};
      cmTemplates($('ctx-template').value);
    }).catch(function (e) {
      if (my !== cm.topoSeq) return;
      clear(box);
      box.appendChild(el('dt', { text: 'Model' }));
      box.appendChild(el('dd', { text: 'Cannot read it: ' + (e instanceof Error ? e.message : String(e)) }));
    });
  }
  function renderTopology(t) {
    var box = $('ctx-topology');
    var roles = Object.keys(t.roles || {});
    var fc = t.flowControl === true ? 'On' : t.flowControl === false ? 'Off' : 'Unknown';
    var cos = t.coordinators || [];
    var routing = { coordinator: (cos.length > 1 ? 'Coordinators ' : 'Coordinator ') + cos.join(', '), proxy: 'Routing proxy on the decode pods',
      direct: 'Direct: the EPP picks one model server', unknown: 'Unknown' }[t.routing] || t.routing;
    var rows = [
      ['P/D', t.disaggregated ? 'Yes, as ' + t.workloads : 'No' + (roles.length ? ': ' + roles.join(', ') + ' as ' + t.workloads : ': no role workload found')],
      ['InferencePools', (t.pools || []).length ? t.pools.map(function (p) { return p.name + (p.role ? ' (' + p.role + ')' : ''); }).join(', ') : 'None',
        (t.pools || []).length ? 'EPPs ' + t.pools.map(function (p) { return p.epp || 'not named'; }).join(', ') : 'No InferencePool or EPP picks its pods: the EPP signals read nothing'],
      ['Flow Control', fc, t.flowControlNote],
      ['Routing', routing, t.routingNote],
      ['Recommended', t.recommended || 'None', t.why, t.caveat]
    ];
    clear(box);
    rows.filter(Boolean).forEach(function (r) {
      box.appendChild(el('dt', { text: r[0] }));
      box.appendChild(el('dd', null, el('span', { text: r[1] }),
        r[2] ? el('small', { text: r[2].charAt(0).toUpperCase() + r[2].slice(1) + (/[.)]$/.test(r[2]) ? '' : '.') }) : null,
        r[3] ? el('small', { class: 'ctx-caveat', text: r[3] }) : null));
    });
  }
  function cmProm() {
    var cluster = $('ctx-cluster').value, my = ++cm.promSeq, box = $('ctx-prom-options');
    clear(box);
    box.appendChild(el('p', { class: 'hint', text: 'Looking for Mimir and Prometheus on ' + cluster + '…' }));
    $('ctx-prom-url').hidden = true;
    api('/api/prom?cluster=' + enc(cluster) + '&find=1').then(function (r) {
      if (my !== cm.promSeq) return;
      cm.prom = r;
      var x = savedContext(cm.editing);
      if (!cm.backendPicked && x && !x.prometheus && r.selected && !r.selected.own && !r.selected.mimir) {
        cm.backend = 'prometheus';
        renderBackend();
      }
      renderPromOptions();
    }).catch(function (e) {
      if (my !== cm.promSeq) return;
      cm.prom = { selected: null, candidates: [] };
      renderPromOptions();
      cmError(e);
    });
  }
  // The metrics backend: Grafana Mimir (the default) or a plain Prometheus (or Thanos,
  // VictoriaMetrics). Each lists only its own endpoints; Mimir also takes a tenant.
  function renderBackend() {
    var mimir = cm.backend === 'mimir';
    document.querySelectorAll('[data-backend]').forEach(function (b) { b.setAttribute('aria-pressed', String(b.dataset.backend === cm.backend)); });
    $('ctx-backend-hint').textContent = mimir
      ? 'Grafana Mimir stores what Prometheus sends it with remote_write, and serves the query API under /prometheus.'
      : 'A Prometheus, Thanos or VictoriaMetrics query endpoint.';
    $('ctx-url').placeholder = mimir ? 'https://mimir.example.com' : 'https://prometheus.example.com';
    $('ctx-url').setAttribute('aria-label', mimir ? 'Mimir query URL' : 'Prometheus query URL');
  }
  function setBackend(b) {
    cm.backendPicked = true;
    if (b === cm.backend) return;
    cm.backend = b;
    cm.promChoice = null;
    renderBackend();
    renderPromOptions();
  }
  // The context's own endpoint (when it has one on this cluster), the cluster's default,
  // the others discovery finds, and a URL: those of the backend picked.
  function renderPromOptions() {
    var box = $('ctx-prom-options'), r = cm.prom || {}, x = savedContext(cm.editing);
    var mimir = cm.backend === 'mimir', what = mimir ? 'Mimir' : 'Prometheus';
    var own = x && x.cluster === $('ctx-cluster').value && x.prometheus && !!x.mimir === mimir ? x.prometheus : null;
    var sel = r.selected && !r.selected.own && !!r.selected.mimir === mimir ? r.selected : null;
    var dflt = sel ? sel.describe : null;
    var opts = [];
    if (own) opts.push({ value: 'keep', label: own, sub: 'This context\'s own' });
    if (dflt) opts.push({ value: 'default', label: dflt, sub: 'The cluster\'s default' });
    else if (!r.selected && !mimir) opts.push({ value: 'default', label: 'None chosen yet', sub: 'The cluster\'s default: the page asks for one when it opens the context' });
    (r.candidates || []).forEach(function (c) {
      if (!!c.mimir !== mimir || c.describe === dflt || c.describe === own) return;
      opts.push({ value: 'cand:' + c.index, label: c.describe, sub: 'Found: ' + c.source });
    });
    opts.push({ value: 'url', label: 'Another URL', sub: 'A ' + what + ' the advisor did not find' });
    var want = cm.promChoice || (own ? 'keep' : opts[0].value);
    if (!opts.some(function (o) { return o.value === want; })) want = opts[0].value;
    clear(box);
    if (opts.length === 1 && r.candidates) box.appendChild(el('p', { class: 'hint', text: 'No ' + what + ' found on ' + $('ctx-cluster').value + '. Enter its URL.' }));
    opts.forEach(function (o) {
      box.appendChild(el('label', { class: 'prom-cand' },
        el('input', { type: 'radio', name: 'ctx-prom', value: o.value, checked: o.value === want,
          onchange: function () { cm.promChoice = o.value; promChoiceChanged(o.value); } }),
        el('span', null, o.label, el('small', { text: o.sub }))));
    });
    promChoiceChanged(want);
  }
  function promChoiceChanged(v) {
    $('ctx-prom-url').hidden = v !== 'url';
    // The cluster's default carries its own tenant; any other Mimir takes the one given here.
    $('ctx-tenant-row').hidden = cm.backend !== 'mimir' || v === 'default';
  }
  function saveContext(open) {
    var name = $('ctx-name').value.trim();
    var p = cm.models.find(function (x) { return modelKey(x) === $('ctx-model').value; });
    if (!name) { cmError('Give the context a name.'); $('ctx-name').focus(); return; }
    if (!p) { cmError('Pick a model.'); return; }
    var choice = (document.querySelector('input[name="ctx-prom"]:checked') || {}).value || 'default';
    var prometheus = choice, mimir = cm.backend === 'mimir';
    var tenant = mimir ? $('ctx-tenant').value.trim() : '';
    if (choice.indexOf('cand:') === 0) prometheus = { index: +choice.slice(5), tenant: tenant };
    if (choice === 'keep' && mimir) prometheus = { keep: true, tenant: tenant };
    if (choice === 'url') {
      var url = $('ctx-url').value.trim();
      if (!url) { cmError('Enter the ' + (mimir ? 'Mimir' : 'Prometheus') + ' URL.'); $('ctx-url').focus(); return; }
      prometheus = { url: url, token: $('ctx-token').checked, insecure: $('ctx-insecure').checked, tenant: tenant,
        backend: cm.backend };
    }
    var previous = cm.editing, wasOpen = !!previous && previous === state.context;
    // A new context of the model the page shows takes the values set for it in this browser.
    var own = !previous && !state.context && $('ctx-cluster').value === state.cluster && modelKey(p) === state.model;
    ['ctx-save', 'ctx-open'].forEach(function (id) { $(id).disabled = true; });
    api('/api/contexts', { name: name, previous: previous, cluster: $('ctx-cluster').value, namespace: p.namespace, model: p.name,
      template: $('ctx-template').value || null, prometheus: prometheus,
      parameters: own ? state.overrides : undefined }).then(function (r) {
      contexts = r.contexts || [];
      if (wasOpen) state.context = r.saved;       // renamed while open
      editContext(r.saved);
      renderSaved();
      if (open || wasOpen) { if (open) $('ctx-dialog').close(); contextPicked(r.saved); }
      cmNote('Saved ' + r.saved + '.');
    }).catch(cmError).then(function () { ['ctx-save', 'ctx-open'].forEach(function (id) { $(id).disabled = false; }); });
  }
  function deleteContext() {
    var x = savedContext(cm.editing);
    if (!x) return;
    var open = x.name === state.context;
    if (!window.confirm('Delete the context ' + x.name + '?' + (open ? ' The page keeps showing ' + (x.model || 'InferencePool ' + x.pool) + '.' : ''))) return;
    api('/api/contexts/remove', { name: x.name }).then(function (r) {
      contexts = r.contexts || [];
      if (open) contextPicked('');
      editContext(contexts.length ? contexts[0].name : null);
      renderSaved();
      cmNote('Deleted ' + x.name + '.');
    }).catch(cmError);
  }
  // Factory settings: no context, no Prometheus per cluster, no remembered namespace.
  function openReset() {
    $('reset-error').hidden = true;
    $('reset-contexts').textContent = contexts.length
      ? 'every saved context: ' + contexts.map(function (x) { return x.name; }).join(', ')
      : 'every saved context (there are none now)';
    var dlg = $('reset-dialog');
    if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');
    $('reset-cancel').focus();     // the safe choice first
  }
  function submitReset(ev) {
    ev.preventDefault();
    $('reset-confirm').disabled = true;
    api('/api/contexts/reset', {}).then(function (r) {
      contexts = r.contexts || [];
      // Factory settings: every selector blank, nothing remembered.
      state.context = null; state.ns = {};
      state.cluster = ''; state.model = ''; state.template = '';
      data = null;
      $('sel-cluster').value = ''; $('sel-template').value = '';
      saveState(); renderSaved();
      $('reset-dialog').close();
      $('ctx-dialog').close();
      hideError();
      clusterChanged();
    }).catch(function (e) {
      $('reset-error').textContent = e.message; $('reset-error').hidden = false;
    }).then(function () { $('reset-confirm').disabled = false; });
  }
  // ---------- template details ----------
  // The template filled in for the page's model: its scalers with the model's names and
  // the selection's values, the metrics they read, its parameters, and on top whether KEDA
  // runs ScaledObjects for the stack and whether they are in sync. Without a stack, the
  // template as written. The list on top picks another template to read.
  var tp = { pick: null, seq: 0 };
  function openTemplates(name) {
    var dlg = $('tpl-dialog');
    if (!dlg.open) { if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', ''); }
    showTemplate(name || state.template || (templates[0] && templates[0].name));
  }
  function showTemplate(name) {
    tp.pick = name;
    tplError(null);
    fillSelect($('tpl-pick'), templates.map(function (t) {
      return { value: t.name, label: t.name + (t.name === state.template ? ' (on the page)' : ''), title: t.description };
    }), name, 'No templates');
    // Alone, Close is the dialog's button; beside Use this template or Apply, it steps back.
    tp.pick = name;
    var p = currentModel(), x = savedContext();
    $('tpl-for').textContent = p ? 'for ' + (x ? 'context ' + x.name + ', ' : '') + state.cluster + ' · ' + modelName(p, models)
      : 'as written: pick a model on the page to fill it in';
    var page = $('tpl-page'), my = ++tp.seq;
    // The last answer for the same selection shows at once; the fresh one replaces it only
    // when it differs.
    var key = JSON.stringify([state.cluster, p ? modelKey(p) : '', name, p ? overridesFor(name) : null]);
    var seen = tp.cache && tp.cache.key === key ? tp.cache.text : null;
    tp.edits = {}; tp.resets = {};
    renderEditFoot();
    if (seen && page.getAttribute('data-key') !== key) showPage(JSON.parse(seen), key);
    else if (!seen) { clear(page); page.removeAttribute('data-key'); page.appendChild(el('p', { class: 'hint', text: 'Filling in the template…' })); }
    var req = p ? fetchFilled(name, overridesFor(name)) : api('/api/template?name=' + enc(name));
    req.then(function (r) {
      if (my !== tp.seq) return;
      var text = JSON.stringify(r);
      tp.cache = { key: key, text: text };
      if (text !== seen || page.getAttribute('data-key') !== key) showPage(r, key);
    }).catch(function (e) { if (my === tp.seq) { clear(page); page.removeAttribute('data-key'); renderIndex(); tplError(e); } });
  }
  function showPage(r, key) {
    var page = $('tpl-page');
    page.setAttribute('data-key', key);
    clear(page); page.appendChild(templatePage(r));
    tp.clicked = null;
    renderIndex();
  }
  // The template filled in with these values; for the page's template, the SLO settings
  // too, as the timeline sends them.
  function fetchFilled(name, ov) {
    var p = currentModel(), set = Object.assign({}, ov);
    if (name === state.template) {
      var sl = slo();
      ['slo.queue', 'slo.itl', 'slo.attainment'].forEach(function (k, i) {
        if (templateParam(k) !== undefined) set[k] = cleanFloat([sl.queue, sl.itlMs / 1000, sl.attPct / 100][i]);
      });
    }
    return api('/api/template', { cluster: state.cluster, namespace: p.namespace, model: p.name, template: name,
      use: state.context || undefined, set: set });
  }
  // ---- editing: values typed in the page wait for Apply; each row may be reset ----
  function pendingCount() { return Object.keys(tp.edits || {}).length + Object.keys(tp.resets || {}).length; }
  function renderEditFoot() {
    var n = pendingCount(), use = $('tpl-use');
    $('tpl-apply').hidden = !n; $('tpl-discard').hidden = !n;
    $('tpl-apply').textContent = n ? 'Apply ' + n + ' change' + (n === 1 ? '' : 's') : 'Apply';
    use.hidden = !!n || !tp.pick || tp.pick === state.template;
    $('tpl-close').classList.toggle('btn-ghost', !use.hidden || !!n);
  }
  // An input for one value: `key` is what --set names (a parameter, or keda.<scaler>.<field>).
  function editor(key, value, kind, label) {
    var opts = kind && kind.indexOf('enum:') === 0 ? kind.slice(5).split(',') : null;
    var cur = key in tp.edits ? tp.edits[key] : value;
    var input = opts ? el('select', { 'data-key': key, 'aria-label': label },
      opts.map(function (o) { return el('option', { value: o, text: o, selected: o === cur }); }))
      : el('input', { type: 'text', 'data-key': key, value: cur, 'aria-label': label, spellcheck: 'false', autocomplete: 'off',
        inputmode: kind === 'int' || kind === 'number' ? 'decimal' : null, size: Math.min(28, Math.max(6, String(cur).length + 2)) });
    if (key in tp.edits) input.classList.add('changed');
    var onEdit = function () {
      if (input.value === value) delete tp.edits[key]; else tp.edits[key] = input.value;
      input.classList.toggle('changed', key in tp.edits);
      renderEditFoot();
    };
    input.addEventListener(opts ? 'change' : 'input', onEdit);
    return input;
  }
  function resetButton(key, label) {
    var pending = tp.resets[key];
    return el('button', { type: 'button', class: 'btn btn-ghost btn-small', text: pending ? 'Undo reset' : 'Reset',
      title: pending ? 'Keep the value you set' : 'Go back to the value without yours: deployed, discovered or the template\'s',
      'aria-label': (pending ? 'Undo the reset of ' : 'Reset ') + label,
      onclick: function () {
        if (tp.resets[key]) delete tp.resets[key]; else { tp.resets[key] = true; delete tp.edits[key]; }
        this.textContent = tp.resets[key] ? 'Undo reset' : 'Reset';
        var row = this.closest('tr'), inp = row && row.querySelector('[data-key]');
        if (inp) { inp.disabled = !!tp.resets[key]; inp.classList.remove('changed'); }
        renderEditFoot();
      } });
  }
  function applyEdits() {
    var name = tp.pick, ov = Object.assign({}, overridesFor(name));
    Object.keys(tp.resets).forEach(function (k) { delete ov[k]; });
    Object.keys(tp.edits).forEach(function (k) { ov[k] = tp.edits[k]; });
    var my = ++tp.seq, btn = $('tpl-apply');
    btn.disabled = true; tplError(null);
    fetchFilled(name, ov).then(function (r) {
      if (my !== tp.seq) return;
      setOverridesFor(name, ov);
      tp.edits = {}; tp.resets = {};
      var v = $('tpl-view'), top = v.scrollTop, p = currentModel();
      var key = JSON.stringify([state.cluster, p ? modelKey(p) : '', name, ov]);
      tp.cache = { key: key, text: JSON.stringify(r) };
      showPage(r, key);
      v.scrollTop = top;
      renderEditFoot();
      if (name === state.template) loadTimeline();
    }).catch(function (e) { if (my === tp.seq) tplError(e); }).then(function () { btn.disabled = false; });
  }
  function discardEdits() {
    tp.edits = {}; tp.resets = {};
    $('tpl-page').querySelectorAll('[data-key]').forEach(function (inp) {
      inp.disabled = false; inp.classList.remove('changed');
    });
    showTemplate(tp.pick);
  }
  function tplError(e) {
    var p = $('tpl-error');
    p.textContent = e ? (e instanceof Error ? e.message : String(e)) : '';
    p.hidden = !e;
  }
  function chips(items) {
    return el('span', { class: 'tpl-chips' }, items.map(function (x) { return el('span', { class: 'tpl-chip', text: x }); }));
  }
  function tplTable(heads, rows) {
    return el('table', { class: 'tpl-table' },
      el('thead', null, el('tr', null, heads.map(function (h) { return el('th', { scope: 'col', text: h }); }))),
      el('tbody', null, rows));
  }
  function metricsTable(ms) {
    if (!ms.length) return el('p', { class: 'hint', text: 'No metric.' });
    var t = tplTable(['Metric', 'Produced by', 'Since', 'Meaning', 'Read by'], ms.map(function (m) {
      return el('tr', null,
        el('td', null, el('code', { text: m.name })),
        el('td', null, m.component || 'unknown', m.kind ? el('small', { text: m.kind }) : null),
        el('td', { text: m.since || '–' }),
        el('td', null, m.means || 'The advisor does not know this metric.',
          m.needs ? el('small', { text: 'Needs ' + m.needs + '.' }) : null),
        el('td', null, chips(m.used || [])));
    }));
    t.classList.add('tpl-metrics');
    return t;
  }
  function facts(rows) {
    return el('dl', { class: 'tpl-facts' }, rows.filter(Boolean).map(function (r) { return [el('dt', { text: r[0] }), el('dd', null, r[1])]; }));
  }
  function sourceBadge(src) { return el('span', { class: 'badge ' + src, title: SOURCES[src] || '', text: src }); }
  var SYNC = {
    'in-sync': ['in sync', 'The ScaledObject KEDA runs has this value.'],
    differs: ['differs', 'The ScaledObject KEDA runs has another value: the page replays this one, KEDA the deployed one.'],
    'not-deployed': ['–', 'No ScaledObject sets it as a value of its own: no ScaledObject scales its role, or the value sits inside a formula, which is compared as a whole.']
  };
  // On top: is there a ScaledObject for the model, and does it match the template filled in?
  function kedaStatus(k, r) {
    if (!k) return null;
    var names = function (rs) { return rs.map(function (x) { return x.scaledobject; }).join(', '); };
    var on = k.roles.filter(function (x) { return x.scaledobject; }), off = k.roles.filter(function (x) { return !x.scaledobject; });
    if (!k.listed) return el('div', { class: 'tpl-status warn' }, icon('warn'), el('div', null, el('b', { text: 'The ScaledObjects cannot be listed.' }),
      'KEDA may not be installed, or you may not read ScaledObjects in ' + r.selection.namespace + '.'));
    if (!k.deployed) return el('div', { class: 'tpl-status' }, icon('none'), el('div', null, el('b', { text: 'No KEDA ScaledObject is deployed for this model.' }),
      'Nothing scales ' + k.roles.map(function (x) { return x.workload; }).join(' or ') + ': the page shows what this template would do.'));
    if (k.inSync) return el('div', { class: 'tpl-status good' }, icon('good'), el('div', null, el('b', { text: 'KEDA is deployed and in sync.' }),
      'ScaledObject' + (on.length > 1 ? 's ' : ' ') + names(on) + ' match this template with these parameters: bounds, polling, triggers, formula, fallback and behavior.'));
    var items = [];
    k.roles.forEach(function (x) {
      if (!x.scaledobject) items.push(el('li', { text: capital(x.role) + ': no ScaledObject scales ' + x.workload + '.' }));
      else if (x.inSync) items.push(el('li', { text: capital(x.role) + ': ' + x.scaledobject + ' is in sync.' }));
      else items.push(el('li', null, capital(x.role) + ': ' + x.scaledobject + ' differs:', el('ul', null, x.diffs.map(function (d) { return el('li', { text: d }); }))));
    });
    return el('div', { class: 'tpl-status warn' }, icon('warn'), el('div', null,
      el('b', { text: 'KEDA is deployed but out of sync' + (off.length && !on.some(function (x) { return !x.inSync; }) ? ': a role has no ScaledObject.' : ' with this template and its parameters.') }),
      el('ul', null, items),
      k.instanceOf ? el('p', null, 'The ScaledObjects match the template ', el('button', { type: 'button', class: 'link-btn', text: k.instanceOf,
        onclick: function () { showTemplate(k.instanceOf); } }), ' instead.') : null));
  }
  // A heading the index lists: `short` is its entry, `dot` a status mark, `count` a badge.
  function section(tag, key, text, short, dot, count) {
    return el(tag, { id: 'tpl-s-' + key, 'data-index': short || text, 'data-dot': dot || null, 'data-count': count || null, text: text });
  }
  // The index on the right: the page's sections, the scalers under Scalers, and each
  // scaler's triggers under it.
  function renderIndex() {
    var ol = $('tpl-index'), parents = [];
    clear(ol);
    ol.removeAttribute('data-marked');
    $('tpl-page').querySelectorAll('[data-index]').forEach(function (h) {
      var a = el('a', { href: '#' + h.id, 'data-for': h.id, title: h.getAttribute('data-title') || null, onclick: function (e) {
        e.preventDefault();
        var calm = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
        $('tpl-view').scrollTo({ top: Math.max(0, h.offsetTop - 14), behavior: calm ? 'auto' : 'smooth' });
        tp.clicked = h.id;
        markIndex(h.id);
      } }, h.getAttribute('data-dot') ? el('span', { class: 'dot ' + h.getAttribute('data-dot'), 'aria-hidden': 'true' }) : null,
        el(h.hasAttribute('data-mono') ? 'code' : 'span', { text: h.getAttribute('data-index') }),
        h.getAttribute('data-count') ? el('span', { class: 'count', text: h.getAttribute('data-count') }) : null);
      // Sections, then scalers (h5), then their triggers: each under the last entry a level up.
      var level = +h.getAttribute('data-level') || (h.tagName === 'H5' ? 2 : 1), li = el('li', { 'data-level': level }, a);
      while (parents.length && parents[parents.length - 1].level >= level) parents.pop();
      var up = parents[parents.length - 1];
      if (up) (up.li.querySelector(':scope > ol') || up.li.appendChild(el('ol'))).appendChild(li);
      else ol.appendChild(li);
      parents.push({ level: level, li: li });
    });
    spyIndex();
  }
  function markIndex(id) {
    var ol = $('tpl-index');
    if (ol.getAttribute('data-marked') === id) return;     // scrolling within one section
    ol.setAttribute('data-marked', id);
    ol.querySelectorAll('a').forEach(function (a) { a.setAttribute('aria-current', String(a.getAttribute('data-for') === id)); });
  }
  // The section in view: the last heading above the top fifth of the view, or the last one
  // when the view is scrolled to its end. A section picked in the index stays marked while
  // its heading is in view, since the page may end before it reaches the top.
  function spyIndex() {
    var v = $('tpl-view'), hs = $('tpl-page').querySelectorAll('[data-index]');
    if (!hs.length) return;
    var picked = tp.clicked && document.getElementById(tp.clicked);
    if (picked && picked.offsetTop >= v.scrollTop - 20 && picked.offsetTop < v.scrollTop + v.clientHeight) { markIndex(picked.id); return; }
    var line = v.scrollTop + v.clientHeight / 5, cur = hs[0];
    hs.forEach(function (h) { if (h.offsetTop <= line) cur = h; });
    if (v.scrollTop + v.clientHeight >= v.scrollHeight - 2) cur = hs[hs.length - 1];
    markIndex(cur.id);
  }
  // One of a trigger's KEDA settings, beside its query: label, input, where it comes from.
  function triggerField(sc, f) {
    var key = f.parameter || f.key, label = sc.name + ' ' + f.trigger + ' ' + f.label;
    return el('div', { class: 'tpl-field', title: f.parameter ? 'Parameter ' + f.parameter : f.source === 'set' ? f.key : f.source === 'template' ? 'Written in the template' : f.source },
      el('span', { class: 'tpl-field-label', text: f.label }),
      el('div', { class: 'tpl-edit tpl-edit-row' }, editor(key, f.value, f.kind, label),
        sourceBadge(settingSource(f.source)), f.source === 'set' ? resetButton(key, label) : null));
  }
  function settingSource(src) { return src === 'KEDA default' || src === 'HPA default' || src === 'template' ? 'default' : src; }
  // A scaler's KEDA and HPA settings, by group; its triggers' sit with their queries. A
  // field the template writes as a parameter edits that parameter, which other fields may
  // share; any other is set on its own.
  function settingsTable(sc) {
    var rows = [], group = null;
    sc.settings.forEach(function (f) {
      if (f.group !== group) { group = f.group; rows.push(el('tr', { class: 'tpl-group' }, el('th', { colspan: 3, scope: 'colgroup', text: group }))); }
      var key = f.parameter || f.key;
      rows.push(el('tr', null,
        el('td', { text: f.label }),
        el('td', { class: 'tpl-edit' }, el('div', { class: 'tpl-edit-row' }, editor(key, f.value, f.kind, sc.name + ' ' + f.label),
          f.source === 'set' ? resetButton(key, sc.name + ' ' + f.label) : null)),
        el('td', null, sourceBadge(settingSource(f.source)),
          el('small', { text: f.parameter ? 'parameter ' + f.parameter : f.source === 'template' ? 'written in the template' : f.source === 'set' ? f.key : f.source }))));
    });
    var n = sc.settings.filter(function (f) { return f.source === 'set'; }).length;
    return el('details', { class: 'tpl-settings', 'data-key': 'settings-' + sc.name, open: n > 0 },
      el('summary', null, 'KEDA and HPA settings', n ? el('span', { class: 'tag', text: n + ' set' }) : null),
      el('table', { class: 'tpl-table' }, el('tbody', null, rows)));
  }
  function templatePage(t) {
    var cal = t.calibration || {}, filled = !!t.filled;
    var out = el('div', null,
      el('h3', null, t.name, cal.required ? el('span', { class: 'tag tag-warn', text: 'Calibration required' })
        : el('span', { class: 'tag tag-good', text: 'No calibration required' })),
      el('p', { text: t.description }));
    if (filled) {
      var ks = kedaStatus(t.keda, t), k = t.keda;
      ks.id = 'tpl-s-keda';
      ks.setAttribute('data-index', !k.listed ? 'KEDA: unknown' : !k.deployed ? 'KEDA: not deployed' : k.inSync ? 'KEDA: in sync' : 'KEDA: out of sync');
      ks.setAttribute('data-dot', !k.listed || !k.deployed ? 'none' : k.inSync ? 'good' : 'warn');
      out.insertBefore(ks, out.firstChild);
    }
    if (filled && t.modelMismatch) out.appendChild(el('div', { class: 'tpl-callout warn', text: 'This is ' + t.selection.label + ', but the template was calibrated for ' + t.model + ': measure the constants below again before trusting the replica counts.' }));
    out.appendChild(facts([t.source ? ['Source', el('code', { text: t.source })] : null,
      filled ? ['Model', t.selection.name + ' in ' + t.selection.namespace + (t.selection.pools.length ? ', behind ' + t.selection.pools.join(', ') : '')] : ['Roles', t.roles.join(', ')],
      t.model ? ['Calibrated for', t.model] : null,
      !filled && t.discovered.length ? ['Filled in by discovery', chips(t.discovered)] : null]));
    out.appendChild(section('h4', 'calibration', 'Calibration', null, cal.required ? 'warn' : 'good'));
    if (cal.required) {
      out.appendChild(el('div', { class: 'tpl-callout warn' },
        el('p', { text: 'Its constants were measured' + (t.model ? ' on ' + t.model : '') + '. Measure them again for another model, GPU or parallelism before trusting the replica counts:' }),
        tplTable(filled ? ['Parameter', 'Value', 'Default', 'How to measure it'] : ['Parameter', 'Default', 'How to measure it'], cal.parameters.map(function (c) {
          return el('tr', null, el('td', null, el('code', { text: c.parameter })),
            filled ? el('td', null, c.value, ' ', sourceBadge(c.source)) : null,
            el('td', { text: c.default }), el('td', { text: c.how }));
        }))));
    } else {
      out.appendChild(el('p', { text: 'No calibration required: its constants are targets for one replica, such as requests in flight, not measurements of a model on given hardware. The tuning recommendations on the page adjust them from what the stack does.' }));
    }
    out.appendChild(section('h4', 'scalers', 'Scalers'));
    (t.scalers || []).forEach(function (sc) {
      out.appendChild(section('h5', 'scaler-' + sc.name, capital(sc.name) + (filled ? ': ' + sc.workload + ', ' + sc.ready + ' of ' + sc.replicas + ' ready' : sc.role !== sc.name ? ' (role ' + sc.role + ')' : ''), capital(sc.name)));
      out.appendChild(facts([['Replicas', el('code', { text: sc.min + ' to ' + sc.max })],
        filled ? ['Polling', sc.polling + ' s'] : null,
        sc.formula ? ['Formula', el('code', { text: sc.formula })] : null,
        sc.terms.length ? ['It needs replicas for', el('ul', null, sc.terms.map(function (x) { return el('li', { text: x }); }))] : null,
        filled ? ['Scaling up', sc.scaleUp] : null, filled ? ['Scaling down', sc.scaleDown] : null,
        filled && sc.fallback ? ['Fallback', 'after ' + sc.fallback.failures + ' failed reads, ' + sc.fallback.replicas + ' replicas (' + sc.fallback.behavior + ')'] : null]));
      if (filled && sc.settings) out.appendChild(settingsTable(sc));
      sc.signals.forEach(function (g) {
        var editable = filled && g.settings && g.settings.length;
        var mine = editable ? g.settings.filter(function (f) { return f.source === 'set'; }).length : 0;
        // A trigger is in the index, under its scaler; a signal KEDA does not read is not.
        out.appendChild(el('div', g.kind === 'trigger' ? { class: 'tpl-signal', id: 'tpl-s-trigger-' + sc.name + '-' + g.name,
          'data-index': g.name, 'data-level': 3, 'data-mono': true, 'data-title': g.says, 'data-count': mine ? mine + ' set' : null } : { class: 'tpl-signal' },
          el('div', null, el('b', { text: g.name }), ' ', el('span', { class: 'meta', text: g.kind === 'trigger' ? 'KEDA trigger' + (g.threshold && !editable ? ', threshold ' + g.threshold : '') : 'read by the advisor only' }),
            ': ', g.says),
          g.explain ? el('p', { class: 'meta', text: g.explain }) : null,
          el('details', null, el('summary', { text: 'Query' }), el('code', { text: g.query })),
          editable ? el('div', { class: 'tpl-trigger-fields' }, g.settings.map(function (f) { return triggerField(sc, f); })) : null,
          g.metrics.length ? el('div', { class: 'meta' }, 'Reads ', chips(g.metrics)) : null));
      });
    });
    out.appendChild(section('h4', 'metrics', 'Metrics', 'Metrics (' + (t.metrics || []).length + ')'));
    out.appendChild(el('p', { class: 'hint', text: 'Every metric its signals and SLOs read. Since is the first release of the component that has the metric under this name.' }));
    out.appendChild(metricsTable(t.metrics || []));
    if ((t.slos || []).length) {
      out.appendChild(section('h4', 'slos', 'Service level'));
      out.appendChild(el('ul', null, t.slos.map(function (m) {
        return el('li', null, capital(m.says), m.role ? ' on ' + m.role : '', ': ', el('code', { text: m.histogram }),
          m.kind === 'distribution' ? ', shown as its quantiles' : [', under ', el('code', { text: m.threshold + (filled && m.unit === 's' ? ' s' : '') })],
          m.optional ? ' (left out when it has no series)' : '');
      })));
    }
    var drift = filled ? t.parameters.filter(function (p) { return p.sync === 'differs'; }).length : 0;
    out.appendChild(section('h4', 'parameters', 'Parameters', null, null, drift ? drift + ' differ' + (drift === 1 ? 's' : '') : null));
    if (filled) {
      var x = savedContext();
      out.appendChild(el('p', { class: 'hint', text: 'The values the page uses. ' + (x ? 'Those you set are saved with context ' + x.name + '.' : 'Those you set are kept in this browser; save the selection as a context to keep them with it.') + ' Change them in SLO and settings.' }));
      out.appendChild(tplTable(['Parameter', 'Value', 'Deployed', 'Meaning'], t.parameters.map(function (p) {
        var sy = SYNC[p.sync], isSlo = SLO_KEYS[p.name] && t.name === state.template;
        return el('tr', null, el('td', null, el('code', { text: p.name }), p.calibrate ? el('small', { text: 'calibrate' }) : null),
          el('td', { class: 'tpl-edit' },
            el('div', { class: 'tpl-edit-row' }, isSlo ? el('span', { text: p.value }) : editor(p.name, p.value, null, p.name),
              sourceBadge(p.source), p.source === 'set' && !isSlo ? resetButton(p.name, p.name) : null),
            isSlo ? el('small', { text: 'Set it in SLO and settings' })
              : p.default != null && p.default !== p.value ? el('small', { text: 'default ' + p.default }) : null),
          el('td', null, el('span', { class: 'sync ' + p.sync, title: sy[1], text: sy[0] }), p.sync === 'differs' ? el('small', { text: p.deployed }) : null),
          el('td', { text: p.doc }));
      })));
    } else {
      out.appendChild(tplTable(['Parameter', 'Default', 'Meaning'], t.parameters.map(function (p) {
        return el('tr', null, el('td', null, el('code', { text: p.name }), p.calibrate ? el('small', { text: 'calibrate' }) : null),
          el('td', { text: p.default }), el('td', { text: p.doc }));
      })));
    }
    if (filled && t.notes.length) out.appendChild(el('ul', { class: 'hint' }, t.notes.map(function (n) { return el('li', { text: n }); })));
    return out;
  }

  function loadProm(cluster) {
    var use = state.context;
    return api('/api/prom?cluster=' + enc(cluster) + (use ? '&use=' + enc(use) : '')).then(function (r) {
      if (cluster !== state.cluster || use !== state.context) return;
      prom = r; promReady = !!r.selected;
    });
  }

  function boot() {
    loadState();
    bindUI();
    renderToolbar();
    showEmpty('Loading', 'Reading the clusters and templates.');
    setLoading(true);
    Promise.all([api('/api/clusters'), api('/api/templates'), api('/api/contexts')]).then(function (r) {
      clusters = r[0].clusters || [];
      templates = r[1].templates || [];
      contexts = r[2].contexts || [];
      if (state.context && !(savedContext() && applyContext(savedContext()))) state.context = null;
      renderSaved();
      // Never picked: the current cluster and the first template. Picked blank: blank.
      if (state.cluster !== '' && clusters.indexOf(state.cluster) < 0) state.cluster = r[0].current || clusters[0] || '';
      if (state.template !== '' && !templates.some(function (t) { return t.name === state.template; })) state.template = templates.length ? templates[0].name : '';
      fillChoice($('sel-cluster'), clusters.map(function (c) { return { value: c, label: c }; }), state.cluster, 'No cluster', 'No clusters');
      fillChoice($('sel-template'), templates.map(function (t) { return { value: t.name, label: t.name, title: t.description }; }), state.template, 'No template', 'No templates');
      if (!clusters.length) { setLoading(false); showEmpty('No cluster', 'kubectl has no contexts: configure one and reload.'); return; }
      if (!templates.length) { setLoading(false); showEmpty('No templates', 'The advisor found no scaling templates.'); return; }
      return clusterChanged();
    }).catch(function (e) { setLoading(false); showError(e); showEmpty('Cannot reach the advisor', 'Check that scaling-advisor dashboard is still running.'); });
  }

  function clusterChanged() {
    var cluster = state.cluster, use = state.context;
    models = []; prom = null; promReady = false;
    if (!cluster) {
      fillSelect($('sel-model'), [], '', 'Pick a cluster first');
      fillSelect($('sel-ns'), [], '', 'Pick a cluster first');
      renderSaved(); saveState();
      loadTimeline();
      return Promise.resolve();
    }
    fillSelect($('sel-model'), [], '', 'Loading models');
    setLoading(true);
    loadNamespaces(cluster);
    var modelsP = loadModels(cluster);
    var promP = loadProm(cluster);
    return Promise.all([modelsP, promP]).then(function (r) {
      if (r[0] === false || cluster !== state.cluster) return false;
      // The context's model is gone: the cluster's Prometheus, not the context's.
      if (use && !state.context) return loadProm(cluster);
    }).then(function (r) {
      if (r === false || cluster !== state.cluster) return;
      saveState();
      if (!models.length) { setLoading(false); showNoModels(cluster); return; }
      if (missingChoice()) { setLoading(false); loadTimeline(); return; }
      if (!promReady) { setLoading(false); showEmpty('Choose a Prometheus', 'The advisor needs a Prometheus to read the signals from.'); openProm(); return; }
      loadTimeline();
    }).catch(function (e) { setLoading(false); showError(e); if (!data) showEmpty('Cannot read the cluster', 'See the message above.'); });
  }

  // The namespaces the user may list fill the list; Other takes any other.
  var namespaces = [];
  function renderNamespaces() {
    var asked = state.ns[state.cluster] || '';
    fillNamespaces($('sel-ns'), namespaces, asked, asked ? '' : modelScope);
    $('sel-ns').title = !asked && modelScope
      ? 'You may not list models in every namespace, so the advisor searched ' + modelScope + ', your namespace on this cluster. Pick another to search it.'
      : 'The namespace to search for models, or all of them.';
  }
  function loadNamespaces(cluster) {
    namespaces = [];
    api('/api/namespaces?cluster=' + encodeURIComponent(cluster)).then(function (r) {
      if (cluster !== state.cluster) return;
      namespaces = r.namespaces || [];
      renderNamespaces();
    }).catch(function () { /* the list then holds what is asked for, and Other */ });
  }
  // The models in the namespace asked for. Resolves false when a later search replaced this
  // one: picking a context changes the namespace on the same cluster, and a slow search of
  // the one before would otherwise land on it and drop the context.
  function loadModels(cluster) {
    var asked = state.ns[cluster] || '', my = ++modelSeq;
    modelScope = '';
    renderNamespaces();
    return api('/api/models?cluster=' + encodeURIComponent(cluster) + '&namespace=' + encodeURIComponent(asked)).then(function (r) {
      if (my !== modelSeq || cluster !== state.cluster) return false;
      models = r.models || [];
      modelScope = r.namespace || '';
      // Not allowed to search every namespace: the server looked in the user's own.
      renderNamespaces();
      if (wantPool) {                                   // named before models: its model
        var was = modelOfPool(models, wantPool);
        if (was) state.model = modelKey(was);
        wantPool = null;
      }
      // The server rewrote saved contexts that named a pool: read them again.
      if ((r.migrated || []).length) api('/api/contexts').then(function (c) { contexts = c.contexts || []; renderSaved(); }).catch(function () { /* the list stays */ });
      if (!currentModel() && state.model !== '') {      // '' is a blank picked on purpose
        if (state.context) { showError('Context ' + state.context + ': ' + cluster + ' has no model ' + (state.model ? state.model.slice(state.model.indexOf('/') + 1) + ' in ' + state.model.slice(0, state.model.indexOf('/')) : 'its InferencePool serves') + ' any more.'); leaveContext(); }
        state.model = models.length ? modelKey(models[0]) : '';
      }
      fillChoice($('sel-model'), models.map(function (m) { return { value: modelKey(m), label: modelName(m, models), title: frontOf(m) + ((m.notes || []).length ? '. ' + m.notes.join('. ') : '') }; }), state.model, 'No model', 'No model');
      renderSaved();
    }, function (e) {
      if (my !== modelSeq) return false;     // a search already replaced: its failure is moot
      throw e;
    });
  }
  function showNoModels(cluster) {
    var asked = state.ns[cluster] || '';
    compat = null; compatKey = null; renderCompat();      // the last model's check is moot
    var what = 'No workload with a role carries the llm-d.ai/model label, and no InferencePool or EPP pod picks one';
    if (asked) showEmpty('No model in ' + asked, what + ' in namespace ' + asked + '. Check the name, or pick another namespace.');
    else if (modelScope) showEmpty('No model in ' + modelScope, 'You may not list models in every namespace, so the advisor searched ' + modelScope + ', your namespace on cluster ' + cluster + '. Pick the namespace of your model above, or Other namespace to name it.');
    else showEmpty('No model in ' + cluster, what + ' on this cluster. Pick a namespace above to search only that one.');
  }
  function namespaceChanged() {
    var cluster = state.cluster, asked = state.ns[cluster] || '';
    if (!cluster) return;
    var v = otherNamespace($('sel-ns'), asked);
    if (v === null || v === asked) return;                    // cancelled, or unchanged
    state.ns[cluster] = v; state.model = null; data = null;
    var left = leaveContext();
    if (left) promReady = false;
    fillSelect($('sel-model'), [], '', 'Loading models');
    setLoading(true);
    Promise.all([loadModels(cluster), left ? loadProm(cluster) : null]).then(function (r) {
      if (r[0] === false || cluster !== state.cluster) return;
      saveState();
      if (!models.length) { setLoading(false); showNoModels(cluster); return; }
      if (!promReady) { setLoading(false); showEmpty('Choose a Prometheus', 'The advisor needs a Prometheus to read the signals from.'); openProm(); return; }
      hideError();
      loadTimeline();
    }).catch(function (e) { setLoading(false); showError(e); showEmpty('Cannot list the models', 'See the message above.'); });
  }

  // ---------- Prometheus dialog ----------
  function openProm() {
    var dlg = $('prom-dialog');
    $('prom-error').hidden = true;
    $('prom-current').textContent = (prom && prom.selected
      ? 'In use: ' + prom.selected.describe + (prom.selected.source ? ' (' + prom.selected.source + ')' : '') + '.'
      : 'No Prometheus is selected for ' + state.cluster + '. Pick one the advisor found, or enter a URL.') +
      (state.context ? ' Your choice is saved with context ' + state.context + ', not for the whole cluster.' : '');
    var box = $('prom-candidates');
    var fill = function (cands) {
      clear(box);
      if (!cands.length) return;
      var list = el('div', { class: 'prom-cands', role: 'radiogroup', 'aria-label': 'Prometheus found in the cluster' });
      cands.forEach(function (c, i) {
        list.appendChild(el('label', { class: 'prom-cand' },
          el('input', { type: 'radio', name: 'prom-cand', value: c.index, checked: i === 0 }),
          el('span', null, c.describe, el('small', { text: c.source }))));
      });
      box.appendChild(list);
    };
    var cands = (prom && prom.candidates) || [];
    fill(cands);
    if (!cands.length) {           // one is in use: look for the others too
      var cluster = state.cluster;
      box.appendChild(el('p', { class: 'hint', text: 'Looking for other Prometheus on ' + cluster + '…' }));
      api('/api/prom?cluster=' + enc(cluster) + '&find=1').then(function (r) { if (cluster === state.cluster) fill(r.candidates || []); })
        .catch(function () { clear(box); });
    }
    $('in-prom-url').value = '';
    $('in-prom-tenant').value = '';
    if (typeof dlg.showModal === 'function') dlg.showModal(); else dlg.setAttribute('open', '');
  }
  function submitProm(ev) {
    ev.preventDefault();
    var url = $('in-prom-url').value.trim();
    var body = { cluster: state.cluster, use: state.context };
    if (url) {
      body.url = url; body.token = $('in-prom-token').checked; body.insecure = $('in-prom-insecure').checked;
    } else {
      var r = document.querySelector('input[name="prom-cand"]:checked');
      if (!r) { $('prom-error').textContent = 'Pick a Prometheus or enter a URL.'; $('prom-error').hidden = false; return; }
      body.index = +r.value;
    }
    body.tenant = $('in-prom-tenant').value.trim();
    $('prom-save').disabled = true;
    api('/api/prom', body).then(function (res) {
      prom = res; promReady = !!res.selected;
      $('prom-dialog').close();
      if (state.context) api('/api/contexts').then(function (r) { contexts = r.contexts || []; renderSaved(); }).catch(function () { /* the list only */ });
      if (promReady && state.model) loadTimeline();
    }).catch(function (e) {
      $('prom-error').textContent = e.message; $('prom-error').hidden = false;
    }).then(function () { $('prom-save').disabled = false; });
  }

  // ---------- toolbar ----------
  function renderToolbar() {
    document.querySelectorAll('[data-mode]').forEach(function (b) { b.setAttribute('aria-pressed', String(b.dataset.mode === state.mode)); });
    $('live-controls').hidden = state.mode !== 'live';
    $('hist-controls').hidden = state.mode !== 'hist';
    var pre = $('range-presets');
    clear(pre);
    RANGES.forEach(function (r) {
      pre.appendChild(el('button', { type: 'button', 'aria-pressed': String(state.range === r[0]), title: 'Last ' + r[1], text: r[1],
        onclick: function () { state.range = r[0]; renderToolbar(); saveState(); loadTimeline(); } }));
    });
    var rs = $('sel-refresh');
    if (![].some.call(rs.options, function (o) { return +o.value === state.refresh; })) rs.appendChild(el('option', { value: state.refresh, text: state.refresh + ' s' }));
    rs.value = String(state.refresh);
    var pb = $('btn-pause');
    clear(pb);
    pb.setAttribute('aria-pressed', String(state.paused));
    append(pb, state.paused
      ? [sv('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true' }, sv('path', { d: 'M5 3.5v9l7-4.5z', fill: 'currentColor' })), 'Resume']
      : [sv('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true' }, sv('path', { d: 'M5 3.5v9M11 3.5v9', fill: 'none', stroke: 'currentColor', 'stroke-width': '2', 'stroke-linecap': 'round' })), 'Pause']);
    if (state.from) $('in-from').value = toLocalInput(state.from);
    if (state.to) $('in-to').value = toLocalInput(state.to);
  }
  function renderUpdated() {
    var u = $('updated');
    if (!data) { u.textContent = ''; return; }
    var txt = data.live ? 'Updated ' + fmtClock(data.now, true) : 'Showing ' + fmtDateTime(data.start) + ' to ' + fmtDateTime(data.end);
    if (data.live && state.mode === 'live') txt += state.paused ? ', paused' : ', every ' + (state.refresh < 60 ? state.refresh + ' s' : state.refresh / 60 + ' min');
    u.textContent = txt;
  }

  function bindUI() {
    $('sel-context').addEventListener('change', function (e) { contextPicked(e.target.value); });
    $('btn-contexts').addEventListener('click', function () { openContexts(); });
    $('btn-templates').addEventListener('click', function () { openTemplates(); });
    $('tpl-pick').addEventListener('change', function (e) {
      if (pendingCount() && !confirm('Discard the ' + pendingCount() + ' changes not applied?')) { e.target.value = tp.pick; return; }
      showTemplate(e.target.value);
    });
    $('tpl-apply').addEventListener('click', applyEdits);
    $('tpl-discard').addEventListener('click', discardEdits);
    $('tpl-dialog').addEventListener('cancel', function (e) {
      if (pendingCount() && !confirm('Discard the ' + pendingCount() + ' changes not applied?')) e.preventDefault();
    });
    $('tpl-view').addEventListener('scroll', function () {
      if (tp.spying) return;
      tp.spying = true;
      requestAnimationFrame(function () { tp.spying = false; spyIndex(); });
    }, { passive: true });
    // Scrolling by hand lets the index follow the view again.
    ['wheel', 'touchstart', 'keydown', 'mousedown'].forEach(function (t) {
      $('tpl-view').addEventListener(t, function () { tp.clicked = null; }, { passive: true });
    });
    $('tpl-close').addEventListener('click', function () {
      if (pendingCount() && !confirm('Discard the ' + pendingCount() + ' changes not applied?')) return;
      $('tpl-dialog').close();
    });
    $('tpl-use').addEventListener('click', function () {
      var name = tp.pick;
      if (!name) return;
      state.template = name; $('sel-template').value = name; saveState();
      $('tpl-dialog').close(); loadTimeline();
    });
    $('ctx-new').addEventListener('click', function () { editContext(null); $('ctx-name').select(); });
    $('ctx-form').addEventListener('submit', function (e) { e.preventDefault(); saveContext(false); });
    $('ctx-open').addEventListener('click', function () { saveContext(true); });
    $('ctx-delete').addEventListener('click', deleteContext);
    $('ctx-reset').addEventListener('click', openReset);
    $('reset-form').addEventListener('submit', submitReset);
    $('reset-cancel').addEventListener('click', function () { $('reset-dialog').close(); });
    $('ctx-close').addEventListener('click', function () { $('ctx-dialog').close(); });
    document.querySelectorAll('[data-backend]').forEach(function (b) { b.addEventListener('click', function () { setBackend(b.dataset.backend); }); });
    $('ctx-cluster').addEventListener('change', function () { cm.promChoice = null; fillNamespaces($('ctx-ns'), [], '', '', CM_NO_NS); cmCluster(null); });
    $('ctx-ns').addEventListener('change', function (e) {
      if (otherNamespace(e.target, cm.ns) !== null) { cm.ns = e.target.value; cmModels(null); }
    });
    $('ctx-model').addEventListener('change', function () { cmFront(); });
    $('ctx-template').addEventListener('change', cmTemplateHint);
    $('sel-cluster').addEventListener('change', function (e) { state.cluster = e.target.value; state.model = null; data = null; leaveContext(); saveState(); clusterChanged(); });
    $('sel-ns').addEventListener('change', namespaceChanged);
    $('sel-model').addEventListener('change', function (e) {
      state.model = e.target.value;
      var left = leaveContext();
      saveState();
      if (!left || !state.model) { loadTimeline(); return; }
      promReady = false;
      loadProm(state.cluster).then(function () { if (promReady) loadTimeline(); else openProm(); }).catch(showError);
    });
    $('sel-template').addEventListener('change', function (e) { state.template = e.target.value; saveState(); loadTimeline(); });
    $('deployed-pill').addEventListener('click', function (e) {
      e.stopPropagation();
      var pop = $('deployed-pop'), open = pop.hidden;
      pop.hidden = !open;
      $('deployed-pill').setAttribute('aria-expanded', String(open));
    });
    document.addEventListener('click', function (e) {
      if (!$('deployed-pop').hidden && !$('deployed-pop').contains(e.target)) { $('deployed-pop').hidden = true; $('deployed-pill').setAttribute('aria-expanded', 'false'); }
    });
    $('prom-form').addEventListener('submit', submitProm);
    $('prom-cancel').addEventListener('click', function () { $('prom-dialog').close(); });
    document.querySelectorAll('[data-mode]').forEach(function (b) {
      b.addEventListener('click', function () {
        if (state.mode === b.dataset.mode) return;
        state.mode = b.dataset.mode;
        if (state.mode === 'hist') {
          var end = data ? data.end : Math.floor(Date.now() / 1000);
          var start = data ? data.start : end - state.range;
          state.to = end; state.from = start;
        }
        renderToolbar(); saveState(); loadTimeline();
      });
    });
    $('hist-controls').addEventListener('submit', function (e) {
      e.preventDefault();
      var f = fromLocalInput($('in-from').value), t = fromLocalInput($('in-to').value);
      if (f == null || t == null) { showError('Enter both a start and an end time.'); return; }
      if (t <= f) { showError('The end time must come after the start time.'); return; }
      if (t - f > 86400) { showError('The range can be at most 24 hours.'); return; }
      state.from = f; state.to = t; saveState(); loadTimeline();
    });
    $('sel-refresh').addEventListener('change', function (e) { state.refresh = +e.target.value; saveState(); renderUpdated(); scheduleRefresh(); });
    $('btn-pause').addEventListener('click', function () {
      state.paused = !state.paused; renderToolbar(); saveState(); renderUpdated();
      if (state.paused) clearTimeout(refreshTimer); else loadTimeline();
    });
    $('btn-refresh').addEventListener('click', function () { loadTimeline({ background: true }); });
    $('banner-close').addEventListener('click', hideError);
    $('btn-settings').addEventListener('click', openDrawer);
    $('drawer-close').addEventListener('click', closeDrawer);
    $('btn-cancel').addEventListener('click', closeDrawer);
    $('scrim').addEventListener('click', closeDrawer);
    $('settings-form').addEventListener('submit', applySettings);
    $('btn-reset-all').addEventListener('click', resetSettings);
    $('btn-reset-layout').addEventListener('click', resetLayout);
    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape') return;
      if (!$('deployed-pop').hidden) { $('deployed-pop').hidden = true; $('deployed-pill').setAttribute('aria-expanded', 'false'); }
      else if (!$('info-panel').hidden) closeInfo();
      else if (zoomId) closeZoom(); else if (!$('drawer').hidden) closeDrawer();
    });
    $('zoom-close').addEventListener('click', closeZoom);
    $('info-close').addEventListener('click', closeInfo);
    $('zoom-scrim').addEventListener('click', closeZoom);
    window.addEventListener('hashchange', function () {
      var before = state.cluster, beforeStack = state.context;
      applyHash(location.hash.slice(1));
      renderToolbar();
      if (state.context !== beforeStack) { var x = state.context; state.context = beforeStack; contextPicked(x); }
      else if (state.cluster !== before) { $('sel-cluster').value = state.cluster; clusterChanged(); }
      else { $('sel-model').value = state.model; $('sel-template').value = state.template; loadTimeline(); }
    });
    var lastW = 0, rt = null;
    window.addEventListener('resize', function () {
      clearTimeout(rt);
      rt = setTimeout(function () { var w = $('main').clientWidth; if (w !== lastW) { lastW = w; redrawCharts(); } }, 120);
    });
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && state.mode === 'live' && !state.paused && data && Date.now() / 1000 - data.now > state.refresh) loadTimeline({ background: true });
    });
  }

  // ---------- settings drawer ----------
  var pendingReset = {};
  // The values typed into the table, kept while the drawer is open: a live refresh
  // re-renders the table with it open (render() calls renderValuesTable), and without
  // this the rebuild drops the edit, so Apply sends no override and nothing changes.
  var pendingEdits = {};
  function openDrawer() {
    var s = slo();
    $('in-queue').value = s.queue;
    $('in-itl').value = cleanFloat(s.itlMs);
    $('in-att').value = cleanFloat(s.attPct);
    $('in-horizon').value = state.horizon;
    pendingReset = {};
    pendingEdits = {};
    renderValuesTable();
    $('drawer').hidden = false; $('scrim').hidden = false;
    $('in-queue').focus();
  }
  function closeDrawer() { $('drawer').hidden = true; $('scrim').hidden = true; }
  var SOURCES = {
    deployed: 'Read from the ScaledObject KEDA runs on the cluster.',
    discovered: 'Found on the model: names and label selectors.',
    set: 'Your override, from this panel or Try it. It lives in this dashboard only: the cluster and the ScaledObject KEDA runs are unchanged.',
    'default': 'The template\'s default: nothing on the cluster sets it.'
  };
  function renderValuesTable() {
    var box = $('values-table');
    clear(box);
    var vals = (data && data.values) || [];
    if (!vals.length) { box.appendChild(el('p', { class: 'hint', text: 'The values show once a model has loaded.' })); return; }
    var ov = currentOverrides();
    var tb = el('tbody');
    vals.forEach(function (v) {
      var isSlo = !!SLO_KEYS[v.name];
      var overridden = Object.prototype.hasOwnProperty.call(ov, v.name) && !pendingReset[v.name];
      var source = pendingReset[v.name] ? 'reset' : v.source;
      var edited = Object.prototype.hasOwnProperty.call(pendingEdits, v.name) && !pendingReset[v.name];
      var input = el('input', { type: 'text', value: edited ? pendingEdits[v.name] : v.value, 'data-name': v.name, 'data-server': v.value,
        'aria-label': v.name, disabled: isSlo, title: isSlo ? 'Set in the Service level objective section above.' : v.value,
        oninput: function () { pendingEdits[v.name] = input.value; input.classList.toggle('changed', input.value !== v.value); } });
      if (edited) input.classList.add('changed');
      var reset = overridden && !isSlo ? el('button', { type: 'button', class: 'btn btn-ghost btn-small', title: 'Go back to the value without the override: deployed, discovered or the template default', 'aria-label': 'Reset ' + v.name, text: 'Reset',
        onclick: function () { pendingReset[v.name] = true; delete pendingEdits[v.name]; renderValuesTable(); } }) : null;
      tb.appendChild(el('tr', null,
        el('td', { class: 'name', text: v.name }),
        el('td', null, input),
        el('td', { class: 'src' }, el('span', { class: 'badge ' + source, title: SOURCES[source] || '', text: source === 'reset' ? 'reset on apply' : source }),
          v.default != null && v.default !== v.value && source !== 'reset' ? el('div', { class: 'default', text: 'default ' + v.default }) : null),
        el('td', { class: 'act' }, reset)));
    });
    box.appendChild(el('table', { class: 'values' }, tb));
  }
  function valuesEdited() {
    return Object.keys(pendingReset).length > 0 || !!document.querySelector('#values-table input.changed');
  }
  function applySettings(e) {
    e.preventDefault();
    var queue = parseFloat($('in-queue').value), itl = parseFloat($('in-itl').value), att = parseFloat($('in-att').value);
    var hz = parseInt($('in-horizon').value, 10);
    if (!(queue > 0) || !(itl > 0) || !(att > 0 && att <= 100) || !(hz > 0)) { showError('Check the settings: every number must be positive and the target at most 100 percent.'); return; }
    state.queue = queue; state.itlMs = itl; state.attPct = att; state.horizon = hz;
    if (state.template) {
      var ov = Object.assign({}, currentOverrides());
      Object.keys(pendingReset).forEach(function (k) { delete ov[k]; });
      document.querySelectorAll('#values-table input[data-name]').forEach(function (inp) {
        var name = inp.dataset.name;
        if (SLO_KEYS[name] || pendingReset[name]) return;
        if (inp.value !== inp.dataset.server) ov[name] = inp.value;
      });
      setOverrides(ov);
    }
    pendingEdits = {};
    saveState(); closeDrawer(); loadTimeline();
  }
  function resetSettings() {
    state.queue = state.itlMs = state.attPct = null;
    state.horizon = 30;
    setOverrides({});
    saveState(); closeDrawer(); loadTimeline();
  }

  // ---------- timeline ----------
  function scheduleRefresh() {
    clearTimeout(refreshTimer);
    if (state.mode !== 'live' || state.paused || !state.refresh) return;
    refreshTimer = setTimeout(function () { loadTimeline({ background: true }); }, state.refresh * 1000);
  }
  function requestBody() {
    var p = currentModel();
    var s = slo();
    var set = Object.assign({}, currentOverrides());
    // Only the SLO parameters the template has: the server refuses a value it does not use.
    if (templateParam('slo.queue') !== undefined) set['slo.queue'] = cleanFloat(s.queue);
    if (templateParam('slo.itl') !== undefined) set['slo.itl'] = cleanFloat(s.itlMs / 1000);
    if (templateParam('slo.attainment') !== undefined) set['slo.attainment'] = cleanFloat(s.attPct / 100);
    var live = state.mode === 'live';
    return {
      cluster: state.cluster, namespace: p.namespace, model: p.name, template: state.template, set: set,
      use: state.context,
      start: live ? -state.range : state.from, end: live ? null : state.to,
      predict: { horizon: state.horizon * 60 }
    };
  }
  // ---------- compatibility: `scaling-advisor check`, once per model and template ----------
  var compat = null, compatKey = null, compatSeq = 0, compatOpen = false, compatPassed = false;
  function runCheck(force) {
    var p = currentModel();
    if (!p || !state.template || !state.cluster) return;
    var key = [state.cluster, modelKey(p), state.template, state.context].join('|');
    if (!force && key === compatKey) return;
    compatKey = key;
    var my = ++compatSeq;
    compat = { pending: true, template: state.template, model: modelName(p, models) };
    renderCompat();
    api('/api/check', { cluster: state.cluster, namespace: p.namespace, model: p.name, template: state.template, set: requestBody().set, use: state.context })
      .then(function (r) { if (my !== compatSeq) return; compat = r; compat.model = modelName(p, models); compatOpen = !!(r.failed || r.broken); renderCompat(); })
      .catch(function (e) { if (my !== compatSeq) return; compat = { error: e.message, template: state.template, model: modelName(p, models) }; renderCompat(); });
  }
  function renderCompat() {
    var box = $('compat');
    clear(box);
    if (!compat) { box.hidden = true; return; }
    box.hidden = false;
    box.className = 'compat';
    if (compat.pending) {
      box.classList.add('pending');
      box.appendChild(el('div', { class: 'compat-head' }, el('span', { class: 'compat-spin', 'aria-hidden': 'true' }),
        el('span', { text: 'Checking that ' + compat.model + ' is compatible with ' + compat.template + '…' })));
      return;
    }
    var recheck = el('button', { type: 'button', class: 'btn btn-ghost btn-small', text: 'Re-check', title: 'Run the compatibility check again' });
    recheck.addEventListener('click', function () { runCheck(true); });
    if (compat.error) {
      box.classList.add('warn');
      box.appendChild(el('div', { class: 'compat-head' }, icon('warn'), el('span', { class: 'grow', text: 'Could not check compatibility: ' + compat.error }), recheck));
      return;
    }
    var res = compat.results || [];
    var n = { fail: 0, warn: 0, ok: 0 };
    res.forEach(function (r) { n[r.status] = (n[r.status] || 0) + 1; });
    var kind = compat.failed || compat.broken ? 'fail' : compat.warned ? 'warn' : 'ok';
    box.classList.add(kind);
    var counts = [n.fail ? n.fail + ' failed' : null, n.warn ? n.warn + ' warning' + (n.warn === 1 ? '' : 's') : null, n.ok + ' passed'].filter(Boolean).join(' · ');
    var toggle = el('button', { type: 'button', class: 'btn btn-ghost btn-small', 'aria-expanded': String(compatOpen), text: compatOpen ? 'Hide details' : 'Details' });
    toggle.addEventListener('click', function () { compatOpen = !compatOpen; renderCompat(); });
    box.appendChild(el('div', { class: 'compat-head' },
      icon(kind === 'fail' ? 'bad' : kind === 'warn' ? 'warn' : 'good'),
      el('span', { class: 'grow' }, compat.model + ' and ' + compat.template + ': ', el('b', { text: compat.verdict + '.' }), ' ', el('span', { class: 'meta', text: counts })),
      toggle, recheck));
    if (!compatOpen) return;
    var list = el('div', { class: 'compat-list' });
    var area = null;
    res.forEach(function (r) {
      if (r.status === 'ok' && !compatPassed) return;
      if (r.area !== area) { area = r.area; list.appendChild(el('div', { class: 'compat-area', text: capital(area) })); }
      list.appendChild(el('div', { class: 'compat-item ' + r.status }, icon(r.status === 'fail' ? 'bad' : r.status === 'warn' ? 'warn' : 'good'),
        el('div', null, el('div', { text: r.text }), r.fix ? el('div', { class: 'compat-fix', text: r.fix }) : null)));
    });
    var more = el('button', { type: 'button', class: 'btn btn-ghost btn-small', text: compatPassed ? 'Hide passed checks' : 'Show the ' + n.ok + ' passed checks' });
    more.addEventListener('click', function () { compatPassed = !compatPassed; renderCompat(); });
    list.appendChild(more);
    box.appendChild(list);
  }

  // ---------- capacity: `scaling-advisor capacity`, whatever the template ----------
  // Read from Prometheus over the range, or, when none answers, from the pods: each call
  // then adds one live reading to the history the server keeps.
  var cap = null, capKey = null, capSeq = 0, capBusy = false;
  var CAP_STATUS = { saturated: 'bad', uneven: 'warn', 'at-limit': 'warn', near: 'warn', headroom: 'good', unknown: 'none' };
  function loadCapacity(background) {
    var p = currentModel();
    if (!p || !state.cluster) return;
    var live = state.mode === 'live';
    if (!live && !(state.from && state.to)) return;
    var key = [state.cluster, modelKey(p), state.context].join('|');
    if (key !== capKey) { cap = { pending: true }; capKey = key; renderCapacity(); }
    else if (capBusy) return;   // a reading of the pods takes a while: never two at once
    var my = ++capSeq;
    capBusy = true;
    api('/api/capacity', { cluster: state.cluster, namespace: p.namespace, model: p.name, use: state.context,
      start: live ? -state.range : state.from, end: live ? null : state.to })
      .then(function (r) { if (my === capSeq) cap = r; })
      .catch(function (e) { if (my === capSeq) cap = { error: e.message }; })
      .then(function () { if (my !== capSeq) return; capBusy = false; renderCapacity(); });
  }
  function capStatus(s) { return statusEl(CAP_STATUS[s] || 'none', s || 'unknown'); }
  function renderCapacity() {
    var box = $('capacity');
    if (!cap) { box.hidden = true; clear(box); return; }
    box.hidden = false;
    var title = el('h2', { id: 'capacity-title', text: 'Capacity' });
    var fresh = el('section');
    if (cap.pending || cap.error) {
      fresh.appendChild(el('div', { class: 'card-head' }, el('div', { class: 'grow' }, title,
        el('div', { class: 'meta', text: cap.pending ? 'Reading each model server against its hard limits…' : 'Could not read the capacity: ' + cap.error }))));
      patchChildren(box, fresh);
      return;
    }
    var c = cap, l = c.latest, n = c.times.length;
    var from = c.source === 'pods'
      ? 'Read live from the pods through the API server (no Prometheus answers): ' + n + ' reading' + (n === 1 ? '' : 's') + ' so far, one per refresh.'
      : 'Read from Prometheus: ' + n + ' reading' + (n === 1 ? '' : 's') + ' over the range.';
    fresh.appendChild(el('div', { class: 'card-head' }, el('div', { class: 'grow' }, title,
      el('div', { class: 'meta', text: 'Each model server of ' + c.model + ' (' + c.role + ') against its own hard limits, whatever the template: saturated when a resource is at its limit and work waits for it. ' + from }))));
    if (l) {
      fresh.appendChild(el('div', { class: 'capacity-pool' }, capStatus(l.status),
        el('span', { text: 'pool ' + l.status + ': ' + l.why }),
        isNum(l.queue) || isNum(l.saturation) ? el('span', { class: 'meta', text: 'Flow Control: ' + fmtInt(l.queue) + ' queued, pool saturation ' + (isNum(l.saturation) ? l.saturation.toFixed(2) : 'no data') }) : null,
        el('span', { class: 'meta', text: 'at ' + fmtClock(l.t, true) + ', over ' + l.window })));
    }
    fresh.appendChild(el('ul', { class: 'capacity-limits' }, (c.limits || []).map(function (t) { return el('li', { text: t }); })));
    var sum = {};
    (c.summary && c.summary.pods || []).forEach(function (p) { sum[p.pod] = p; });
    if (l && l.pods.length) {
      var slots = {};
      c.pods.forEach(function (p) { slots[p.pod] = lastNum(p.slots); });
      var rows = l.pods.map(function (p) {
        var s = sum[p.pod] || {}, hc = s.capacity && Object.keys(s.capacity).length ? s.capacity : null;
        var best = hc || s.atLeast || {};
        return el('tr', { 'data-key': p.pod }, el('td', { class: 'mono', text: p.pod }), el('td', null, capStatus(p.status)),
          el('td', { class: 'why', text: capital(p.why) }),
          el('td', { text: fmtInt(p.running) + (isNum(slots[p.pod]) ? ' / ' + slots[p.pod] : '') }),
          el('td', { text: fmtInt(p.waiting) }), el('td', { text: fmtPct(p.kv) }),
          el('td', { text: fmtSI(p.computed) }), el('td', { text: fmtSI(p.output) }),
          el('td', { title: hc ? 'The median while saturated: its hard capacity at the request mix it saw' : 'Never saturated: the most it delivered, a lower bound',
            text: isNum(best.output) ? (hc ? '' : '≥ ') + fmtSI(best.output) + ' out, ' + fmtSI(best.computed) + ' prompt' : '' }));
      });
      fresh.appendChild(el('div', { class: 'capacity-table' }, el('table', { class: 'tpl-table' },
        el('thead', null, el('tr', null, ['Model server', 'Status', 'Why', 'Running / slots', 'Waiting', 'KV cache', 'Prompt tok/s', 'Output tok/s', 'Capacity, tok/s']
          .map(function (h) { return el('th', { text: h }); }))), el('tbody', null, rows))));
    }
    if (n > 1) {
      var X = [c.source === 'pods' ? c.times[0] : c.start, c.end], blocks = [];
      var colors = { saturated: 'var(--s8)', 'at-limit': 'var(--s2)', near: 'var(--s4)', headroom: 'var(--s3)' };
      blocks.push(chartBlock({ id: 'capacity-status', title: 'Model servers by status', sub: 'at each reading', height: 180,
        times: c.times, x: X, now: null, integer: true, yMin: 0, fmt: fmtInt,
        series: Object.keys(colors).map(function (k) { return { label: capital(k), color: colors[k], values: c.pool.count[k], width: 2 }; }) }));
      blocks.push(chartBlock({ id: 'capacity-running', title: 'Running requests', sub: 'per model server, against its batch slots', height: 180,
        times: c.times, x: X, now: null, yMin: 0, fmt: fmtSI,
        refs: uniq(c.pods.map(function (p) { return lastNum(p.slots); })).map(function (v) { return { y: v, label: 'slots ' + v, solid: true }; }),
        series: c.pods.map(function (p, i) { return { label: p.pod, color: COLORS[i % COLORS.length], values: p.running, width: 1.75 }; }) }));
      blocks.push(chartBlock({ id: 'capacity-kv', title: 'KV cache used', sub: 'per model server', height: 180,
        times: c.times, x: X, now: null, yMin: 0, yMax: 100, fmt: function (v) { return isNum(v) ? trimNum(v.toFixed(1)) + '%' : 'no data'; },
        series: c.pods.map(function (p, i) { return { label: p.pod, color: COLORS[i % COLORS.length], values: p.kv.map(function (v) { return isNum(v) ? v * 100 : v; }), width: 1.75 }; }) }));
      blocks.push(chartBlock({ id: 'capacity-output', title: 'Output tokens', sub: 'per second, per model server', height: 180,
        times: c.times, x: X, now: null, yMin: 0, fmt: fmtSI,
        series: c.pods.map(function (p, i) { return { label: p.pod, color: COLORS[i % COLORS.length], values: p.output, width: 1.75 }; }) }));
      fresh.appendChild(el('div', { class: 'chart-grid', 'data-key': 'capacity-charts' }, blocks));
    }
    if (c.notes && c.notes.length) fresh.appendChild(el('ul', { class: 'capacity-notes' }, c.notes.map(function (t) { return el('li', { text: t }); })));
    patchChildren(box, fresh);
    collectCharts();
    charts.forEach(function (ch) { if (ch.host.closest('#capacity') && !ch.host.hidden) drawChart(ch.host, ch.spec); });
  }
  function uniq(a) { return a.filter(function (v, i) { return isNum(v) && a.indexOf(v) === i; }); }

  function loadTimeline(opts) {
    var background = !!(opts && opts.background);
    var miss = missingChoice();
    if (miss) {                     // a blank selector: nothing to replay
      clearTimeout(refreshTimer);
      if (inflight) { inflight.abort(); inflight = null; }
      data = null; dataKey = null;
      compat = null; compatKey = null; renderCompat();
      cap = null; capKey = null; renderCapacity();
      $('deployed-pill').hidden = true; $('deployed-pop').hidden = true; $('model-pill').hidden = true;
      setLoading(false); setLoading(false, true);
      showEmpty(miss[0], miss[1]);
      renderUpdated();
      return;
    }
    runCheck();                     // a no-op unless the model or the template changed
    loadCapacity(background);
    clearTimeout(refreshTimer);
    if (background && inflight) return;   // a load the user asked for is on its way
    if (!currentModel() || !state.template || !promReady) return;
    if (state.mode === 'hist' && !(state.from && state.to)) { showEmpty('Pick a time range', 'Choose a start and an end time, then Show.'); return; }
    if (inflight) inflight.abort();
    var ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    inflight = ctrl;
    var my = ++seq;
    var body = requestBody();
    var key = [body.cluster, body.namespace, body.model, body.template, body.use].join('|');
    background = background && !!data && dataKey === key;
    if (dataKey !== key) { $('deployed-pill').hidden = true; $('deployed-pop').hidden = true; $('model-pill').hidden = true; }
    setLoading(true, background);
    api('/api/timeline', body, ctrl ? ctrl.signal : undefined).then(function (d) {
      if (my !== seq) return;
      hideError();
      data = d; dataKey = key;
      render();
    }).catch(function (e) {
      if (my !== seq || (e && e.name === 'AbortError')) return;
      showError(e);
      if (e && e.needProm) {          // the saved Prometheus is gone: pick again
        promReady = false;
        loadProm(state.cluster).then(openProm).catch(showError);
      }
      if (!data || dataKey !== key) {
        if (!data) showEmpty('No data yet', 'The advisor could not build the timeline. See the message above.');
      }
    }).then(function () {
      if (my !== seq) return;
      inflight = null;
      setLoading(false, background);
      renderUpdated();
      scheduleRefresh();
    });
  }

  // ---------- rendering ----------
  var COLORS = ['var(--s1)', 'var(--s2)', 'var(--s3)', 'var(--s4)', 'var(--s5)', 'var(--s6)', 'var(--s7)', 'var(--s8)'];
  var C_ACTUAL = 'var(--s1)', C_REC = 'var(--s2)', C_NEED = 'var(--ink-2)', C_ASK = 'var(--ink)', C_DEPLOYED = 'var(--s7)';
  var TERM_COLORS = ['var(--s3)', 'var(--s4)', 'var(--s5)', 'var(--s6)', 'var(--s7)', 'var(--s8)'];
  var SLO_COLORS = ['var(--s7)', 'var(--s3)', 'var(--s5)', 'var(--s4)'];
  var charts = [];            // {host, spec, legendHost}
  // Redraws a chart whose host changes size: a resized panel, a moved one, the window, or
  // a taller panel in its row.
  var sizer = window.ResizeObserver ? new ResizeObserver(function (entries) {
    entries.forEach(function (e) {
      var h = e.target, w = h.clientWidth, ht = h.clientHeight;
      if (!w || (w === h._w && ht === h._h) || h.hidden || !h.isConnected || !h._spec) return;
      h._w = w;
      requestAnimationFrame(function () { drawChart(h, h._spec); });
    });
  }) : null;
  var openSignals = {};       // role name -> signals panel open
  var openTables = {};        // chart id -> table view open

  function icon(kind) {
    var paths = {
      good: [sv('circle', { cx: 8, cy: 8, r: 7, fill: 'currentColor' }), sv('path', { d: 'M4.8 8.2l2.1 2.1 4.3-4.5', fill: 'none', stroke: 'var(--surface)', 'stroke-width': 1.7, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' })],
      warn: [sv('path', { d: 'M8 1.8L15 14H1z', fill: 'currentColor', 'stroke-linejoin': 'round' }), sv('path', { d: 'M8 6v3.6M8 11.6v.3', stroke: 'var(--surface)', 'stroke-width': 1.6, 'stroke-linecap': 'round' })],
      bad: [sv('circle', { cx: 8, cy: 8, r: 7, fill: 'currentColor' }), sv('path', { d: 'M5.5 5.5l5 5M10.5 5.5l-5 5', stroke: 'var(--surface)', 'stroke-width': 1.7, 'stroke-linecap': 'round' })],
      none: [sv('circle', { cx: 8, cy: 8, r: 6.2, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.5 }), sv('path', { d: 'M5.5 8h5', stroke: 'currentColor', 'stroke-width': 1.5, 'stroke-linecap': 'round' })],
      up: [sv('path', { d: 'M8 13V3M4 7l4-4 4 4', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' })],
      down: [sv('path', { d: 'M8 3v10M4 9l4 4 4-4', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' })],
      clock: [sv('circle', { cx: 8, cy: 8, r: 6.3, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.5 }), sv('path', { d: 'M8 4.6V8l2.4 1.6', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.5, 'stroke-linecap': 'round' })]
    };
    return sv('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true' }, paths[kind]);
  }
  function statusEl(kind, text) { return el('span', { class: 'status ' + kind }, icon(kind), text); }

  function render() {
    var d = data;
    var sx = window.scrollX, sy = window.scrollY;
    $('empty').hidden = true;
    $('content').hidden = false;
    renderSaved();                  // its tip names the EPP and Prometheus just read
    $('sel-template').title = (d.template && d.template.description) || '';
    renderModel(d);
    renderDeployed(d);
    renderKpis(d);
    renderSlo(d);
    patchChildren($('roles'), el('div', null, (d.roles || []).map(function (r) { return renderRole(d, r); })));
    renderNotes(d);
    collectCharts();
    redrawCharts();
    // The open drawer follows the refresh, unless it would lose what the user is typing.
    if (!$('drawer').hidden && !valuesEdited()) renderValuesTable();
    if (window.scrollX !== sx || window.scrollY !== sy) window.scrollTo(sx, sy);
    if (zoomId) drawZoom();         // the zoomed chart follows the refresh
    restoreHover();
  }

  // opts: {id, info}. id names the panel in the saved layout; info, a list of
  // {label, query, text}, is shown by an ⓘ next to the label.
  function tile(label, value, sub, status, opts) {
    opts = opts || {};
    var id = opts.id || 'tile-' + String(label).toLowerCase().replace(/[^a-z0-9]+/g, '-');
    var head = el('div', { class: 'tile-label' }, el('span', { text: label }),
      panelTools(opts.info ? queryInfo({ id: id, title: label, queries: opts.info, what: 'how ' + label.toLowerCase() + ' is calculated' }) : null));
    var t = el('div', { class: 'tile' }, head, el('div', { class: 'tile-value' }, value), status || null, sub ? el('div', { class: 'tile-sub' }, sub) : null);
    t.dataset.panel = id;
    return t;
  }
  function arrowValue(a, b, unit) {
    var same = a === b;
    return [el('span', { text: fmtInt(a) }), same ? null : el('span', { class: 'arrow', text: '→' }), same ? null : el('span', { class: 'rec', text: fmtInt(b) }), unit ? el('small', { text: unit }) : null];
  }

  // ---------- panels: drag to reorder and resize from the corner, within their container ----------
  // state.layout[key] = {order: [panel ids], size: {id: {w, h}}}, saved with the rest of the
  // state. A panel is a direct child of the container with a data-panel id.
  var dragging = null;
  var PANEL_MIN_W = 160, PANEL_MIN_H = 60, PANEL_STEP = 24;
  function layoutOf(key) {
    if (!state.layout || typeof state.layout !== 'object') state.layout = {};
    var l = state.layout[key];
    if (!l || typeof l !== 'object') l = state.layout[key] = {};
    if (!Array.isArray(l.order)) l.order = [];
    if (!l.size || typeof l.size !== 'object') l.size = {};
    return l;
  }
  function panelsOf(box) {
    return Array.prototype.filter.call(box.children, function (c) { return c.dataset && c.dataset.panel; });
  }
  function arrange(box, key) {
    var lay = layoutOf(key);
    box.classList.add('arranged');
    box.dataset.layout = key;
    var kids = panelsOf(box), byId = {};
    kids.forEach(function (c) { byId[c.dataset.panel] = c; });
    // The saved order first, then the panels it does not know, in their default order.
    lay.order.forEach(function (id) { if (byId[id]) { box.appendChild(byId[id]); delete byId[id]; } });
    kids.forEach(function (c) { if (byId[c.dataset.panel]) box.appendChild(c); });
    kids.forEach(function (c) { setupPanel(c, key); sizePanel(c, lay.size[c.dataset.panel]); });
    if (box._arranged) return;
    box._arranged = true;
    box.addEventListener('dragover', function (e) {
      if (!dragging || dragging.parentNode !== box) return;     // only within its own container
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      var t = panelsOf(box).filter(function (c) {
        var r = c.getBoundingClientRect();
        return c !== dragging && e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
      })[0];
      if (!t) return;
      var r = t.getBoundingClientRect();
      box.insertBefore(dragging, e.clientX > r.left + r.width / 2 ? t.nextSibling : t);
    });
    box.addEventListener('drop', function (e) { if (dragging && dragging.parentNode === box) e.preventDefault(); });
  }
  function saveOrder(box, key) {
    layoutOf(key).order = panelsOf(box).map(function (c) { return c.dataset.panel; });
    saveState();
  }
  // A panel outlives the refresh that set it up, and may move into the container already on
  // the page: its handlers find the container and the layout when they run.
  function setupPanel(p, key) {
    if (p._panel) return;
    p._panel = true;
    p.classList.add('panel');
    var host = p.classList.contains('chart-host') ? p : p.querySelector('.chart-host');
    if (host) host._panel = p;
    var id = p.dataset.panel;
    var grip = el('button', { type: 'button', class: 'panel-grip btn btn-ghost btn-small btn-icon', title: 'Drag to move this panel within its row. Arrow keys move it too.', 'aria-label': 'Move panel' },
      sv('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true' }, [5, 11].map(function (x) {
        return sv('g', null, [3, 8, 13].map(function (y) { return sv('circle', { cx: x, cy: y, r: 1.4, fill: 'currentColor' }); }));
      })));
    var handle = el('span', { class: 'panel-resize', tabindex: '0', role: 'button', title: 'Drag to resize. Arrow keys resize it too. Double-click to restore its size.', 'aria-label': 'Resize panel' });
    (p.querySelector('.panel-tools') || p).appendChild(grip);
    p.appendChild(handle);
    // Moving: the grip arms the panel's native drag, so text in it stays selectable.
    grip.addEventListener('pointerdown', function () { p.draggable = true; });
    grip.addEventListener('pointerup', function () { if (!dragging) p.draggable = false; });
    p.addEventListener('dragstart', function (e) {
      if (!p.draggable) return;
      dragging = p;
      p.classList.add('dragging');
      e.dataTransfer.effectAllowed = 'move';
      try { e.dataTransfer.setData('text/plain', id); } catch (x) { /* ignore */ }
    });
    p.addEventListener('dragend', function () {
      p.draggable = false;
      p.classList.remove('dragging');
      if (dragging === p) { dragging = null; saveOrder(p.parentNode, key); }
    });
    grip.addEventListener('keydown', function (e) {
      var box = p.parentNode, sibs = panelsOf(box), i = sibs.indexOf(p);
      if ((e.key === 'ArrowLeft' || e.key === 'ArrowUp') && i > 0) box.insertBefore(p, sibs[i - 1]);
      else if ((e.key === 'ArrowRight' || e.key === 'ArrowDown') && i < sibs.length - 1) box.insertBefore(p, sibs[i + 1].nextSibling);
      else return;
      e.preventDefault();
      saveOrder(box, key);
      grip.focus();
    });
    // Resizing: from the bottom-right corner, no wider than the container.
    function keep() {
      layoutOf(key).size[id] = { w: Math.round(p.offsetWidth), h: Math.round(p.offsetHeight) };
      saveState();
    }
    handle.addEventListener('pointerdown', function (e) {
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      var r = p.getBoundingClientRect(), x0 = e.clientX, y0 = e.clientY;
      p.classList.add('resizing');
      function move(ev) { sizePanel(p, { w: r.width + ev.clientX - x0, h: r.height + ev.clientY - y0 }); }
      function up() {
        handle.removeEventListener('pointermove', move);
        handle.removeEventListener('pointerup', up);
        handle.removeEventListener('pointercancel', up);
        p.classList.remove('resizing');
        keep();
      }
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', up);
      handle.addEventListener('pointercancel', up);
    });
    handle.addEventListener('keydown', function (e) {
      var dw = e.key === 'ArrowRight' ? PANEL_STEP : e.key === 'ArrowLeft' ? -PANEL_STEP : 0;
      var dh = e.key === 'ArrowDown' ? PANEL_STEP : e.key === 'ArrowUp' ? -PANEL_STEP : 0;
      if (!dw && !dh) return;
      e.preventDefault();
      sizePanel(p, { w: p.offsetWidth + dw, h: p.offsetHeight + dh });
      keep();
    });
    handle.addEventListener('dblclick', function () { delete layoutOf(key).size[id]; sizePanel(p, null); saveState(); });
  }
  // Size a panel, or restore its default with s null. A chart takes the height its title
  // and legend leave, and redraws.
  function sizePanel(p, s) {
    var host = p.classList.contains('chart-host') ? p : p.querySelector('.chart-host');
    var spec = host && host._spec;
    if (!s) {
      p.classList.remove('sized');
      p.style.flex = ''; p.style.width = ''; p.style.minHeight = '';
      if (spec) { spec.panelH = null; host.style.minHeight = spec.height + 'px'; }
    } else {
      var maxW = p.parentNode ? p.parentNode.clientWidth : Infinity;
      p.classList.add('sized');
      if (s.w) { p.style.flex = '0 0 auto'; p.style.width = Math.round(Math.max(PANEL_MIN_W, Math.min(s.w, maxW || s.w))) + 'px'; }
      if (s.h) {
        var h = Math.max(PANEL_MIN_H, s.h);
        if (spec) spec.panelH = h; else p.style.minHeight = Math.round(h) + 'px';
      }
    }
    if (spec && !host.hidden && host.isConnected) drawChart(host, spec);
  }
  function resetLayout() {
    state.layout = {};
    saveState(); closeDrawer(); render();
  }

  function renderKpis(d) {
    var box = el('section');
    // Two rows: the service level, then each role's replicas.
    var sloRow = el('div', { class: 'kpi-row', role: 'group', 'aria-label': 'Service level' });
    var capRow = el('div', { class: 'kpi-row', role: 'group', 'aria-label': 'Replicas' });
    var target = d.slo ? d.slo.target : null;
    ((d.slo && d.slo.metrics) || []).forEach(function (m) {
      var ok = isNum(m.latest) && isNum(target) ? m.latest >= target : null;
      var label = capital(m.says || m.name) + ' attainment';
      var status = ok == null ? statusEl('none', 'No current attainment data') : ok ? statusEl('good', 'Meets the target') : statusEl('bad', 'Below the target');
      var why = m.diagnosis && m.diagnosis.causes && m.diagnosis.causes[0];
      sloRow.appendChild(tile(label, [el('span', { text: fmtPct(m.latest) })],
        'Target ' + fmtPct(target) + ' of requests under ' + fmtLatency(m.threshold, m.unit) + (ok === false && why ? ' · why: ' + why.title.charAt(0).toLowerCase() + why.title.slice(1) : ''), status,
        { id: 'slo-' + m.name, info: attainmentInfo(m, target) }));
    });
    // TTFT has no fixed target, since it grows with the prompt: its quantiles, next to the
    // prompts'.
    var dists = (d.slo && d.slo.distributions) || [];
    var ttft = dists.find(function (x) { return x.name === 'ttft'; });
    var prompt = dists.find(function (x) { return x.unit === 'tokens'; });
    ((d.rates && d.rates.metrics) || []).forEach(function (r) {
      sloRow.appendChild(tile(capital(r.says), [el('span', { text: fmtSI(r.latest) }), el('small', { text: r.unit })],
        rateSub(r, d.rates), statusEl('none', d.rates.flowControl ? 'Flow Control on' : 'Flow Control off'),
        { id: 'rate-' + r.name, info: [{ label: capital(r.says) + ', ' + r.unit, query: r.query || null, text: r.text }]
          .concat((d.rates.notes || []).map(function (n) { return { label: 'Note', text: n }; })) }));
    });
    if (ttft) {
      sloRow.appendChild(tile(capital(ttft.says) + ', p90', [el('span', { text: fmtQ(ttft, qLatest(ttft, 1)) })],
        'p50 ' + fmtQ(ttft, qLatest(ttft, 0)) + ' · p99 ' + fmtQ(ttft, qLatest(ttft, 2)) +
        (prompt ? ' · prompts p50 ' + fmtQ(prompt, qLatest(prompt, 0)) + ', p90 ' + fmtQ(prompt, qLatest(prompt, 1)) : ''),
        statusEl('none', 'No fixed target: it grows with the prompt')));
    }
    var roles = d.roles || [];
    roles.forEach(function (r) {
      var cur = r.latest && isNum(r.latest.current) ? r.latest.current : r.replicas;
      var fin = r.latest ? r.latest.final : null;
      var dd = isNum(fin) && isNum(cur) ? fin - cur : null;
      var lw = r.latest || {};
      var st = lw.severity === 'warning'
        ? statusEl('warn', lw.bound === 'max' && isNum(lw.asked) ? 'At its maximum, ' + (lw.asked - fin) + ' short' : 'Cannot size: a signal is missing')
        : dd == null ? statusEl('none', 'No recommendation') : dd > 0 ? statusEl('up', 'Add ' + dd) : dd < 0 ? el('span', { class: 'status none' }, icon('down'), 'Remove ' + (-dd)) : statusEl('good', 'Keep');
      var lt = r.latest || {};
      var ask = isNum(lt.asked) ? 'signals ask for ' + fmtInt(Math.max(0, lt.asked)) + (lt.bound === 'min' ? ', below the minimum of ' + r.min : lt.bound === 'max' ? ', above the maximum of ' + r.max : '') + ' · ' : '';
      capRow.appendChild(tile(capital(r.name) + ' replicas', arrowValue(cur, fin),
        ask + fmtInt(r.ready) + ' ready · bounds ' + r.min + ' to ' + r.max + ' · ' + gpuUnit(r) + (r.gpus ? ' · ' + gpuLine(r.gpus) : ''), st, { id: 'replicas-' + r.name }));
    });
    // The GPUs of all the roles together, and what the recommendation saves or needs.
    var g = d.gpus;
    if (g) {
      var gst = g.change < 0 ? el('span', { class: 'status none' }, icon('down'), 'Saves ' + fmtGpus(-g.change))
        : g.change > 0 ? statusEl('up', 'Needs ' + fmtGpus(g.change, true)) : statusEl('good', 'No change');
      capRow.appendChild(tile('GPUs', arrowValue(g.current, g.recommended), roles.filter(function (r) { return r.gpus; }).map(function (r) {
        return r.name + ' ' + gpuChange(r.gpus);
      }).join(' · '), gst, { id: 'gpus', info: [{ label: 'GPUs', text: 'Replicas times the GPUs each replica requests (the */gpu limits of its pods; for a LeaderWorkerSet, of its whole group), now and at the recommended size. These are requested GPUs: they are free for other work only when nothing else holds their nodes.' }] }));
    }
    if (sloRow.childNodes.length) box.appendChild(sloRow);
    box.appendChild(capRow);
    arrange(sloRow, 'kpi-slo');
    arrange(capRow, 'kpi-replicas');
    patchChildren($('kpis'), box);
  }

  // How an attainment tile is calculated, from the histogram it reads.
  function attainmentInfo(m, target) {
    return [{ label: capital(m.says) + ' attainment', query: m.query,
      text: 'The share of requests whose ' + m.says + ' is at most ' + fmtLatency(m.threshold, m.unit) + ', over the last ' + (m.window || '2m') +
        ': the rate of ' + (m.histogram || 'the histogram') + '_bucket, summed by le, gives how many requests fell in each bucket. ' +
        'The count at the threshold is interpolated linearly inside the bucket that holds it, as histogram_quantile() does, and divided by the total count (the +Inf bucket). ' +
        'The tile shows the latest point; it meets the target when the share is at least ' + fmtPct(target) + '. No request finishing in the window reads "no data".' }];
  }
  function rateSub(r, rates) {
    var other = (rates.metrics || []).filter(function (x) { return x !== r; })[0];
    var role = rates.role;
    var what = r.name === 'incoming' ? 'prompt tokens reaching the model' : 'prompt tokens the ' + role + ' pods finish';
    if (r.name === 'incoming' && other && isNum(r.latest) && isNum(other.latest)) {
      var d = r.latest - other.latest;
      what += ' · ' + (Math.abs(d) <= 0.02 * Math.max(r.latest, other.latest) ? 'matches outgoing' : (d > 0 ? fmtSI(d) + ' more than outgoing: work piles up' : fmtSI(-d) + ' less than outgoing: the backlog drains'));
    }
    return what;
  }

  // How the need chart's forecast is computed, with the numbers it used, for its ⓘ: the
  // method, each forecast term's rates (latest read and fitted trend), and why the other
  // terms have none.
  function forecastInfo(fc) {
    var out = [{ label: 'Forecast', text: fc.method }];
    (fc.terms || []).forEach(function (t) {
      out.push({ label: capital(t.label) + ', forecast', text: t.inputs.map(function (f) {
        var perMin = f.slope * 60;
        return f.says + ': ' + fmtSI(f.latest) + ' now, ' + (perMin >= 0 ? '+' : '') + fmtSI(perMin) + ' per minute, fitted to ' + f.points + ' reads';
      }).join('; ') + '.' });
    });
    (fc.skipped || []).forEach(function (t) {
      out.push({ label: capital(t.label), text: 'No forecast: ' + t.why + '.' });
    });
    return out;
  }

  function capital(s) { s = String(s || ''); return s.charAt(0).toUpperCase() + s.slice(1); }

  // The range itself: only a role's need chart runs past now, into its forecast.
  function xDomain(d) { return [d.start, d.end]; }

  function callout(title, sentences, chips, quiet) {
    var body = el('div', null, el('div', { class: 'callout-title', text: title }));
    sentences.forEach(function (s) { body.appendChild(el('p', { text: s })); });
    if (chips && chips.length) body.appendChild(el('div', { class: 'chips' }, chips.map(function (c) { return el('span', { class: 'chip', text: c }); })));
    return el('div', { class: 'callout' + (quiet ? ' quiet' : '') }, icon('clock'), body);
  }

  function renderSlo(d) {
    var box = el('section');
    buildSlo(d, box);
    patchChildren($('slo'), box);
  }
  function buildSlo(d, box) {
    if (!d.slo) {
      box.appendChild(el('div', { class: 'card-head' }, el('div', { class: 'grow' }, el('h2', { id: 'slo-title', text: 'Service level' }))));
      box.appendChild(el('p', { class: 'hint', text: 'This template defines no latency objective.' }));
      sloCharts(d, box, []);
      return;
    }
    var s = d.slo;
    var metrics = s.metrics || [];
    var hasPeak = (d.roles || []).some(function (r) {
      return r.calibration && r.calibration.kind === 'peak';
    });
    box.appendChild(el('div', { class: 'card-head' },
      el('div', { class: 'grow' }, el('h2', { id: 'slo-title', text: 'Service level' }),
        el('div', { class: 'meta', text: 'Share of requests under each latency threshold, against the ' + fmtPct(s.target) + ' target. This panel shows time to first token as a distribution alongside prompt length.' +
          (hasPeak ? ' The knee comparison checks the share of prefill requests with queue time ≤ slo.queue at the peak. With Flow Control on, the time requests wait in the EPP must meet the same target. Missing or unknown attainment means no raise.' : '') })),
      el('div', { class: 'slo-targets' }, metrics.map(function (m) { return el('span', { class: 'chip', text: (m.says ? capital(m.says) : m.name) + ' under ' + fmtLatency(m.threshold, m.unit) }); }),
        el('button', { type: 'button', class: 'btn btn-small', text: 'Change', onclick: openDrawer }))));
    metrics.forEach(function (m) { if (m.diagnosis) box.appendChild(diagnosisBox(m)); });
    if (d.live && s.prediction && s.prediction.length) box.appendChild(callout('Outlook', s.prediction));
    else if (d.live && metrics.length) box.appendChild(callout('Outlook', ['At the current pace, attainment stays at or above the target for the next ' + fmtDuration(state.horizon * 60) + '.'], null, true));
    if (!metrics.length) { box.appendChild(el('p', { class: 'hint', text: 'This template defines no latency objective.' })); sloCharts(d, box, []); return; }
    var lo = isNum(s.target) ? s.target : 1;
    metrics.forEach(function (m) { (m.values || []).forEach(function (v) { if (isNum(v)) lo = Math.min(lo, v); }); });
    var yMin = Math.max(0, Math.floor((lo - Math.max(0.02, (1 - lo) * 0.25)) * 50) / 50);
    var spec = {
      id: 'slo', title: 'Attainment', sub: 'percent of requests', height: 220,
      queries: [].concat.apply([], metrics.filter(function (m) { return m.query; }).map(function (m) { return attainmentInfo(m, s.target); })),
      times: d.times, x: xDomain(d), now: d.live ? d.now : null,
      yMin: yMin, yMax: 1, fmt: function (v) { return fmtPct(v); }, tick: function (v) { return trimNum((v * 100).toFixed(1)) + '%'; },
      below: isNum(s.target) ? s.target : null,
      refs: isNum(s.target) ? [{ y: s.target, label: 'target ' + fmtPct(s.target) }] : [],
      series: metrics.map(function (m, i) { return { label: capital(m.says || m.name), color: SLO_COLORS[i % SLO_COLORS.length], values: m.values, width: 2 }; })
    };
    var blocks = [chartBlock(spec)];
    (s.distributions || []).forEach(function (m) { blocks.push(chartBlock(distSpec(d, m))); });
    sloCharts(d, box, blocks);
  }
  // The service level's charts, then the model's incoming and outgoing prompt-token rates,
  // which every template gets: panels of one grid.
  function sloCharts(d, box, blocks) {
    var rates = (d.rates && d.rates.metrics) || [];
    rates.forEach(function (r, i) {
      blocks.push(chartBlock({
        id: 'rate-' + r.name, title: capital(r.says), sub: r.unit + (r.name === 'incoming' ? ', prompt tokens reaching the model' : ', prompt tokens the ' + d.rates.role + ' pods finish'), height: 200,
        queries: [{ label: capital(r.says) + ', ' + r.unit, query: r.query || null, text: r.text }]
          .concat((d.rates.notes || []).map(function (n) { return { label: 'Note', text: n }; })),
        times: d.times, x: xDomain(d), now: d.live ? d.now : null, yMin: 0, fmt: fmtSI,
        series: [{ label: capital(r.says), color: i ? 'var(--s5)' : 'var(--s3)', values: r.values, width: 2, area: true }]
      }));
    });
    if (!blocks.length) return;
    var grid = el('div', { class: 'chart-grid' }, blocks);
    box.appendChild(grid);
    arrange(grid, 'charts-service-level');
  }
  var Q_COLORS = ['var(--s3)', 'var(--s7)', 'var(--s5)'];
  // A distribution over time: one line per quantile.
  function distSpec(d, m) {
    var tokens = m.unit === 'tokens';
    return {
      id: 'dist-' + m.name, title: capital(m.says), sub: (tokens ? 'tokens' : 'seconds') + ', by quantile', height: 200,
      queries: [{ label: capital(m.says) + ': each quantile interpolated in the buckets of', query: m.query }],
      times: d.times, x: xDomain(d), now: d.live ? d.now : null, yMin: 0,
      fmt: function (v) { return fmtQ(m, v); },
      tick: tokens ? null : function (v) { return v === 0 ? '0' : fmtLatency(v); },
      series: (m.quantiles || []).map(function (q, i) {
        return { label: 'p' + trimNum(String(q.q * 100)), color: Q_COLORS[i % Q_COLORS.length], values: q.values, width: i === 1 ? 2.25 : 1.5, dash: i === 1 ? null : '4 3' };
      })
    };
  }

  // ---------- calibration ----------
  // How the template's calibrated capacity (prefill.knee, say) fares against the range: each
  // point is the load one Ready replica carried and the attainment that capacity protects.
  // For kind "peak", compare the highest observed rate with the configured knee.
  var CAL_ICONS = { 'too-high': 'warn', tight: 'warn', agrees: 'good', conservative: 'up', unproven: 'none', untested: 'none', 'no-data': 'none', low: 'up' };
  function calibrationBlock(r) {
    var c = r.calibration;
    var box = el('div', { class: 'calibration' });
    if (c.modelLabel && c.templateModel && c.modelLabel.toLowerCase() !== c.templateModel.toLowerCase()) {
      // The template's constants were measured on another model: the parameter and the
      // load axis are in its units, so the panel cannot judge this model until they are
      // calibrated for the model it runs.
      box.appendChild(el('div', { class: 'callout advice-box calibration-box' }, icon('warn'),
        el('div', null, el('div', { class: 'callout-title', text: 'Calibrated for another model' }),
          el('div', { class: 'advice' }, el('p', null, el('b', { text: 'This is ' + c.modelLabel + '. ' }),
            'The template\'s constants were calibrated for ' + c.templateModel + ', so ' + c.parameter
            + ' and this panel\'s load axis are in its units. Calibrate them for ' + c.modelLabel
            + ' before trusting the bounds.')))));
    }
    box.appendChild(adviceBox([{ title: c.title, text: c.text, set: c.set }],
      { title: 'Calibration of ' + c.parameter, icon: CAL_ICONS[c.verdict] || 'none', cls: 'calibration-box' }));
    if (c.kind === 'peak') return peakBlock(r, c, box);
    if (!c.points.length) return box;
    var unit = c.unit ? ' (' + c.unit + ')' : '';
    box.appendChild(chartBlock({
      id: 'role-' + r.name + '-cal', scatter: true, cal: c, height: 260,
      title: capital(c.says) + ' attainment by load', sub: 'each point is one moment of the range; load per Ready ' + c.per + unit,
      queries: [{ label: 'Load: trigger ' + c.load + ', divided by the Ready ' + c.per + 's at each moment', query: c.loadQuery },
        { label: capital(c.says) + ' attainment: the share under ' + fmtLatency(c.threshold) + ', from the buckets of', query: c.sloQuery }],
      series: [{ label: 'Moments of the range', color: 'var(--s7)' }],
      fmt: function (v) { return fmtSI(v); }
    }));
    return box;
  }
  function peakBlock(r, c, box) {
    if (!c.pods.length) return box;
    var unit = c.unit ? ', ' + c.unit : '';
    var who = c.per === 'group' ? 'group' : 'pod';
    var spec = { id: 'role-' + r.name + '-peak', title: 'Most computed per ' + who, queries: [{ label: 'Each ' + who + '\'s one-minute samples over the last ' + c.lookback, query: c.query }] };
    var tb = el('tbody');
    c.pods.forEach(function (p) {
      tb.appendChild(el('tr', null, el('td', { text: p.pod || '—' }), el('td', { text: fmtSI(p.peak) }),
        el('td', { text: fmtPct(p.peak / c.value) }), el('td', { text: fmtPct(p.peak / c.sized) })));
    });
    box.appendChild(el('div', { class: 'chart-block' },
      el('div', { class: 'chart-title' }, el('h3', { text: 'Most computed per ' + who }),
        el('span', { class: 'sub', text: 'over the last ' + c.lookback + unit }), panelTools(queryInfo(spec))),
      el('div', { class: 'table-view' }, el('table', null, el('thead', null, el('tr', null,
        el('th', { text: capital(who) }), el('th', { text: 'Most computed' + unit }),
        el('th', { text: 'Of ' + c.parameter + ' ' + fmtSI(c.value) }),
        el('th', { text: 'Of the ' + fmtSI(c.sized) + ' sized to' }))), tb))));
    return box;
  }
  function calLines(c) {
    var out = [{ x: c.value, label: c.parameter + ' ' + fmtSI(c.value), cls: 'refline solid' }];
    if (c.scale !== 1) out.push({ x: c.sized, label: 'sized to ' + fmtSI(c.sized), cls: 'refline' });
    if (isNum(c.knee)) out.push({ x: c.knee, label: 'misses begin ' + fmtSI(c.knee), cls: 'refline data-knee' });
    return out;
  }
  function drawScatter(host, spec) {
    var W = host.clientWidth;
    if (!W) return;
    var c = spec.cal, H = spec.height, m = { top: 40, right: 56, bottom: 34, left: 48 };
    var pw = Math.max(40, W - m.left - m.right), ph = H - m.top - m.bottom;
    var lines = calLines(c);
    var xHi = Math.max.apply(null, c.points.map(function (p) { return p[1]; }).concat(lines.map(function (l) { return l.x; }))) * 1.05 || 1;
    var xt = yTicks(0, xHi, Math.max(3, Math.floor(pw / 90)));
    xHi = Math.max(xHi, xt[xt.length - 1]);
    var yLo = Math.min(c.target, Math.min.apply(null, c.points.map(function (p) { return p[2]; })));
    yLo = Math.max(0, Math.floor((yLo - Math.max(0.02, (1 - yLo) * 0.1)) * 20) / 20);
    var x = function (v) { return m.left + v / xHi * pw; };
    var y = function (v) { return m.top + ph - (v - yLo) / (1 - yLo || 1) * ph; };
    var svg = sv('svg', { width: W, height: H, viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': spec.title + ', ' + spec.sub });
    svg.appendChild(sv('rect', { class: 'miss-wash', x: m.left, y: y(c.target), width: pw, height: m.top + ph - y(c.target) }));
    var gAxis = sv('g', { class: 'axis' });
    yTicks(yLo, 1, 4).forEach(function (v) {
      var py = Math.round(y(v)) + 0.5;
      gAxis.appendChild(sv('line', { class: v === yLo ? 'baseline' : 'gridline', x1: m.left, x2: m.left + pw, y1: py, y2: py }));
      gAxis.appendChild(sv('text', { x: m.left - 8, y: py + 3.5, 'text-anchor': 'end', text: trimNum((v * 100).toFixed(0)) + '%' }));
    });
    xt.forEach(function (v) {
      var px = Math.round(x(v)) + 0.5;
      gAxis.appendChild(sv('line', { class: 'baseline', x1: px, x2: px, y1: m.top + ph, y2: m.top + ph + 4 }));
      gAxis.appendChild(sv('text', { x: px, y: m.top + ph + 16, 'text-anchor': 'middle', text: fmtSI(v) }));
    });
    gAxis.appendChild(sv('text', { class: 'axis-title', x: m.left + pw, y: m.top + ph + 30, 'text-anchor': 'end', text: 'load per Ready ' + c.per + (c.unit ? ', ' + c.unit : '') }));
    svg.appendChild(gAxis);
    var ty = Math.round(y(c.target)) + 0.5;
    svg.appendChild(sv('line', { class: 'refline', x1: m.left, x2: m.left + pw, y1: ty, y2: ty }));
    svg.appendChild(sv('text', { class: 'ref-label', x: m.left + pw + 6, y: ty + 3.5, text: 'target ' + fmtPct(c.target) }));
    // Vertical lines: the parameter, the load each replica is sized to, where misses begin.
    var used = [];
    lines.slice().sort(function (a, b) { return a.x - b.x; }).forEach(function (l) {
      var px = Math.round(x(l.x)) + 0.5;
      svg.appendChild(sv('line', { class: l.cls, x1: px, x2: px, y1: m.top, y2: m.top + ph }));
      // Labels that would overlap stack upward.
      var ly = m.top - 6;
      while (used.some(function (u) { return Math.abs(u.x - px) < 120 && u.y === ly; })) ly -= 12;
      used.push({ x: px, y: ly });
      svg.appendChild(sv('text', { class: 'ref-label', x: px, y: ly, 'text-anchor': px > m.left + pw - 60 ? 'end' : 'middle', text: l.label }));
    });
    var gDots = sv('g', { class: 'dots' });
    var dots = c.points.map(function (p) {
      var d = { cx: x(p[1]), cy: y(p[2]), p: p };
      var dot = sv('circle', { cx: d.cx.toFixed(1), cy: d.cy.toFixed(1), r: 4, class: 'cal-dot' });
      gDots.appendChild(dot);
      return d;
    });
    svg.appendChild(gDots);
    var hover = sv('circle', { r: 6, class: 'cal-hover', visibility: 'hidden' });
    svg.appendChild(hover);
    var hit = sv('rect', { class: 'hit', x: m.left, y: m.top, width: pw, height: ph });
    svg.appendChild(hit);
    function near(ev) {
      var b = svg.getBoundingClientRect(), mx = ev.clientX - b.left, my = ev.clientY - b.top, best = null, bd = 196;
      dots.forEach(function (d) { var dd = (d.cx - mx) * (d.cx - mx) + (d.cy - my) * (d.cy - my); if (dd < bd) { bd = dd; best = d; } });
      return best;
    }
    hit.addEventListener('mousemove', function (ev) {
      var d = near(ev), tt = $('tooltip');
      if (!d) { hover.setAttribute('visibility', 'hidden'); tt.hidden = true; return; }
      hover.setAttribute('cx', d.cx); hover.setAttribute('cy', d.cy); hover.setAttribute('visibility', 'visible');
      clear(tt);
      tt.appendChild(el('div', { class: 'tt-time', text: fmtDateTime(d.p[0]) }));
      tt.appendChild(el('div', { class: 'tt-row' }, el('span'), el('span', { class: 'tt-val', text: fmtSI(d.p[1]) }), el('span', { class: 'tt-lab', text: 'per Ready ' + c.per + (c.unit ? ', ' + c.unit : '') })));
      tt.appendChild(el('div', { class: 'tt-row' }, el('span'), el('span', { class: 'tt-val', text: fmtPct(d.p[2]) }), el('span', { class: 'tt-lab', text: c.says + ' attainment' })));
      tt.hidden = false;
      var w = tt.offsetWidth, h = tt.offsetHeight, left = ev.clientX + 14, top = ev.clientY + 14;
      if (left + w > window.innerWidth - 8) left = ev.clientX - w - 14;
      if (top + h > window.innerHeight - 8) top = ev.clientY - h - 14;
      tt.style.left = Math.max(8, left) + 'px'; tt.style.top = Math.max(8, top) + 'px';
    });
    hit.addEventListener('mouseleave', function () { hover.setAttribute('visibility', 'hidden'); $('tooltip').hidden = true; });
    clear(host);
    host.appendChild(svg);
  }
  function scatterTable(spec) {
    var c = spec.cal;
    var tb = el('tbody');
    c.points.forEach(function (p) {
      tb.appendChild(el('tr', null, el('td', { text: fmtDateTime(p[0]) }), el('td', { text: fmtSI(p[1]) }), el('td', { text: fmtPct(p[2]) })));
    });
    return el('table', null, el('thead', null, el('tr', null, el('th', { text: 'Time' }),
      el('th', { text: 'Load per Ready ' + c.per + (c.unit ? ', ' + c.unit : '') }), el('th', { text: capital(c.says) + ' attainment' }))), tb);
  }

  // What the signals ask for next to what the configuration sets, and the bound between.
  function verdict(r, latest) {
    if (!isNum(latest.final)) return null;
    var bound = latest.bound === 'min' ? 'held at the minimum of ' + r.min
      : latest.bound === 'max' ? 'capped at the maximum of ' + r.max : 'within the bounds of ' + r.min + ' to ' + r.max;
    return el('div', { class: 'verdict' + (latest.severity === 'warning' ? ' warning' : latest.bound ? ' bound' : '') },
      el('div', { class: 'verdict-item' }, el('span', { class: 'verdict-label', text: 'Signals ask for' }),
        el('span', { class: 'verdict-value', text: isNum(latest.asked) ? fmtInt(Math.max(0, latest.asked)) : '—' })),
      el('div', { class: 'verdict-item' }, el('span', { class: 'verdict-label', text: 'Configuration sets' }),
        el('span', { class: 'verdict-value', text: fmtInt(latest.final) }),
        el('span', { class: 'verdict-note', text: bound })));
  }

  // Changes to the bounds the range supports, each with a button that tries it.
  // opts: {title, intro, icon, cls}; by default, a role's tuning recommendations.
  function adviceBox(items, opts) {
    opts = opts || {};
    var ov = currentOverrides();
    var body = el('div', null, el('div', { class: 'callout-title', text: opts.title || (items.length > 1 ? 'Recommendations' : 'Recommendation') }));
    if (opts.intro) body.appendChild(el('p', { class: 'advice-intro', text: opts.intro }));
    items.forEach(function (a) {
      var row = el('div', { class: 'advice' }, el('p', null, a.category ? el('span', { class: 'advice-kind', text: a.category }) : null, el('b', { text: a.title + '. ' }), a.text));
      if (a.set) {
        var keys = Object.keys(a.set);
        var applied = keys.every(function (k) { return ov[k] === a.set[k]; });
        var btn = el('button', { type: 'button', class: 'btn btn-small', text: applied ? 'Undo' : 'Try it',
          title: applied ? 'Go back to the template value' : 'Apply it as an override in this dashboard and see what the configuration would do. It changes nothing on the cluster: the ScaledObject KEDA runs stays as it is.',
          onclick: function () {
            var o = Object.assign({}, currentOverrides());
            keys.forEach(function (k) { if (applied) delete o[k]; else o[k] = a.set[k]; });
            setOverrides(o);
            saveState(); loadTimeline();
          } });
        row.appendChild(el('div', { class: 'advice-actions' }, btn,
          el('span', { class: 'meta', text: keys.map(function (k) { return k + ' = ' + a.set[k]; }).join(', ') +
            (applied ? ', applied in this dashboard only: the cluster is unchanged' : ', in this dashboard only, not on the cluster') })));
      }
      body.appendChild(row);
    });
    return el('div', { class: 'callout advice-box' + (opts.cls ? ' ' + opts.cls : '') }, icon(opts.icon || (items[0] && items[0].kind === 'lower-min' ? 'down' : 'up')), body);
  }

  // Why a role's attainment was below the target, and what should change.
  var CAUSES = { signals: 'Signals', 'cold-start': 'Cold start', 'not-applied': 'KEDA', capped: 'Maximum',
    window: 'Scale-up window', rate: 'Scale-up rate', capacity: 'Capacity' };
  function diagnosisBox(m) {
    var dg = m.diagnosis;
    var items = (dg.causes || []).map(function (c) {
      return { category: (c.now ? 'Now · ' : '') + (CAUSES[c.cause] || c.cause), title: c.title, text: c.text, set: c.set };
    });
    return adviceBox(items, { title: 'Why ' + (m.says || m.name) + ' attainment is below the target', intro: dg.summary, icon: 'bad', cls: 'diagnosis' });
  }

  // ---------- the deployed ScaledObjects against the template ----------
  function deployedState(d) {
    var roles = (d && d.roles) || [];
    var known = roles.filter(function (r) { return r.deployed; });
    if (!known.length) return null;
    return {
      differ: known.filter(function (r) { return r.deployed.matches === false; }),
      match: known.filter(function (r) { return r.deployed.matches === true; }),
      none: known.filter(function (r) { return !r.deployed.name; })
    };
  }
  // An icon next to the model selector: does the template fit this model? Its capacity
  // constants are measured on one model, so they hold only for that one. Green when the
  // template was calibrated for this model (its pods' llm-d.ai/model label); puzzled, with a
  // warning badge, when it was calibrated for another; plain when it names no model, or the
  // pods carry no label, so there is nothing to compare.
  function modelFace(puzzled) {
    return sv('svg', { class: 'model-face', viewBox: '0 0 16 16', 'aria-hidden': 'true' },
      sv('path', { d: 'M5 1.5v2M8 1.5v2M11 1.5v2M5 12.5v2M8 12.5v2M11 12.5v2M1.5 5h2M1.5 8h2M1.5 11h2M12.5 5h2M12.5 8h2M12.5 11h2',
        stroke: 'currentColor', 'stroke-width': 1.1, 'stroke-linecap': 'round', opacity: 0.55 }),
      sv('rect', { x: 3.5, y: 3.5, width: 9, height: 9, rx: 2.6, fill: 'currentColor', 'fill-opacity': 0.16, stroke: 'currentColor', 'stroke-width': 1.2 }),
      sv('circle', { cx: 6.4, cy: 7.3, r: 0.75, fill: 'currentColor' }),
      sv('circle', { cx: 9.6, cy: 7.3, r: 0.75, fill: 'currentColor' }),
      sv('path', { d: puzzled ? 'M6.6 10.2q1.4-.8 2.8 0' : 'M6.6 9.5q1.4 1.1 2.8 0', fill: 'none', stroke: 'currentColor', 'stroke-width': 0.9, 'stroke-linecap': 'round' }),
      puzzled ? [sv('circle', { cx: 12.6, cy: 3.4, r: 3, fill: 'var(--warning)', stroke: 'var(--surface)', 'stroke-width': 1 }),
        sv('path', { d: 'M12.6 2v1.7M12.6 4.8v.05', stroke: '#fff', 'stroke-width': 1.2, 'stroke-linecap': 'round' })] : null);
  }
  function renderModel(d) {
    var pill = $('model-pill'), st = (d && d.model) || {}, t = (d && d.template) || {};
    pill.hidden = !d || !t.name;
    if (pill.hidden) return;
    var m = st.label || '';
    var fit = !m || !t.model ? 'none' : t.model.toLowerCase() === m.toLowerCase() ? 'fits' : 'mismatch';
    patchChildren(pill, el('span', null, modelFace(fit === 'mismatch')));
    pill.className = 'kpill model-pill' + (fit === 'none' ? '' : ' ' + fit);
    pill.title = fit === 'fits'
      ? 'The template ' + t.name + ' was calibrated for ' + t.model + ', the model this is.'
      : fit === 'mismatch'
        ? 'The template ' + t.name + ' was calibrated for ' + t.model + ', not ' + m + '. Its capacity constants, and the '
          + 'calibration panel\'s load axis, are in ' + t.model + '\'s units: calibrate them for ' + m + ' before trusting the bounds.'
        : t.model
          ? 'The template ' + t.name + ' was calibrated for ' + t.model + ', and the model\'s pods carry no llm-d.ai/model label to compare it with.'
          : 'The template ' + t.name + ' names no model: its constants are targets, such as requests in flight per replica, not measurements of one model.';
    pill.setAttribute('aria-label', pill.title);
  }

  function renderDeployed(d) {
    var pill = $('deployed-pill'), pop = $('deployed-pop');
    var st = deployedState(d);
    if (!st) { clear(pill); clear(pop); pill.hidden = true; pop.hidden = true; return; }
    pill.hidden = false;
    pill.className = 'kpill';
    var names = function (rs) { return rs.map(function (r) { return r.name; }).join(', '); };
    // No words: the template's card and the cluster's, stacked; the tooltip says the rest.
    pill.classList.add('icon-only');
    if (st.differ.length) pill.classList.add('warn');
    else if (st.match.length) pill.classList.add('ok');
    patchChildren(pill, el('span', null, matchIcon(st.differ.length ? 'warn' : st.match.length ? 'good' : null)));
    pill.title = (st.differ.length ? 'The ScaledObjects KEDA runs on the cluster differ from the template: ' + names(st.differ)
      : st.match.length ? 'Deployed KEDA matches the template' + (st.none.length ? '; ' + names(st.none) + ' has no ScaledObject' : '')
      : 'No ScaledObject scales this model') + '. Click for the details.';
    pill.setAttribute('aria-label', pill.title);
    var fresh = el('div');
    var heading = 'Deployed KEDA against ' + (d.template && d.template.name);
    var badge = st.differ.length ? 'warn' : st.match.length ? 'good' : null;
    fresh.appendChild(el('div', { class: 'deployed-pop-title', title: heading, role: 'img', 'aria-label': heading }, matchIcon(badge)));
    (d.roles || []).forEach(function (r) {
      var dp = r.deployed;
      if (!dp) return;
      var row = el('div', { class: 'deployed-row' });
      row.appendChild(el('div', { class: 'deployed-role' }, el('b', { text: capital(r.name) }),
        el('span', { class: 'meta', text: dp.name ? ' ScaledObject ' + dp.name : ' no ScaledObject scales ' + r.deployment })));
      if (dp.matches === true) row.appendChild(el('div', { class: 'status good' }, icon('good'), 'Matches the template'));
      if (dp.matches === false) {
        row.appendChild(el('div', { class: 'status warn' }, icon('warn'), 'Differs from the template'));
        row.appendChild(el('ul', null, dp.diffs.map(function (x) { return el('li', { text: x }); })));
        if (dp.latest) row.appendChild(el('p', { class: 'meta', text: 'Replayed on the same history, it would ' + dp.latest.headline + ' now. The charts draw it as “Deployed KEDA would set”.' }));
        if (dp.error) row.appendChild(el('p', { class: 'meta', text: dp.error }));
      }
      fresh.appendChild(row);
    });
    fresh.appendChild(el('p', { class: 'meta' }, el('button', { type: 'button', class: 'link-btn', text: 'Compare every parameter with the deployed values',
      onclick: function () {
        $('deployed-pop').hidden = true; $('deployed-pill').setAttribute('aria-expanded', 'false');
        openTemplates();
      } })));
    patchChildren(pop, fresh);
  }
  // The template's card and the cluster's, stacked, with a badge: a tick when they match,
  // a warning when they differ, none when nothing is deployed.
  function matchIcon(badge) {
    var marks = {
      good: [sv('circle', { cx: 17.5, cy: 17.5, r: 5.8, fill: 'var(--good)', stroke: 'var(--surface)', 'stroke-width': 1.4 }),
        sv('path', { d: 'M14.9 17.7l1.8 1.8 3.3-3.6', fill: 'none', stroke: '#fff', 'stroke-width': 1.9, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' })],
      warn: [sv('circle', { cx: 17.5, cy: 17.5, r: 5.8, fill: 'var(--warning)', stroke: 'var(--surface)', 'stroke-width': 1.4 }),
        sv('path', { d: 'M17.5 14.8v3.2M17.5 20.2v.1', stroke: '#fff', 'stroke-width': 1.9, 'stroke-linecap': 'round' })]
    };
    return sv('svg', { class: 'match-icon', viewBox: '0 0 24 24', 'aria-hidden': 'true' },
      [sv('rect', { x: 2.5, y: 2.5, width: 12, height: 15, rx: 2.5, fill: 'var(--surface)', stroke: 'currentColor', 'stroke-width': 1.4, opacity: 0.5 }),
        sv('rect', { x: 6.5, y: 5.5, width: 12, height: 15, rx: 2.5, fill: 'var(--surface)', stroke: 'currentColor', 'stroke-width': 1.4 }),
        sv('path', { d: 'M9.5 10h6M9.5 13h3.5', stroke: 'currentColor', 'stroke-width': 1.4, 'stroke-linecap': 'round' })]
        .concat(marks[badge] || []));
  }
  function deployedNote(r) {
    var dp = r.deployed;
    var body = el('div', null, el('div', { class: 'callout-title', text: 'Deployed KEDA differs from the template' }),
      el('p', { text: 'ScaledObject ' + dp.name + ' differs: ' + dp.diffs.join('; ') + '.' }));
    if (dp.latest) body.appendChild(el('p', null, 'Replayed on the same history, it would ', el('b', { text: dp.latest.headline }),
      ' now, where the template would ', el('b', { text: (r.latest && r.latest.headline) || 'decide nothing' }), '.'));
    if (dp.error) body.appendChild(el('p', { text: dp.error }));
    return el('div', { class: 'callout deployed-note' }, icon('warn'), body);
  }

  function renderRole(d, r) {
    var card = el('section', { class: 'card role', 'aria-label': r.name, 'data-key': 'role-' + r.name });
    var latest = r.latest || {};
    var changing = isNum(latest.final) && isNum(latest.current) && latest.final !== latest.current;
    var head = el('div', { class: 'grow' },
      el('div', { class: 'role-name' }, el('span', { class: 'role-badge', text: r.name }),
        el('span', { class: 'meta', text: workloadName(r) + ' · ' + fmtInt(r.replicas) + ' requested, ' + fmtInt(r.ready) + ' ready · bounds ' + r.min + ' to ' + r.max + ' · ' + gpuUnit(r) })),
      // The headline names the bound; the strip below sets the two numbers side by side.
      el('h2', { class: 'headline' + (latest.severity === 'warning' ? ' warning' : changing ? ' change' : '') },
        latest.severity === 'warning' ? icon('warn') : null,
        capital(String(latest.headline || 'No recommendation').split(/ \(the |; the signals/)[0])),
      verdict(r, latest),
      latest.reasons && latest.reasons.length ? el('ul', { class: 'reasons' }, latest.reasons.map(function (t) { return el('li', { text: t }); })) : null);
    card.appendChild(el('div', { class: 'card-head' }, head));
    if (r.advice && r.advice.length) card.appendChild(adviceBox(r.advice));
    var p = r.prediction;
    if (d.live && p) {
      var chips = [];
      if (isNum(p.exceedsCurrentIn)) chips.push(p.exceedsCurrentIn <= 0 ? 'Already needs more than ' + r.replicas : 'Needs more than ' + r.replicas + ' in ' + fmtDuration(p.exceedsCurrentIn));
      if (isNum(p.violatesIn) && !isNum(p.exceedsMaxIn)) chips.push(p.violatesIn <= 0 ? 'SLO at risk now' : 'SLO at risk in ' + fmtDuration(p.violatesIn));
      if (isNum(p.exceedsMaxIn)) chips.push(p.exceedsMaxIn <= 0 ? 'Already over its maximum of ' + r.max : 'Over its maximum of ' + r.max + ' in ' + fmtDuration(p.exceedsMaxIn));
      var sent = p.sentences && p.sentences.length ? p.sentences : ['The projection stays within the current ' + fmtInt(r.replicas) + ' replicas for the next ' + fmtDuration(state.horizon * 60) + '.'];
      card.appendChild(callout('Outlook', sent, chips, !(p.sentences && p.sentences.length)));
    }
    // The deployed ScaledObject, when it differs from the template and the advisor replays it.
    var dep2 = r.deployed && r.deployed.matches === false && r.deployed.recommended ? r.deployed : null;
    if (r.deployed && r.deployed.matches === false) card.appendChild(deployedNote(r));
    var grid = el('div', { class: 'chart-grid' });
    var X = xDomain(d), now = d.live ? d.now : null;
    var id = 'role-' + r.name;
    grid.appendChild(chartBlock({
      id: id + '-replicas', title: 'Replicas', sub: 'requested, ready, recommended and what the signals ask for', height: 220,
      queries: r.queries ? [{ label: 'Requested', query: r.queries.requested }, { label: 'Ready', query: r.queries.ready },
        { label: 'Recommended', text: 'Not a query: the advisor replays KEDA and the HPA over the triggers at each point, within the bounds.' },
        { label: 'Signals ask', text: 'Not a query: the replicas the scaling formula asks for at each point, before the bounds and the scaling behavior.' }] : null,
      times: d.times, x: X, now: now, integer: true, yMin: 0, fmt: fmtInt,
      refs: [{ y: r.max, label: 'max ' + r.max, solid: true }, { y: r.min, label: 'min ' + r.min, solid: true }]
        .concat(dep2 && dep2.max !== r.max ? [{ y: dep2.max, label: 'deployed max ' + dep2.max }] : []),
      series: [
        { label: 'Ready', color: C_ACTUAL, values: r.ready_series, step: true, width: 4, opacity: 0.28 },
        { label: 'Requested', color: C_ACTUAL, values: r.actual, step: true, width: 3.5 },
        { label: dep2 ? 'Recommended (template)' : 'Recommended', color: C_REC, values: r.recommended, step: true, width: 1.75 },
        { label: 'Signals ask', color: C_ASK, values: r.asked, step: true, width: 1.5, dash: '2 3' }
      ].concat(dep2 ? [{ label: 'Deployed KEDA would set', color: C_DEPLOYED, values: dep2.recommended, step: true, width: 2.25, dash: '7 4' }] : [])
    }));
    // The need is the largest term: a wide band behind the terms, so the term that drives it shows.
    var fc = d.live && r.forecast && r.forecast.terms && r.forecast.terms.length ? r.forecast : null;
    var needSeries = [{ label: 'Need, the largest', color: C_NEED, values: r.need, width: 9, opacity: 0.2, band: true }];
    needSeries.push({ label: 'Requested', color: C_ACTUAL, values: r.actual, step: true, width: 1.5 });
    (r.terms || []).forEach(function (t, i) {
      needSeries.push({ label: capital(t.label), color: TERM_COLORS[i % TERM_COLORS.length], values: t.values, width: 2 });
    });
    if (fc) {
      fc.terms.forEach(function (t) {
        needSeries.push({ label: capital(t.label) + ', forecast', color: TERM_COLORS[t.index % TERM_COLORS.length], values: t.values, times: fc.times, width: 2, dash: '5 4', legend: false, forecast: true });
      });
    }
    var needX = fc ? [X[0], Math.max(X[1], fc.times[fc.times.length - 1])] : X;
    var needBlock = chartBlock({
      id: id + '-need', title: 'Need by signal', sub: 'replicas each signal asks for', height: 220,
      queries: (r.formula ? [{ label: 'Not a query: each line is one term of the scaling formula, over the triggers below', query: r.formula }] : [])
        .concat(d.live && r.forecast ? forecastInfo(r.forecast) : []),
      times: d.times, x: needX, now: fc ? now : null, yMin: 0, fmt: fmtReplicas, extraLegend: fc ? [{ label: 'Forecast', color: 'var(--ink-2)', dash: '5 4', width: 2 }] : null,
      refs: [{ y: r.max, label: 'max ' + r.max, solid: true }],
      series: needSeries
    });
    grid.appendChild(needBlock);
    // Live demand against what the replicas carry now, and with one replica more or fewer.
    var tp = d.throughput && d.throughput[r.name];
    if (tp) {
      var fmtU = function (v) { return fmtSI(v) + ' ' + (tp.unit.indexOf('tok') >= 0 ? 'tok/s' : 'requests'); };
      var n = tp.readyNow, more = Math.min(tp.max, n + 1), fewer = Math.max(tp.min, n - 1);
      var pct = function (k) { return isNum(tp.demandNow) && k ? ' (' + fmtPct(tp.demandNow / (k * tp.capacity)) + ' used)' : ''; };
      var tBlock = chartBlock({
        id: id + '-throughput', title: 'Throughput', sub: tp.unit + ': demand now, and what the replicas can carry', height: 220,
        queries: [{ label: 'Demand', text: r.name === 'prefill' ? 'Not a query: offered × comp / done, the uncached prompt work the router sends to prefill (see the raw signals).' : 'The conc signal: the requests running and waiting on decode.' },
          { label: 'Can carry', text: 'Not a query: Ready replicas × ' + fmtSI(tp.capacity) + ' per replica (' + tp.source + ').' }],
        times: d.times, x: X, now: now, yMin: 0, fmt: fmtSI,
        series: [{ label: 'Demand now', color: C_ACTUAL, values: tp.demand, width: 1.5, area: true },
          { label: 'Can carry with the replicas Ready', color: C_REC, values: tp.atReady, step: true, width: 2 },
          { label: 'With one more', color: C_REC, values: tp.plusOne, step: true, width: 1.25, dash: '6 4', opacity: 0.7 },
          { label: 'With one fewer', color: C_ASK, values: tp.minusOne, step: true, width: 1.25, dash: '2 3', opacity: 0.7 }]
      });
      tBlock.appendChild(el('p', { class: 'signal-usage', text: isNum(n) ?
        'Now ' + n + ' replicas can carry ' + fmtU(n * tp.capacity) + '; demand is ' + fmtU(tp.demandNow) + pct(n) + '. ' +
        'With ' + more + ': ' + fmtU(more * tp.capacity) + pct(more) + '. With ' + fewer + ': ' + fmtU(fewer * tp.capacity) + pct(fewer) + '. ' +
        'The fewest replicas that carry the peak of this range (' + fmtU(tp.peak) + '): ' + tp.fewestForPeak + '.' : 'No Ready replicas in the range.' }));
      grid.appendChild(tBlock);
    }
    card.appendChild(grid);
    arrange(grid, 'charts-' + r.name);
    if (r.calibration) card.appendChild(calibrationBlock(r));

    var sigs = r.signals || [];
    if (sigs.length) {
      var det = el('details', { class: 'signals', open: !!openSignals[r.name],
        ontoggle: function () { openSignals[r.name] = this.open; if (this.open) redrawCharts(); } });
      var nKeda = sigs.filter(function (x) { return x.keda !== false; }).length;
      det.appendChild(el('summary', null, 'Raw signals ', el('span', { class: 'sub', text: '(' + nKeda + ' KEDA trigger' + (nKeda === 1 ? '' : 's') + (sigs.length > nKeda ? ', ' + (sigs.length - nKeda) + ' read by the advisor only' : '') + ', each in its own unit)' })));
      det.appendChild(el('p', { class: 'signals-intro', text: 'The values KEDA reads from Prometheus for ' + r.name + ', each in its own unit. The formula turns them into the replicas each signal asks for, in the chart above.' }));
      if (r.scaling) det.appendChild(snippet(id + '-scaling', 'ScaledObject: bounds, fallback and formula', r.scaling));
      var mult = el('div', { class: 'multiples' });
      sigs.forEach(function (s, i) {
        var box = el('div', { class: 'signal' });
        box.dataset.panel = 'sig-' + s.name;
        box.appendChild(chartBlock({
          id: id + '-sig-' + i, title: s.name, sub: s.says + (s.keda === false ? ' · read by the advisor, not by KEDA' : ''), height: 130, small: true,
          queries: s.query ? [{ label: (s.keda === false ? 'Advisor signal ' : 'KEDA trigger ') + s.name, query: s.query }] : null,
          times: d.times, x: X, now: now, fmt: fmtSI, lazy: true,
          series: [{ label: capital(s.says || s.name), color: C_ACTUAL, values: s.values, width: 1.5, area: true }]
        }));
        if (s.explain) box.appendChild(el('p', { class: 'signal-explain', text: s.explain }));
        if (s.usage && s.usage.length) box.appendChild(el('p', { class: 'signal-usage', text: s.usage.join(' ') }));
        if (s.yaml) box.appendChild(snippet(id + '-trigger-' + i, 'KEDA trigger', s.yaml));
        mult.appendChild(box);
      });
      det.appendChild(mult);
      arrange(mult, 'signals-' + r.name);
      card.appendChild(det);
    }
    return card;
  }

  // A foldable YAML snippet with a copy button. Its open state survives refreshes.
  var openSnippets = {};
  function snippet(key, title, text) {
    var det = el('details', { class: 'snippet', 'data-key': key, open: !!openSnippets[key],
      ontoggle: function () { openSnippets[key] = this.open; } });
    var copy = el('button', { type: 'button', class: 'btn btn-ghost btn-small', text: 'Copy', title: 'Copy the YAML',
      onclick: function (e) {
        var b = this;
        e.preventDefault();
        if (!navigator.clipboard) return;
        navigator.clipboard.writeText(text).then(function () {
          b.textContent = 'Copied';
          setTimeout(function () { b.textContent = 'Copy'; }, 1500);
        });
      } });
    det.appendChild(el('summary', null, el('span', { text: title })));
    det.appendChild(el('div', { class: 'snippet-body' }, copy, el('pre', null, el('code', { text: text }))));
    return det;
  }

  function renderNotes(d) {
    var notes = d.notes || [];
    $('notes').hidden = !notes.length;
    patchChildren($('notes'), el('section', null, notes.length ? [el('h2', { text: 'Notes' }), el('ul', null, notes.map(function (n) { return el('li', { text: n }); }))] : null));
  }

  // ---------- charts ----------
  // An info button by the chart title; clicking it opens the info panel, which shows the
  // queries behind the chart and explains each metric they read.
  function queryInfo(spec) {
    var qs = spec.queries;
    if (!qs || !qs.length) return null;
    return el('button', { type: 'button', class: 'query-info btn btn-ghost btn-small btn-icon', 'aria-haspopup': 'dialog', 'aria-controls': 'info-panel',
      'aria-label': 'Explain ' + (spec.what || 'the metrics behind ' + (spec.title || 'this chart')), title: 'Explain the metrics behind this',
      onclick: function () { openInfo(spec, this); } },
      sv('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true' },
        sv('circle', { cx: 8, cy: 8, r: 6.3, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.4 }),
        sv('path', { d: 'M8 7.2v4M8 4.9v.1', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.6, 'stroke-linecap': 'round' })));
  }
  // The icon buttons of a panel's header, in one row at its right end. The panel's move
  // grip joins them (see setupPanel).
  function panelTools() {
    return el('span', { class: 'panel-tools' }, Array.prototype.slice.call(arguments));
  }
  function tableIcon(on) {
    return sv('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true' }, on
      ? sv('path', { d: 'M2 13.5h12M3 11l3.2-4 3 2.5L13 4', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.5, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' })
      : [sv('rect', { x: 2, y: 2.5, width: 12, height: 11, rx: 1.5, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.4 }),
        sv('path', { d: 'M2 6.2h12M2 9.8h12M6.5 6.2v7.3', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.4 })]);
  }
  function tableLabel(on) { return on ? 'Show the chart' : 'Show the values as a table'; }

  // ---------- info panel: the queries behind a chart and the metrics they read ----------
  var infoFrom = null, infoId = null, infoSeq = 0, metricCache = {};
  function openInfo(spec, from) {
    if (!$('info-panel').hidden && infoId === spec.id) { closeInfo(); return; }
    infoFrom = from || null;
    infoId = spec.id;
    var seq = ++infoSeq;
    $('info-title').textContent = spec.title || capital(spec.what || 'How this is calculated');
    var body = $('info-body');
    clear(body);
    var qsec = el('section', { class: 'info-section' }, el('h3', { text: 'How it is calculated' }));
    spec.queries.forEach(function (q) {
      qsec.appendChild(el('div', { class: 'query-label', text: q.label }));
      if (q.query) qsec.appendChild(el('code', { class: 'info-query', text: q.query }));
      if (q.text) qsec.appendChild(el('div', { class: 'query-text', text: q.text }));
    });
    body.appendChild(qsec);
    var msec = el('section', { class: 'info-section', 'aria-live': 'polite' }, el('h3', { text: 'Metrics' }));
    body.appendChild(msec);
    var queries = spec.queries.map(function (q) { return q.query; }).filter(Boolean);
    $('info-panel').hidden = false;
    $('info-close').focus();
    if (!queries.length) { msec.appendChild(el('p', { class: 'hint', text: 'It reads no Prometheus metric directly.' })); return; }
    var key = JSON.stringify(queries);
    var hint = el('p', { class: 'hint', text: 'Reading the metrics…' });
    msec.appendChild(hint);
    (metricCache[key] ? Promise.resolve(metricCache[key]) : api('/api/metrics', { queries: queries })).then(function (r) {
      metricCache[key] = r;
      if (seq !== infoSeq) return;
      msec.removeChild(hint);
      var ms = r.metrics || [];
      if (!ms.length) { msec.appendChild(el('p', { class: 'hint', text: 'The advisor found no metric in these queries.' })); return; }
      ms.forEach(function (m) { msec.appendChild(metricCard(m, queries.length > 1 ? m.queries.map(function (i) { return queryLabel(spec, queries[i]); }) : null)); });
    }).catch(function (e) {
      if (seq !== infoSeq) return;
      hint.textContent = 'The metrics could not be read: ' + e.message;
    });
  }
  function queryLabel(spec, query) {
    var q = spec.queries.filter(function (x) { return x.query === query; })[0];
    return q ? q.label : '';
  }
  function metricCard(m, usedBy) {
    var meta = [m.component || 'Unknown component', m.kind, m.since ? 'since ' + m.since : null].filter(Boolean).join(' · ');
    return el('div', { class: 'info-metric' },
      el('code', { class: 'info-metric-name', text: m.name }),
      el('div', { class: 'info-metric-meta', text: meta }),
      el('p', { text: m.means || 'The advisor does not know this metric.' }),
      m.needs ? el('p', { class: 'info-metric-needs', text: 'Needs ' + m.needs + '.' }) : null,
      usedBy && usedBy.length ? el('div', { class: 'info-metric-used' }, 'Read by ', chips(usedBy)) : null);
  }
  function closeInfo() {
    if ($('info-panel').hidden) return;
    infoSeq++;
    infoId = null;
    $('info-panel').hidden = true;
    clear($('info-body'));
    if (infoFrom && infoFrom.isConnected) infoFrom.focus();
    infoFrom = null;
  }

  // ---------- zoom: one chart, large, in an overlay ----------
  var zoomId = null, zoomFrom = null;
  function openZoom(id, from) {
    zoomId = id; zoomFrom = from || null;
    $('zoom').hidden = false; $('zoom-scrim').hidden = false;
    document.body.classList.add('zoom-open');
    drawZoom();
    $('zoom-close').focus();
  }
  function drawZoom() {
    var src = charts.filter(function (c) { return c.spec.id === zoomId && !c.spec.zoomed; })[0];
    if (!src) { closeZoom(); return; }
    var h = Math.max(320, Math.round(window.innerHeight * 0.62));
    patchChildren($('zoom-body'), el('div', null, chartBlock(Object.assign({}, src.spec, { id: src.spec.id + '-zoom', zoomed: true, small: false, lazy: false, height: h }))));
    collectCharts();
    charts.forEach(function (c) { if (c.spec.zoomed && !c.host.hidden) drawChart(c.host, c.spec); });
  }
  function closeZoom() {
    if (!zoomId) return;
    zoomId = null;
    clear($('zoom-body'));
    collectCharts();
    $('zoom').hidden = true; $('zoom-scrim').hidden = true;
    document.body.classList.remove('zoom-open');
    $('tooltip').hidden = true;
    if (zoomFrom && zoomFrom.isConnected) zoomFrom.focus();
  }

  function chartBlock(spec) {
    var block = el('div', { class: 'chart-block' });
    block.dataset.panel = spec.id;
    var tableOn = !!openTables[spec.id];
    var tableBtn = el('button', { type: 'button', class: 'btn btn-ghost btn-small btn-icon', 'aria-pressed': String(tableOn),
      title: tableLabel(tableOn), 'aria-label': tableLabel(tableOn), onclick: function () { toggleTable(this); } }, tableIcon(tableOn));
    var zoomBtn = spec.zoomed ? null : el('button', { type: 'button', class: 'btn btn-ghost btn-small btn-icon', title: 'Zoom in: show this chart large', 'aria-label': 'Zoom in on ' + spec.title,
      onclick: function () { openZoom(spec.id, this); } },
      sv('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true' }, sv('path', { d: 'M9.5 2.5h4v4M13.5 2.5L9 7M6.5 13.5h-4v-4M2.5 13.5L7 9', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.5, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' })));
    block.appendChild(el('div', { class: 'chart-title' }, el('h3', { text: spec.title }), spec.sub ? el('span', { class: 'sub', text: spec.sub }) : null, panelTools(queryInfo(spec), tableBtn, zoomBtn)));
    var legendItems = spec.series.filter(function (s) { return s.legend !== false; });
    if (legendItems.length > 1 || spec.extraLegend) {
      var lg = el('div', { class: 'legend' });
      legendItems.concat(spec.extraLegend || []).forEach(function (s) {
        lg.appendChild(el('span', { class: 'legend-item' }, lineKey(s, 18), s.label));
      });
      block.appendChild(lg);
    }
    var host = el('div', { class: 'chart-host' });
    host.style.minHeight = spec.height + 'px';   // no collapse before it is drawn
    host._id = spec.id;
    host._spec = spec;
    var tableHost = el('div', { class: 'table-view', hidden: !openTables[spec.id] });
    host.hidden = !!openTables[spec.id];
    block.appendChild(host);
    block.appendChild(tableHost);
    if (openTables[spec.id]) tableHost.appendChild(buildTable(spec));
    return block;
  }
  // The chart block's Table button: the block's spec is its host's, the one the last refresh set.
  function toggleTable(btn) {
    var block = btn.closest('.chart-block');
    var host = block.querySelector(':scope > .chart-host'), tableHost = block.querySelector(':scope > .table-view');
    var spec = host._spec, on = !openTables[spec.id];
    openTables[spec.id] = on;
    clear(btn);
    btn.appendChild(tableIcon(on));
    btn.setAttribute('aria-pressed', String(on));
    btn.setAttribute('aria-label', tableLabel(on));
    btn.setAttribute(btn.hasAttribute('data-tip') ? 'data-tip' : 'title', tableLabel(on));
    host.hidden = on;
    tableHost.hidden = !on;
    clear(tableHost);
    if (on) tableHost.appendChild(buildTable(spec)); else drawChart(host, spec);
  }
  // The charts on the page, from its chart hosts, each watched for a change of size.
  function collectCharts() {
    charts = [].map.call(document.querySelectorAll('#content .chart-host, #capacity .chart-host, #zoom-body .chart-host'), function (h) { return { host: h, spec: h._spec }; });
    if (sizer) { sizer.disconnect(); charts.forEach(function (c) { sizer.observe(c.host); }); }
  }
  function lineKey(s, w) {
    var svg = sv('svg', { viewBox: '0 0 ' + w + ' 10', 'aria-hidden': 'true' });
    var ln = sv('line', { x1: 1, y1: 5, x2: w - 1, y2: 5, 'stroke-linecap': 'round' });
    ln.style.stroke = s.color;
    ln.style.strokeWidth = Math.min(s.width || 2, 4);
    if (s.opacity) ln.style.strokeOpacity = s.opacity;
    if (s.dash) ln.style.strokeDasharray = '4 3';
    if (s.band) { ln.style.strokeWidth = 7; ln.style.strokeLinecap = 'butt'; }
    svg.appendChild(ln);
    return svg;
  }

  function buildTable(spec) {
    if (spec.scatter) return scatterTable(spec);
    var times = {};
    spec.series.forEach(function (s) { (s.times || spec.times).forEach(function (t) { times[t] = 1; }); });
    var ts = Object.keys(times).map(Number).sort(function (a, b) { return a - b; });
    var maps = spec.series.map(function (s) {
      var m = {}; var st = s.times || spec.times;
      st.forEach(function (t, i) { m[t] = s.values ? s.values[i] : null; });
      return m;
    });
    var head = el('tr', null, el('th', { text: 'Time' }), spec.series.map(function (s) { return el('th', { text: s.label }); }));
    var tb = el('tbody');
    ts.forEach(function (t) {
      tb.appendChild(el('tr', null, el('td', { text: fmtDateTime(t) }), maps.map(function (m) { var v = m[t]; return el('td', { text: v === undefined ? '' : spec.fmt(v) }); })));
    });
    return el('table', null, el('caption', { class: 'sr-only', text: spec.title, hidden: true }), el('thead', null, head), tb);
  }

  var hoverAt = null;        // {t, id, x, y}: the crosshair and tooltip to keep across redraws
  function restoreHover() {
    if (!hoverAt) return;
    var rowsHere = null, spec = null;
    charts.forEach(function (c) {
      if (!c.host._chart || c.host.hidden) return;
      var rows = c.host._chart.show(hoverAt.t);
      if (c.host._id === hoverAt.id) { rowsHere = rows; spec = c.spec; }
    });
    if (spec) showTooltip(spec, hoverAt.t, rowsHere || [], hoverAt.x, hoverAt.y);
    else { hoverAt = null; $('tooltip').hidden = true; }
  }

  function redrawCharts() {
    charts.forEach(function (c) { if (!c.host.hidden && c.host.isConnected) drawChart(c.host, c.spec); });
  }

  function niceStep(span, count) {
    var raw = span / Math.max(1, count);
    var mag = Math.pow(10, Math.floor(Math.log10(raw)));
    var f = raw / mag;
    return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * mag;
  }
  function yTicks(lo, hi, count, integer) {
    var step = niceStep(hi - lo, count);
    if (integer) step = Math.max(1, Math.round(step));
    var out = [];
    for (var v = Math.ceil(lo / step - 1e-9) * step; v <= hi + step * 1e-6; v += step) out.push(+v.toPrecision(12));
    return out;
  }
  var X_STEPS = [60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400];
  function xTicks(a, b, width) {
    var maxTicks = Math.max(3, Math.floor(width / 75));
    var iv = X_STEPS.find(function (s) { return (b - a) / s <= maxTicks; }) || 86400;
    var off = -new Date(a * 1000).getTimezoneOffset() * 60;
    var out = [];
    for (var t = Math.ceil((a + off) / iv) * iv - off; t <= b; t += iv) out.push(t);
    return out;
  }
  function isMidnight(t) { var d = new Date(t * 1000); return d.getHours() === 0 && d.getMinutes() === 0; }

  function pathFor(times, vals, x, y, step, stepSec) {
    var d = '', pen = false, lastX = 0;
    for (var i = 0; i < vals.length; i++) {
      var v = vals[i];
      if (!isNum(v)) {
        if (pen && step) d += 'H' + Math.min(x.max, lastX + stepSec * x.k).toFixed(1);
        pen = false; continue;
      }
      var px = x(times[i]), py = y(v);
      if (!pen) { d += 'M' + px.toFixed(1) + ',' + py.toFixed(1); pen = true; }
      else if (step) d += 'H' + px.toFixed(1) + 'V' + py.toFixed(1);
      else d += 'L' + px.toFixed(1) + ',' + py.toFixed(1);
      lastX = px;
    }
    return d;
  }
  // Isolated points (a value between two gaps) get a dot, or they would not show.
  function lonePoints(vals) {
    var out = [];
    for (var i = 0; i < vals.length; i++) if (isNum(vals[i]) && !isNum(vals[i - 1]) && !isNum(vals[i + 1])) out.push(i);
    return out;
  }
  function nearestIndex(times, t) {
    var lo = 0, hi = times.length - 1;
    if (hi < 0) return -1;
    while (hi - lo > 1) { var mid = (lo + hi) >> 1; if (times[mid] <= t) lo = mid; else hi = mid; }
    return Math.abs(times[lo] - t) <= Math.abs(times[hi] - t) ? lo : hi;
  }

  function drawChart(host, spec) {
    if (spec.scatter) { drawScatter(host, spec); return; }
    var W = host.clientWidth;
    if (!W) return;
    host._w = W;
    var H = spec.height;
    // A panel resized to a height: the chart takes what its title and legend leave.
    if (spec.panelH && host._panel && host._panel.isConnected) {
      H = Math.max(spec.small ? 80 : 120, Math.round(spec.panelH - (host._panel.offsetHeight - host.offsetHeight)));
      host.style.minHeight = H + 'px';
    } else if (host._panel && host._panel.parentNode && host._panel.parentNode.classList.contains('arranged')) {
      // A taller panel in the row stretches this one: the chart takes the height it leaves.
      H = Math.max(spec.height, host.clientHeight);
    }
    host._h = host.clientHeight;
    var m = { top: spec.small ? 8 : 12, right: spec.small ? 8 : 56, bottom: 24, left: spec.small ? 44 : 44 };
    var pw = Math.max(40, W - m.left - m.right), ph = H - m.top - m.bottom;
    var x0 = spec.x[0], x1 = spec.x[1];
    var step = data && data.step ? data.step : 15;
    var x = function (t) { return m.left + (t - x0) / (x1 - x0 || 1) * pw; };
    x.k = pw / (x1 - x0 || 1); x.max = m.left + pw;

    var lo = Infinity, hi = -Infinity;
    spec.series.forEach(function (s) { (s.values || []).forEach(function (v) { if (isNum(v)) { lo = Math.min(lo, v); hi = Math.max(hi, v); } }); });
    (spec.refs || []).forEach(function (r) { if (isNum(r.y)) { lo = Math.min(lo, r.y); hi = Math.max(hi, r.y); } });
    var hasData = isFinite(lo);
    if (!hasData) { lo = 0; hi = 1; }
    if (spec.yMin != null) lo = Math.min(spec.yMin, lo);
    else if (lo > 0 && lo < hi * 0.5) lo = 0;
    if (spec.yMax != null) hi = spec.yMax;
    if (hi === lo) hi = lo + (spec.integer ? 1 : Math.abs(lo) || 1);
    var ticks = yTicks(lo, hi, spec.small ? 3 : 5, spec.integer);
    if (spec.yMax == null) {
      var stp = ticks.length > 1 ? ticks[1] - ticks[0] : 1;
      while (ticks[ticks.length - 1] < hi - 1e-9) ticks.push(+(ticks[ticks.length - 1] + stp).toPrecision(12));
      if (spec.integer && hi === ticks[ticks.length - 1]) ticks.push(hi + stp);
      hi = ticks[ticks.length - 1];
    }
    if (spec.yMin != null || lo >= 0) lo = Math.min(lo, ticks[0]);
    var y = function (v) { return m.top + ph - (v - lo) / (hi - lo || 1) * ph; };

    var svg = sv('svg', { width: W, height: H, viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': spec.title + (spec.sub ? ', ' + spec.sub : '') });
    var clipId = 'clip-' + spec.id;
    svg.appendChild(sv('defs', null, sv('clipPath', { id: clipId }, sv('rect', { x: m.left, y: m.top - 4, width: pw, height: ph + 8 }))));

    // Forecast region and the area below the target.
    if (spec.now != null && x1 > spec.now) {
      svg.appendChild(sv('rect', { class: 'forecast-wash', x: x(spec.now), y: m.top, width: x.max - x(spec.now), height: ph }));
      if (!spec.small && x.max - x(spec.now) > 64) svg.appendChild(sv('text', { class: 'forecast-label', x: x(spec.now) + 8, y: m.top + 12, text: 'forecast' }));
    }
    if (spec.below != null) {
      var right = spec.now != null ? x(spec.now) : x.max;
      svg.appendChild(sv('rect', { class: 'miss-wash', x: m.left, y: y(spec.below), width: right - m.left, height: m.top + ph - y(spec.below) }));
    }
    // Grid and y axis.
    var gAxis = sv('g', { class: 'axis' });
    ticks.forEach(function (v) {
      var py = Math.round(y(v)) + 0.5;
      gAxis.appendChild(sv('line', { class: v === lo ? 'baseline' : 'gridline', x1: m.left, x2: x.max, y1: py, y2: py }));
      gAxis.appendChild(sv('text', { x: m.left - 8, y: py + 3.5, 'text-anchor': 'end', text: spec.tick ? spec.tick(v) : spec.integer ? String(v) : fmtSI(v) }));
    });
    var xt = xTicks(x0, x1, pw);
    var prevDay = null;
    xt.forEach(function (t, i) {
      var px = Math.round(x(t)) + 0.5;
      gAxis.appendChild(sv('line', { class: 'baseline', x1: px, x2: px, y1: m.top + ph, y2: m.top + ph + 4 }));
      var day = fmtDay(t);
      var label = isMidnight(t) || (i === 0 && x1 - x0 > 43200 && prevDay == null) ? day + (isMidnight(t) ? '' : ' ' + fmtClock(t)) : fmtClock(t);
      prevDay = day;
      gAxis.appendChild(sv('text', { x: px, y: m.top + ph + 16, 'text-anchor': 'middle', text: label }));
    });
    svg.appendChild(gAxis);
    // Reference lines with labels at the right.
    var usedLabelY = [];
    (spec.refs || []).forEach(function (r) {
      if (!isNum(r.y) || r.y < lo || r.y > hi) return;
      var py = Math.round(y(r.y)) + 0.5;
      svg.appendChild(sv('line', { class: 'refline' + (r.solid ? ' solid' : ''), x1: m.left, x2: x.max, y1: py, y2: py }));
      if (!spec.small) {
        var ly = py + 3.5;
        if (usedLabelY.some(function (u) { return Math.abs(u - ly) < 11; })) ly += 11;
        usedLabelY.push(ly);
        svg.appendChild(sv('text', { class: 'ref-label', x: x.max + 6, y: ly, text: r.label }));
      }
    });
    if (spec.now != null && spec.now < x1) {
      svg.appendChild(sv('line', { class: 'now-line', x1: x(spec.now), x2: x(spec.now), y1: m.top, y2: m.top + ph }));
      if (!spec.small) svg.appendChild(sv('text', { class: 'ref-label', x: x(spec.now), y: m.top - 2, 'text-anchor': 'middle', text: 'now' }));
    }
    // Series.
    var gS = sv('g', { 'clip-path': 'url(#' + clipId + ')' });
    spec.series.forEach(function (s) {
      var ts = s.times || spec.times;
      var vals = s.values || [];
      if (s.area) {
        var dA = '', pen = false, startX = 0, lastX = 0;
        for (var i = 0; i < vals.length; i++) {
          if (!isNum(vals[i])) { if (pen) dA += 'L' + lastX + ',' + y(Math.max(lo, 0)) + 'L' + startX + ',' + y(Math.max(lo, 0)) + 'Z'; pen = false; continue; }
          var px = x(ts[i]).toFixed(1), py = y(vals[i]).toFixed(1);
          if (!pen) { dA += 'M' + px + ',' + py; startX = px; pen = true; } else dA += 'L' + px + ',' + py;
          lastX = px;
        }
        if (pen) dA += 'L' + lastX + ',' + y(Math.max(lo, 0)) + 'L' + startX + ',' + y(Math.max(lo, 0)) + 'Z';
        var area = sv('path', { class: 'area', d: dA });
        area.style.fill = s.color;
        gS.appendChild(area);
      }
      var p = sv('path', { class: 'series', d: pathFor(ts, vals, x, y, s.step, step) });
      p.style.stroke = s.color;
      p.style.strokeWidth = s.width || 2;
      if (s.opacity) p.style.strokeOpacity = s.opacity;
      if (s.dash) p.style.strokeDasharray = s.dash;
      if (s.step) p.style.strokeLinejoin = 'miter';
      gS.appendChild(p);
      lonePoints(vals).forEach(function (i) {
        var c = sv('circle', { cx: x(ts[i]), cy: y(vals[i]), r: 2.5 });
        c.style.fill = s.color;
        gS.appendChild(c);
      });
    });
    svg.appendChild(gS);
    if (!hasData) svg.appendChild(sv('text', { class: 'no-data', x: m.left + pw / 2, y: m.top + ph / 2, 'text-anchor': 'middle', text: 'No data in this range' }));

    // Hover layer: crosshair, dots, shared across charts.
    var cross = sv('line', { class: 'crosshair', y1: m.top, y2: m.top + ph, visibility: 'hidden' });
    var dots = sv('g');
    svg.appendChild(cross);
    svg.appendChild(dots);
    var hit = sv('rect', { class: 'hit', x: m.left, y: 0, width: pw, height: H, tabindex: '0', 'aria-label': 'Hover or use the arrow keys to read values' });
    svg.appendChild(hit);
    clear(host);
    host.appendChild(svg);

    var chart = {
      show: function (t) {
        clear(dots);
        if (t == null || t < x0 || t > x1) { cross.setAttribute('visibility', 'hidden'); return []; }
        var px = x(t);
        cross.setAttribute('x1', px); cross.setAttribute('x2', px); cross.setAttribute('visibility', 'visible');
        var rows = [];
        spec.series.forEach(function (s) {
          var ts = s.times || spec.times;
          var i = nearestIndex(ts, t);
          if (i < 0 || Math.abs(ts[i] - t) > Math.max(step, ts.length > 1 ? ts[1] - ts[0] : step)) return;
          var v = s.values ? s.values[i] : null;
          if (!isNum(v)) return;
          if (!s.band && (!s.opacity || s.opacity > 0.5)) {
            var c = sv('circle', { class: 'hover-dot', cx: x(ts[i]), cy: y(v), r: 4 });
            c.style.fill = s.color;
            dots.appendChild(c);
          }
          rows.push({ s: s, v: v });
        });
        return rows;
      }
    };
    host._chart = chart;
    var times = spec.times;
    function snap(t) {
      var cands = [];
      var i = nearestIndex(times, t);
      if (i >= 0) cands.push(times[i]);
      spec.series.forEach(function (s) { if (s.times) { var j = nearestIndex(s.times, t); if (j >= 0) cands.push(s.times[j]); } });
      var best = null;
      cands.forEach(function (c) { if (best == null || Math.abs(c - t) < Math.abs(best - t)) best = c; });
      return best;
    }
    var current = null;
    function hover(t, clientX, clientY) {
      current = t;
      hoverAt = { t: t, id: spec.id, x: clientX, y: clientY };
      var rowsHere = null;
      charts.forEach(function (c) {
        if (!c.host._chart || c.host.hidden) return;
        var rows = c.host._chart.show(t);
        if (c.host === host) rowsHere = rows;
      });
      showTooltip(spec, t, rowsHere || [], clientX, clientY);
    }
    function leave() {
      current = null;
      hoverAt = null;
      charts.forEach(function (c) { if (c.host._chart) c.host._chart.show(null); });
      $('tooltip').hidden = true;
    }
    hit.addEventListener('pointermove', function (e) {
      var r = svg.getBoundingClientRect();
      var t = x0 + (e.clientX - r.left - m.left) / pw * (x1 - x0);
      hover(snap(t), e.clientX, e.clientY);
    });
    hit.addEventListener('pointerleave', leave);
    hit.addEventListener('blur', leave);
    hit.addEventListener('keydown', function (e) {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      e.preventDefault();
      var all = times.slice();
      spec.series.forEach(function (s) { if (s.times) all = all.concat(s.times.filter(function (t) { return t > times[times.length - 1]; })); });
      var i = current == null ? all.length - 1 : nearestIndex(all, current) + (e.key === 'ArrowRight' ? 1 : -1);
      i = clamp(i, 0, all.length - 1);
      var r = svg.getBoundingClientRect();
      hover(all[i], r.left + x(all[i]), r.top + m.top + 20);
    });
  }

  function showTooltip(spec, t, rows, cx, cy) {
    var tt = $('tooltip');
    clear(tt);
    var future = data && data.live && t > data.now;
    tt.appendChild(el('div', { class: 'tt-time' }, fmtDateTime(t), future ? el('span', { class: 'tag', text: 'forecast' }) : null));
    if (!rows.length) tt.appendChild(el('div', { class: 'tt-lab', text: 'No data at this time' }));
    rows.forEach(function (r) {
      var lab = r.s.forecast ? r.s.label.replace(/, forecast$/, '') : r.s.label;
      tt.appendChild(el('div', { class: 'tt-row' }, lineKey(r.s, 14), el('span', { class: 'tt-val', text: spec.fmt(r.v) }), el('span', { class: 'tt-lab', text: lab })));
    });
    tt.hidden = false;
    var w = tt.offsetWidth, h = tt.offsetHeight;
    var left = cx + 14, top = cy + 14;
    if (left + w > window.innerWidth - 8) left = cx - w - 14;
    if (top + h > window.innerHeight - 8) top = cy - h - 14;
    tt.style.left = Math.max(8, left) + 'px';
    tt.style.top = Math.max(8, top) + 'px';
  }

  // ---------- tooltips ----------
  // Every title on the page shows in one styled box instead of the browser's own: on hover,
  // the element's title moves to data-tip (so the browser draws nothing), and the box
  // describes it while shown. Keyboard focus shows it too. Options keep the browser's.
  var tipFor = null, tipTimer = null;
  function tipTarget(n) {
    for (; n && n.nodeType === 1; n = n.parentNode) {
      if (n.tagName === 'OPTION') return null;
      var t = n.getAttribute('title');
      if (t) { n.setAttribute('data-tip', t); n.removeAttribute('title'); }
      if (n.getAttribute('data-tip')) return n;
    }
    return null;
  }
  // Plain text, or a table when lines hold a TAB (label TAB value): the first other line
  // is its heading, the rest notes under it.
  function fillTip(tip, text) {
    clear(tip);
    var lines = text.split('\n');
    var table = lines.some(function (l) { return l.indexOf('\t') > 0; });
    tip.classList.toggle('tip-table', table);
    if (!table) { tip.textContent = text; return; }
    var head = null, rows = el('div', { class: 'tip-rows' }), notes = [];
    lines.forEach(function (l, i) {
      var k = l.indexOf('\t');
      if (k > 0) append(rows, [el('span', { class: 'tip-k', text: l.slice(0, k) }), el('span', { class: 'tip-v', text: l.slice(k + 1) })]);
      else if (i === 0) head = el('div', { class: 'tip-head', text: l });
      else if (l) notes.push(el('div', { class: 'tip-note', text: l }));
    });
    append(tip, [head, rows, notes]);
  }
  function placeTip(n) {
    var tip = $('tip'), r = n.getBoundingClientRect();
    var w = tip.offsetWidth, h = tip.offsetHeight;
    var left = Math.min(Math.max(8, r.left + r.width / 2 - w / 2), window.innerWidth - w - 8);
    var top = r.bottom + 8;
    if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 8);
    tip.style.left = left + 'px';
    tip.style.top = top + 'px';
  }
  function showTip(n) {
    var tip = $('tip');
    // A modal dialog sits in the top layer: the box goes in it to stay in front.
    var host = n.closest('dialog[open]') || document.body;
    if (tip.parentNode !== host) host.appendChild(tip);
    fillTip(tip, n.getAttribute('data-tip'));
    tip.hidden = false;
    placeTip(n);
    n.setAttribute('aria-describedby', 'tip');
  }
  function hideTip() {
    clearTimeout(tipTimer);
    if (tipFor) tipFor.removeAttribute('aria-describedby');
    tipFor = null;
    $('tip').hidden = true;
  }
  function bindTips() {
    document.addEventListener('mouseover', function (e) {
      var n = tipTarget(e.target);
      if (n === tipFor) return;
      hideTip();
      if (!n) return;
      tipFor = n;
      tipTimer = setTimeout(function () { if (tipFor === n && n.isConnected) showTip(n); }, 350);
    });
    document.addEventListener('mouseout', function (e) {
      if (tipFor && !(e.relatedTarget && tipFor.contains(e.relatedTarget))) hideTip();
    });
    document.addEventListener('focusin', function (e) {
      var n = tipTarget(e.target);
      hideTip();
      if (n && e.target.matches(':focus-visible')) { tipFor = n; showTip(n); }
    });
    document.addEventListener('focusout', hideTip);
    document.addEventListener('mousedown', hideTip, true);
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') hideTip(); });
    window.addEventListener('scroll', hideTip, true);
  }

  document.addEventListener('DOMContentLoaded', bindTips);
  document.addEventListener('DOMContentLoaded', boot);
})();
