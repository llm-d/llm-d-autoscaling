/* A fake scaling advisor API for demos and front-end work. Loaded only with ?mock in the URL.
   It intercepts fetch('/api/...') and answers with synthetic data in the API's shape. */
(function () {
  'use strict';

  function mockSignal(name, says, explain, term, query, values) {
    return { name: name, says: says, explain: explain, query: query,
      usage: ['KEDA reads it every 15 seconds and the formula uses it for ' + term + '.', 'When Prometheus returns no value, KEDA reads zero.'],
      yaml: '- type: prometheus\n  name: ' + name + '\n  metadata:\n    query: |\n      ' + query + '\n    threshold: "1"\n    activationThreshold: "0"\n    ignoreNullValues: "true"',
      values: values };
  }

  var realFetch = window.fetch.bind(window);

  var TEMPLATES = [
    { name: 'uncached-concurrency', source: 'built-in', model: 'DeepSeek-V2-Lite', calibrate: true,
      description: 'Prefill scales on the uncached prompt work the router sends it, decode on the requests in progress and its KV cache.',
      parameters: { 'prefill.minReplicas': '1', 'prefill.maxReplicas': '4', 'decode.minReplicas': '2', 'decode.maxReplicas': '6',
        'decode.concurrency': '510', 'prefill.tokensPerSecond': '3000', 'slo.queue': '0.5', 'slo.itl': '0.05', 'slo.attainment': '0.95' } },
    { name: 'kv-cache', source: 'built-in', model: 'Qwen3-32B', calibrate: false,
      description: 'Both roles scale on KV cache use.',
      parameters: { 'prefill.minReplicas': '1', 'prefill.maxReplicas': '4', 'decode.minReplicas': '2', 'decode.maxReplicas': '6',
        'decode.kvTarget': '0.7', 'slo.queue': '0.5', 'slo.itl': '0.05', 'slo.attainment': '0.95' } }
  ];
  // Models by cluster, as /api/models lists them; `base` prefixes their workloads' names.
  function mockModel(ns, name, base, pd, pools, coordinators) {
    return { namespace: ns, name: name, base: base, label: true, workloads: pd ? 'DisaggregatedSet ' + base : 'Deployments',
      roles: pd ? { decode: [base + '-decode'], prefill: [base + '-prefill'] } : { decode: [base + '-decode'] },
      pools: pools, coordinators: coordinators || [], notes: [] };
  }
  var MODELS = {
    'kind-llmd': [mockModel('llm-d', 'DeepSeek-V2-Lite', 'ds-lite', true, [{ name: 'ds-lite', epp: 'ds-lite-router-epp', epp_deployment: '', role: '' }]),
                  mockModel('llm-d-pd', 'Qwen3-32B', 'qwen-pd', true, [
                    { name: 'qwen-pd-prefill', epp: 'qwen-pd-prefill-epp', epp_deployment: '', role: 'prefill' },
                    { name: 'qwen-pd-decode', epp: 'qwen-pd-decode-epp', epp_deployment: '', role: 'decode' }], ['qwen-pd-coordinator'])],
    'prod-us-east': [mockModel('inference', 'Llama-3.3-70B', 'llama-70b', false, [{ name: 'llama-70b', epp: 'llama-70b-epp', epp_deployment: '', role: '' }])]
  };
  // The prefix of a request's model's workload names.
  function base(b) {
    var m = (MODELS[b.cluster] || []).find(function (x) { return x.namespace === b.namespace && x.name === b.model; });
    return m ? m.base : String(b.model || '');
  }
  var PROM = {
    'kind-llmd': { describe: 'service monitoring/prometheus-k8s:9090', source: 'Prometheus CR' },
    'prod-us-east': null
  };
  var CONTEXTS = [
    { name: 'ds-lite dev', cluster: 'kind-llmd', namespace: 'llm-d', model: 'DeepSeek-V2-Lite',
      prometheus: null, template: 'uncached-concurrency' },
    { name: 'qwen P/D', cluster: 'kind-llmd', namespace: 'llm-d-pd', model: 'Qwen3-32B',
      prometheus: 'service monitoring/prometheus-operated:9090', template: 'kv-cache' }
  ];
  var CANDIDATES = [
    { index: 1, describe: 'service openshift-monitoring/thanos-querier:9091', source: 'Thanos Service' },
    { index: 2, describe: 'service monitoring/prometheus-operated:9090', source: 'Prometheus CR' },
    { index: 3, describe: 'svc/mimir/mimir-query-frontend:http-metrics/prometheus', source: 'Mimir Service', mimir: true }
  ];

  var METRICS = {
    'vllm:num_requests_running': ['vLLM', 'gauge', 'v0.2.3', 'The requests the engine runs now, in its current batch.', ''],
    'vllm:inter_token_latency_seconds': ['vLLM', 'histogram', 'v0.10.2', 'The time between two output tokens of a request.', ''],
    'vllm:request_queue_time_seconds': ['vLLM', 'histogram', 'v0.6.4', 'The time a request waits in the engine\'s queue before it first runs.', ''],
    'vllm:kv_cache_usage_perc': ['vLLM', 'gauge', 'v0.9.2', 'The share of the engine\'s KV cache blocks in use, from 0 to 1.', ''],
    'llm_d_epp_prefix_prompt_tokens': ['llm-d-router EPP', 'histogram', 'v1.0.0', 'The prompt tokens of each request the EPP\'s prefix cache producer scored.',
      'an approx- or precise-prefix-cache-producer']
  };
  function metric(name, used) {
    var m = METRICS[name];
    return { name: name, component: m[0], kind: m[1], since: m[2], means: m[3], needs: m[4], used: used };
  }
  // A template's page, built from the list's entry: one scaler per role in its bounds.
  function templatePage(t) {
    var p = t.parameters, kv = t.name === 'kv-cache';
    var sig = kv ? { name: 'kv', kind: 'trigger', says: 'the mean KV cache use', explain: 'The mean share of KV cache in use.', threshold: '${decode.kvTarget}',
      query: 'avg(vllm:kv_cache_usage_perc{${decode.selector}})', metrics: ['vllm:kv_cache_usage_perc'] }
      : { name: 'conc', kind: 'trigger', says: 'the requests running on decode', explain: 'The requests on the decode pods.', threshold: '${decode.concurrency}',
        query: 'sum(vllm:num_requests_running{${decode.selector}})', metrics: ['vllm:num_requests_running'] };
    return {
      name: t.name, description: t.description, source: t.source, model: t.model, builtin: true,
      calibration: { required: t.calibrate, parameters: t.calibrate ? [{ parameter: 'decode.concurrency', default: p['decode.concurrency'],
        how: 'The requests one decode pod holds while inter-token latency meets its SLO, from a knee staircase run.' }] : [] },
      roles: ['prefill', 'decode'], discovered: ['decode.selector', 'prefill.selector'],
      parameters: Object.keys(p).map(function (k) { return { name: k, default: p[k], doc: '', calibrate: t.calibrate && k === 'decode.concurrency' }; }),
      scalers: ['prefill', 'decode'].map(function (r) {
        return { name: r, role: r, min: '${' + r + '.minReplicas}', max: '${' + r + '.maxReplicas}', formula: '', terms: [], signals: [Object.assign({}, sig)] };
      }),
      slos: [{ name: 'itl', says: 'inter-token latency', kind: 'attainment', role: 'decode', histogram: 'vllm:inter_token_latency_seconds', threshold: '${slo.itl}', optional: false }],
      metrics: [metric(sig.metrics[0], ['prefill ' + sig.name, 'decode ' + sig.name])]
    };
  }
  // The template filled in for a model: DeepSeek-V2-Lite runs it in sync, other models run
  // a decode ScaledObject with another maximum and nothing for prefill.
  function filledPage(t, body) {
    var page = templatePage(t), set = body.set || {}, synced = body.model === 'DeepSeek-V2-Lite';
    var dep = synced ? { 'decode.maxReplicas': t.parameters['decode.maxReplicas'] } : { 'decode.maxReplicas': '8' };
    page.filled = true;
    page.selection = { cluster: body.cluster, namespace: body.namespace, name: body.model, label: body.model,
      pools: [base(body)], epps: [], coordinators: [], coordinator: '' };
    page.modelMismatch = !!t.model && t.model !== body.model;
    page.calibration.parameters.forEach(function (c) {
      c.value = set[c.parameter] || c.default; c.source = set[c.parameter] ? 'set' : 'default';
    });
    page.parameters = page.parameters.map(function (p) {
      var value = set[p.name] || dep[p.name] || p.default, d = dep[p.name];
      return { name: p.name, value: value, source: set[p.name] ? 'set' : d ? 'deployed' : 'default', default: p.default,
        doc: p.doc, calibrate: p.calibrate, deployed: d || null, sync: d == null ? 'not-deployed' : d === value ? 'in-sync' : 'differs' };
    });
    var drift = !synced || Object.keys(set).some(function (k) { return k.indexOf('slo.') !== 0; });
    page.scalers.forEach(function (sc) {
      sc.workload = 'Deployment ' + base(body) + '-' + sc.role; sc.replicas = 2; sc.ready = 2;
      sc.min = 2; sc.max = sc.role === 'decode' ? 6 : 4; sc.polling = 15;
      sc.scaleUp = 'window 0 s, Max of Pods 4 per 15 s'; sc.scaleDown = 'window 300 s, Max of Pods 1 per 120 s';
      var k = 'keda.' + sc.name + '.';
      var field = function (group, f, label, value, param, kind, src) {
        var key = k + f, mine = set[param || key];
        return { group: group, key: key, label: label, value: mine || value, parameter: param || null, kind: kind,
          source: mine ? 'set' : src };
      };
      sc.settings = [
        field('KEDA', 'minReplicaCount', 'Minimum replicas', '2', sc.role + '.minReplicas', 'int', 'default'),
        field('KEDA', 'maxReplicaCount', 'Maximum replicas', String(sc.max), sc.role + '.maxReplicas', 'int', 'default'),
        field('KEDA', 'pollingInterval', 'Polling interval, s', '15', 'pollingInterval', 'int', 'default'),
        field('KEDA', 'cooldownPeriod', 'Cooldown before zero, s', '300', null, 'int', 'KEDA default'),
        field('KEDA', 'fallback.behavior', 'Fallback behavior', 'currentReplicasIfHigher', null,
          'enum:static,currentReplicas,currentReplicasIfHigher,currentReplicasIfLower', 'template'),
        field('HPA scaling up', 'scaleUp.stabilizationWindowSeconds', 'Stabilization window, s', '0', null, 'int', 'template'),
        field('HPA scaling up', 'scaleUp.tolerance', 'Tolerance', '0.1', null, 'number', 'HPA default'),
        field('HPA scaling up', 'scaleUp.Pods.value', 'Pods policy: at most, pods', '4', null, 'int', 'template')
      ];
      sc.signals.forEach(function (g) {
        var th = g.threshold.replace(/\$\{([\w.]+)\}/, function (m, x) { return set[x] || t.parameters[x] || m; });
        var tf = function (f, label, value, kind) {
          var key = k + 'trigger.' + g.name + '.' + f;
          return { group: 'Trigger ' + g.name, key: key, label: label, value: set[key] || value, parameter: null, kind: kind,
            source: set[key] ? 'set' : 'template', trigger: g.name };
        };
        g.settings = [tf('threshold', 'Threshold', th, 'number'), tf('activationThreshold', 'Activation threshold', '0', 'number'),
          tf('ignoreNullValues', 'No value reads zero', 'false', 'enum:true,false')];
      });
      sc.signals.forEach(function (g) { g.threshold = g.threshold.replace(/\$\{([\w.]+)\}/, function (m, k) { return set[k] || t.parameters[k] || m; }); g.query = g.query.replace(/\$\{[\w.]+\.selector\}/, 'namespace="' + body.namespace + '",pod=~"' + body.pool + '-' + sc.role + '-.*"'); });
    });
    page.keda = { listed: true, deployed: true, inSync: !drift, instanceOf: null, roles: ['prefill', 'decode'].map(function (r) {
      var none = !synced && r === 'prefill';
      return { scaler: r, role: r, workload: 'Deployment ' + base(body) + '-' + r, scaledobject: none ? null : base(body) + '-' + r,
        inSync: none ? null : !drift, diffs: none || !drift ? [] : ['maxReplicaCount ' + (synced ? 6 : 8) + ' (the template says ' + (set['decode.maxReplicas'] || 6) + ')'] };
    }) };
    page.slos.forEach(function (m) { m.threshold = set['slo.itl'] || t.parameters['slo.itl']; m.unit = 's'; });
    page.notes = [];
    return page;
  }

  function reply(status, body, delay) {
    return new Promise(function (resolve) {
      setTimeout(function () {
        resolve(new Response(JSON.stringify(body), { status: status, headers: { 'Content-Type': 'application/json' } }));
      }, delay == null ? 250 : delay);
    });
  }
  function header(init, name) {
    var h = init && init.headers;
    if (!h) return null;
    if (typeof h.get === 'function') return h.get(name);
    var k = Object.keys(h).find(function (x) { return x.toLowerCase() === name.toLowerCase(); });
    return k ? h[k] : null;
  }

  window.fetch = function (input, init) {
    var url = typeof input === 'string' ? input : input.url;
    var u = new URL(url, location.href);
    if (u.pathname.indexOf('/api/') !== 0) return realFetch(input, init);
    if (header(init, 'X-Scaling-Advisor') !== '1') return reply(403, { error: 'Missing the X-Scaling-Advisor header.' }, 0);
    var method = (init && init.method) || 'GET';
    var body = null;
    if (method === 'POST') {
      if (!/application\/json/.test(header(init, 'Content-Type') || '')) return reply(400, { error: 'POST bodies must be JSON.' }, 0);
      try { body = JSON.parse(init.body); } catch (e) { return reply(400, { error: 'The body is not valid JSON.' }, 0); }
    }
    var ctx = u.searchParams.get('cluster') || (body && body.cluster);
    switch (method + ' ' + u.pathname) {
      case 'GET /api/clusters': return reply(200, { clusters: Object.keys(MODELS), current: 'kind-llmd' });
      case 'GET /api/templates': return reply(200, { templates: TEMPLATES });
      case 'GET /api/template':
        var tp = TEMPLATES.find(function (x) { return x.name === u.searchParams.get('name'); });
        return tp ? reply(200, templatePage(tp)) : reply(404, { error: 'No built-in template ' + u.searchParams.get('name') + '.' });
      case 'POST /api/template':
        var tf = TEMPLATES.find(function (x) { return x.name === body.template; });
        return tf ? reply(200, filledPage(tf, body), 600) : reply(400, { error: 'No template ' + body.template + '.' });
      case 'GET /api/models':
        if (!MODELS[ctx]) return reply(400, { error: 'There is no cluster named ' + ctx + '.' });
        var ns = u.searchParams.get('namespace') || '';
        return reply(200, { models: MODELS[ctx].filter(function (m) { return !ns || m.namespace === ns; }), namespace: ns, migrated: [] });
      case 'GET /api/topology':
        var tpd = u.searchParams.get('model') !== 'Llama-3.3-70B';
        return reply(200, { disaggregated: tpd, workloads: tpd ? 'DisaggregatedSet ' + u.searchParams.get('model') : 'Deployments',
          roles: tpd ? { prefill: [], decode: [] } : { decode: [] },
          flowControl: tpd, flowControlNote: (tpd ? 'on' : 'off') + ' in EPP ' + u.searchParams.get('model') + '-epp',
          routing: tpd ? 'proxy' : 'direct', coordinator: '',
          routingNote: tpd ? 'the decode pods run the routing sidecar (routing-proxy), which sends each prefill to the pod the EPP picked' : 'the EPP sends each request to one model server',
          recommended: tpd ? 'uncached-concurrency' : 'kv-cache', why: 'Flow Control is ' + (tpd ? 'on' : 'off') + '.', caveat: '' }, 400);
      case 'GET /api/auth':
        if (!MODELS[ctx]) return reply(400, { error: 'There is no cluster named ' + ctx + '.' });
        return reply(200, { ok: true, expired: false, expires: null, message: '' });
      case 'GET /api/namespaces':
        if (!MODELS[ctx]) return reply(400, { error: 'There is no cluster named ' + ctx + '.' });
        return reply(200, { namespaces: MODELS[ctx].map(function (m) { return m.namespace; }).concat(['default']).sort(), current: 'default' });
      case 'GET /api/prom':
        var shape = promShape(ctx, u.searchParams.get('use'));
        if (u.searchParams.get('find') === '1') shape.candidates = CANDIDATES;
        return reply(200, shape, PROM[ctx] && u.searchParams.get('find') !== '1' ? 150 : 900);
      case 'POST /api/prom':
        var chosen;
        if (body.url) {
          if (!/^https?:\/\//.test(body.url)) return reply(400, { error: 'The URL must start with http:// or https://.' });
          chosen = { describe: body.url, source: 'URL' + (body.token ? ', with the kube token' : '') + (body.insecure ? ', TLS not verified' : '') };
        } else {
          var c = CANDIDATES.find(function (x) { return x.index === body.index; });
          if (!c) return reply(400, { error: 'There is no candidate ' + body.index + '.' });
          chosen = { describe: c.describe, source: c.source };
        }
        if (body.tenant) chosen.describe += ' (tenant ' + body.tenant + ')';
        var own = body.use && findContext(body.use);
        if (own) own.prometheus = chosen.describe; else PROM[ctx] = chosen;
        return reply(200, promShape(ctx, body.use));
      case 'GET /api/contexts': return reply(200, { contexts: CONTEXTS });
      case 'POST /api/contexts':
        var name = (body.name || '').trim();
        if (!name) return reply(400, { error: 'A context needs a name.' });
        var old = body.previous ? findContext(body.previous) : null;
        if (body.previous && !old) return reply(404, { error: 'There is no saved context named ' + body.previous + '.' });
        if (name !== body.previous && findContext(name)) return reply(409, { error: 'A context named ' + name + ' already exists.' });
        var pc = body.prometheus || 'default', promDesc = null, mimir = null;
        if (pc === 'keep' || pc.keep) {
          promDesc = old && old.cluster === body.cluster ? old.prometheus : null;
          mimir = promDesc ? !!old.mimir : null;
          if (promDesc) promDesc = promDesc.replace(/ \(tenant [^)]*\)$/, '');
        } else if (pc.url) {
          if (!/^https?:\/\//.test(pc.url)) return reply(400, { error: 'The URL must start with http:// or https://.' });
          mimir = pc.backend === 'mimir';
          promDesc = mimir ? pc.url.replace(/\/+$/, '').replace(/\/prometheus$/, '') + '/prometheus' : pc.url;
        } else if (pc.index) {
          var cand = CANDIDATES.find(function (x) { return x.index === pc.index; });
          if (!cand) return reply(400, { error: 'There is no candidate ' + pc.index + '.' });
          promDesc = cand.describe;
          mimir = !!cand.mimir;
        }
        var tenant = mimir && pc.tenant ? pc.tenant : null;
        if (tenant) promDesc += ' (tenant ' + tenant + ')';
        var rec = { name: name, cluster: body.cluster, namespace: body.namespace, model: body.model,
          prometheus: promDesc, mimir: mimir, tenant: tenant, template: body.template || null, parameters: old ? old.parameters : body.parameters || null };
        CONTEXTS = CONTEXTS.filter(function (x) { return x.name !== name && x.name !== body.previous; }).concat([rec])
          .sort(function (a, b) { return a.name < b.name ? -1 : 1; });
        return reply(200, { contexts: CONTEXTS, saved: name }, 400);
      case 'POST /api/contexts/parameters':
        var cp = findContext(body.name);
        if (!cp) return reply(404, { error: 'There is no saved context named ' + body.name + '.' });
        cp.parameters = Object.assign({}, cp.parameters || {});
        if (Object.keys(body.parameters || {}).length) cp.parameters[body.template] = body.parameters; else delete cp.parameters[body.template];
        return reply(200, { contexts: CONTEXTS });
      case 'POST /api/contexts/reset':
        var n = CONTEXTS.length;
        CONTEXTS = [];
        Object.keys(PROM).forEach(function (k) { PROM[k] = null; });
        return reply(200, { contexts: [], removed: { contexts: n, prometheus: 1 } }, 500);
      case 'POST /api/contexts/remove':
        if (!findContext(body.name)) return reply(404, { error: 'There is no saved context named ' + body.name + '.' });
        CONTEXTS = CONTEXTS.filter(function (x) { return x.name !== body.name; });
        return reply(200, { contexts: CONTEXTS });
      case 'POST /api/check':
        return reply(200, { template: body.template, failed: false, broken: false, warned: true, verdict: 'compatible, with warnings',
          results: [
            { area: 'model', status: 'ok', text: 'Model ' + body.namespace + '/' + body.model + ': Deployments, behind InferencePools ' + base(body) + ' (EPP ' + base(body) + '-epp).', fix: '' },
            { area: 'prometheus', status: 'ok', text: 'svc/monitoring/prometheus-k8s:9090: reachable.', fix: '' },
            { area: 'signals: decode', status: 'ok', text: 'conc: the requests running and waiting on decode reads 612.', fix: '' },
            { area: 'signals: decode', status: 'warn', text: 'gen: the query returns no series, so KEDA reads zero. That is expected only while there is no load.', fix: '' },
            { area: 'keda', status: 'warn', text: 'decode: ScaledObject ' + base(body) + '-decode differs from the template: maxReplicaCount 8 (the template says 6).', fix: 'The advisor replays the template, not the ScaledObject: its recommendations differ from what KEDA does.' }
          ] }, 1200);
      case 'POST /api/metrics':
        var used = {};
        (body.queries || []).forEach(function (q, i) {
          (q.match(/[a-zA-Z_:][a-zA-Z0-9_:]*(?=\s*\{)/g) || []).forEach(function (n) {
            var b = n.replace(/_(bucket|sum|count)$/, '');
            if (METRICS[b]) n = b;
            used[n] = used[n] || [];
            if (used[n].indexOf(i) < 0) used[n].push(i);
          });
        });
        return reply(200, { metrics: Object.keys(used).map(function (n) {
          return METRICS[n] ? Object.assign(metric(n, []), { queries: used[n] }) : { name: n, component: '', kind: '', since: '', means: '', needs: '', queries: used[n] };
        }) }, 150);
      case 'POST /api/timeline':
        try { return reply(200, timeline(body), 450); } catch (e) { return reply(400, { error: e.message }); }
    }
    return reply(404, { error: 'No such API: ' + method + ' ' + u.pathname + '.' });
  };

  function findContext(name) { return CONTEXTS.find(function (x) { return x.name === name; }) || null; }
  function promShape(ctx, use) {
    var own = use && findContext(use);
    if (own && own.prometheus) return { selected: { describe: own.prometheus, source: 'saved context', own: true }, candidates: [] };
    return PROM[ctx] ? { selected: PROM[ctx], candidates: [] } : { selected: null, candidates: CANDIDATES };
  }

  // ---------- synthetic timeline ----------
  function noise(t, a) { return a * (0.6 * Math.sin(t / 97) + 0.3 * Math.sin(t / 31 + 1) + 0.1 * Math.sin(t / 7)); }
  // The load ramps up over the half hour before the page opened, then keeps growing slowly,
  // so a live view shows a step-up and a forecast that climbs.
  var T0 = Math.floor(Date.now() / 1000);
  function load(t) {
    var u = (t - (T0 - 1500)) / 600;
    return 1 + 1.6 / (1 + Math.exp(-u)) + 0.0004 * Math.max(0, t - (T0 - 900)) + noise(t, 0.06);
  }
  function round(v, d) { var p = Math.pow(10, d); return Math.round(v * p) / p; }

  function timeline(req) {
    var nowReal = Math.floor(Date.now() / 1000);
    var live = req.end == null;
    var end = live ? nowReal : req.end;
    var start = req.start < 0 ? end + req.start : req.start;
    if (end - start > 86400) throw new Error('The range can be at most 24 hours.');
    if (end <= start) throw new Error('The end must come after the start.');
    var step = Math.max(15, Math.ceil((end - start) / 720 / 15) * 15);
    start = Math.ceil(start / step) * step;
    end = Math.floor(end / step) * step;
    var times = [];
    for (var t = start; t <= end; t += step) times.push(t);
    var n = times.length;

    var params = Object.assign({}, TEMPLATES.find(function (x) { return x.name === req.template; }).parameters);
    var set = req.set || {};
    var num = function (k) { return parseFloat(set[k] != null ? set[k] : params[k]); };
    var queueT = num('slo.queue'), itlT = num('slo.itl'), target = num('slo.attainment');
    var conc = num('decode.concurrency') || 510;
    var tps = num('prefill.tokensPerSecond') || 3000;
    var pmin = num('prefill.minReplicas'), pmax = num('prefill.maxReplicas');
    var dmin = num('decode.minReplicas'), dmax = num('decode.maxReplicas');

    // A short scrape gap a third of the way in.
    var gapAt = Math.floor(n * 0.33);
    function gap(i) { return i >= gapAt && i < gapAt + 3; }

    var L = times.map(load);
    // Decode
    var dConc = [], dKv = [], dT1 = [], dT2 = [], dNeed = [], dAct = [], dReady = [], dRec = [];
    // Prefill
    var pTok = [], pQ = [], pT1 = [], pT2 = [], pNeed = [], pAct = [], pReady = [], pRec = [];
    var queue = [], itl = [], tq = [[], [], []], pq = [[], [], []];
    var held = dmin, heldSince = 0;
    for (var i = 0; i < n; i++) {
      var l = L[i], ti = times[i];
      var c = 420 * l + noise(ti * 1.3, 25);
      var kv = Math.min(0.98, 0.18 * l + 0.05 + noise(ti * 0.7, 0.02));
      var t1 = c / conc, t2 = kv / 0.7 * 1.5;
      var need = Math.max(t1, t2);
      var tok = 1750 * l + noise(ti * 1.1, 120), q = Math.max(0, 1.5 * (l - 1.6) + noise(ti, 0.4));
      var pt1 = tok / tps, pt2 = q / 4 + 0.2;
      var pneed = Math.max(pt1, pt2);
      // The recommendation follows need with a 2-minute scale-down window.
      var want = Math.min(dmax, Math.max(dmin, Math.ceil(need - 1e-9)));
      if (want > held) { held = want; heldSince = ti; } else if (want < held && ti - heldSince > 120) { held = want; heldSince = ti; }
      var pwant = Math.min(pmax, Math.max(pmin, Math.ceil(pneed - 1e-9)));
      var g = gap(i);
      dConc.push(g ? null : round(c, 1)); dKv.push(g ? null : round(kv, 4));
      dT1.push(g ? null : round(t1, 3)); dT2.push(g ? null : round(t2, 3)); dNeed.push(g ? null : round(need, 3));
      dAct.push(2); dReady.push(2); dRec.push(g ? null : held);
      pTok.push(g ? null : round(tok, 1)); pQ.push(g ? null : round(q, 2));
      pT1.push(g ? null : round(pt1, 3)); pT2.push(g ? null : round(pt2, 3)); pNeed.push(g ? null : round(pneed, 3));
      var restarting = i > n * 0.6 && i < n * 0.6 + Math.max(2, n * 0.03);
      pAct.push(2); pReady.push(restarting ? 1 : 2); pRec.push(g ? null : pwant);
      // Attainment falls as load grows past what two decode replicas handle well.
      var stress = Math.max(0, need - 2);
      var aItl = 0.995 - 0.11 * Math.pow(stress, 1.2) * Math.pow(0.05 / itlT, 1.3) + noise(ti * 0.9, 0.006);
      var aQueue = 0.998 - 0.03 * Math.max(0, pneed - 1.5) * Math.pow(0.5 / queueT, 1.2) + noise(ti * 1.7, 0.003);
      queue.push(g ? null : round(Math.min(1, Math.max(0, aQueue)), 4));
      // TTFT follows the prompt length, plus the wait when prefill is short.
      var plen = 900 + 400 * Math.sin(ti / 900) + noise(ti * 0.4, 60);
      var wait = 0.15 * Math.max(0, pneed - 1.5);
      [0.45, 1, 2.6].forEach(function (f, k) {
        pq[k].push(g ? null : Math.round(plen * f));
        tq[k].push(g ? null : round(0.08 + plen * f * 0.00035 + wait * (k + 1), 3));
      });
      itl.push(g ? null : round(Math.min(1, Math.max(0, aItl)), 4));
    }
    var last = n - 1;
    var dCur = dAct[last], dFin = dRec[last] != null ? dRec[last] : dCur;
    var pCur = pAct[last], pFin = pRec[last] != null ? pRec[last] : pCur;

    function plural(n) { return n + ' replica' + (n === 1 ? '' : 's'); }
    function headline(cur, fin) {
      if (fin > cur) return 'add ' + (fin - cur) + ' replica' + (fin - cur === 1 ? '' : 's') + ': ' + cur + ' → ' + fin;
      if (fin < cur) return 'remove ' + (cur - fin) + ' replica' + (cur - fin === 1 ? '' : 's') + ': ' + cur + ' → ' + fin;
      return 'keep ' + cur + ' replicas';
    }
    var dNeedL = dNeed[last] || 0, pNeedL = pNeed[last] || 0;
    var dReasons = [dFin > dCur
      ? 'Decode needs ' + Math.ceil(dNeedL) + ' replicas for the requests in progress, more than the current ' + dCur + '.'
      : 'Decode needs ' + plural(Math.max(dmin, Math.ceil(dNeedL))) + ' for the requests in progress, which the current ' + dCur + ' cover.',
      'The KV cache in use asks for ' + Math.ceil(dT2[last] || 0) + ' or fewer.'];
    var pReasons = ['Prefill needs ' + plural(Math.max(pmin, Math.ceil(pNeedL))) + ' for the uncached prompt work the router sends it, which the current ' + pCur + ' cover.',
      'The requests waiting ask for 1 or fewer.'];

    var tplEntry = TEMPLATES.find(function (x) { return x.name === req.template; });
    var pool = base(req), modelLabel = req.model || '';
    var out = {
      now: nowReal, start: start, end: end, step: step, live: live, times: times,
      model: { cluster: req.cluster, namespace: req.namespace, name: req.model, label: modelLabel, pools: [pool],
        epps: [{ service: pool + '-router-epp', pool: pool, role: '', job: pool + '-router-epp' }], coordinators: [], coordinator: '', prometheus: (findContext(req.use) || {}).prometheus || (PROM[req.cluster] || {}).describe },
      template: { name: req.template, description: tplEntry.description, model: tplEntry.model || '' },
      values: [],
      notes: ['decode: some pods have more than one vllm series; the advisor sums them per pod.'],
      slo: {
        target: target,
        metrics: [
          { name: 'itl', says: 'inter-token latency', threshold: itlT, unit: 's', role: 'decode', query: 'sum by (le) (rate(vllm:inter_token_latency_seconds_bucket{role="decode"}[2m]))', values: itl, latest: lastNum(itl) },
          { name: 'queue-prefill', says: 'prefill queueing', threshold: queueT, unit: 's', role: 'prefill', query: 'sum by (le) (rate(vllm:request_queue_time_seconds_bucket{role="prefill"}[2m]))', values: queue, latest: lastNum(queue) }
        ],
        distributions: [
          { name: 'ttft', says: 'time to first token', unit: 's', role: 'prefill', query: 'sum by (le) (rate(vllm:time_to_first_token_seconds_bucket{role="prefill"}[2m]))',
            quantiles: [0.5, 0.9, 0.99].map(function (q, k) { return { q: q, values: tq[k], latest: lastNum(tq[k]) }; }) },
          { name: 'prompt', says: 'prompt length', unit: 'tokens', role: 'prefill', query: 'sum by (le) (rate(vllm:request_prompt_tokens_bucket{role="prefill"}[2m]))',
            quantiles: [0.5, 0.9, 0.99].map(function (q, k) { return { q: q, values: pq[k], latest: lastNum(pq[k]) }; }) }
        ],
        prediction: []
      },
      roles: [
        { name: 'prefill', deployment: pool + '-prefill', min: pmin, max: pmax, gpusPerPod: 1, replicas: pCur, ready: pReady[last],
          actual: pAct, ready_series: pReady, recommended: pRec, need: pNeed,
          terms: [{ label: 'the uncached prompt work the router sends it', values: pT1 }, { label: 'the requests waiting', values: pT2 }],
          signals: [mockSignal('tokens', 'uncached prompt tokens per second', 'The prompt tokens per second that miss the prefix cache and must be computed.', 'the uncached prompt work the router sends it', 'sum(rate(vllm:prompt_tokens_by_source_total{source="local_compute"}[5m]))', pTok),
                    mockSignal('queue', 'the requests waiting for prefill', 'The requests queued on the prefill pods, waiting for a slot.', 'the requests waiting', 'sum(vllm:num_requests_waiting{role="prefill"})', pQ)],
          queries: { requested: 'max(kube_deployment_spec_replicas{namespace="llm-d",deployment="ds-lite-prefill"})', ready: 'max(kube_deployment_status_replicas_ready{namespace="llm-d",deployment="ds-lite-prefill"})' },
          formula: 'max(tokens / 37540, queue / 8)',
          scaling: 'minReplicaCount: 2\nmaxReplicaCount: 4\npollingInterval: 15\nadvanced:\n  scalingModifiers:\n    target: "1"\n    metricType: AverageValue\n    formula: "max(tokens / 37540, queue / 8)"',
          latest: { headline: headline(pCur, pFin), current: pCur, final: pFin, reasons: pReasons },
          gpus: mockGpus(1, pCur, pFin),
          calibration: { kind: 'peak', parameter: 'prefill.knee', value: 53628, scale: 0.7, sized: 37540, unit: 'prompt tokens/s', per: 'replica',
            modelLabel: modelLabel, templateModel: tplEntry.model || '',
            lookback: '24h', peak: 41260, pod: 'ds-lite-prefill-7d9f-0abcd', verdict: 'unproven',
            pods: [{ pod: 'ds-lite-prefill-7d9f-0abcd', peak: 41260 }, { pod: 'ds-lite-prefill-7d9f-1abcd', peak: 38910 }],
            query: '(sum by (pod) (max by (pod, engine) (rate(vllm:prompt_tokens_by_source_total{role="prefill",source="local_compute"}[1m]))))[24h:1m]',
            title: 'Peak below the configured knee',
            text: 'The most any pod computed in the last 24h is about 41,300 prompt tokens/s (ds-lite-prefill-7d9f-0abcd), below prefill.knee 53,628 and past the 37,500 each replica is sized to. The peak alone cannot establish the knee. A higher candidate requires prefill queue-time attainment at the peak.',
            set: null } },
        { name: 'decode', deployment: pool + '-decode', min: dmin, max: dmax, gpusPerPod: 2, replicas: dCur, ready: dReady[last],
          actual: dAct, ready_series: dReady, recommended: dRec, need: dNeed,
          terms: [{ label: 'the requests in progress', values: dT1 }, { label: 'the KV cache in use', values: dT2 }],
          signals: [mockSignal('conc', 'the requests running and waiting on decode', 'The requests on the decode pods, running or waiting.', 'the requests in progress', 'sum(vllm:num_requests_running{role="decode"}) + sum(vllm:num_requests_waiting{role="decode"})', dConc),
                    mockSignal('kv', 'the share of KV cache in use', 'The mean share of KV cache in use on the decode pods.', 'its KV cache use to stay under the limit', 'avg(vllm:kv_cache_usage_perc{role="decode"})', dKv)],
          queries: { requested: 'max(kube_deployment_spec_replicas{namespace="llm-d",deployment="ds-lite-decode"})', ready: 'max(kube_deployment_status_replicas_ready{namespace="llm-d",deployment="ds-lite-decode"})' },
          formula: 'max(conc / 510, pods * kv / 0.8)',
          scaling: 'minReplicaCount: 2\nmaxReplicaCount: 6\npollingInterval: 15\nadvanced:\n  scalingModifiers:\n    target: "1"\n    metricType: AverageValue\n    formula: "max(conc / 510, pods * kv / 0.8)"',
          latest: { headline: headline(dCur, dFin), current: dCur, final: dFin, reasons: dReasons },
          gpus: mockGpus(2, dCur, dFin) }
      ]
    };
    // As timeline.gpu_total: the model's GPUs, over the roles.
    out.gpus = ['current', 'recommended', 'change'].reduce(function (t, k) {
      t[k] = out.roles[0].gpus[k] + out.roles[1].gpus[k]; return t;
    }, {});

    // Values: the template's parameters plus what discovery found, marked by source.
    var discovered = {
      'namespace': req.namespace, 'model': req.model, 'pool': pool, 'pools': pool, 'epp.service': pool + '-router-epp', 'epp.job': pool + '-router-epp',
      'decode.selector': 'namespace="' + req.namespace + '",pod=~"' + pool + '-decode-[0-9a-z]+-[0-9a-z]{5}"',
      'prefill.selector': 'namespace="' + req.namespace + '",pod=~"' + pool + '-prefill-[0-9a-z]+-[0-9a-z]{5}"'
    };
    Object.keys(discovered).forEach(function (k) { out.values.push({ name: k, value: set[k] != null ? set[k] : discovered[k], source: set[k] != null ? 'set' : 'discovered' }); });
    Object.keys(params).sort().forEach(function (k) { out.values.push({ name: k, value: set[k] != null ? set[k] : params[k], source: set[k] != null ? 'set' : 'default' }); });

    // The model's prompt-token rates: arrivals run a little ahead of what prefill finishes
    // while the load climbs. The mock EPP has Flow Control off.
    var sel = 'namespace="' + req.namespace + '",job="' + pool + '-router-epp",plugin_name="approx-prefix-cache-producer",endpoint_role="prefill"';
    var inc = times.map(function (t, i) { return gap(i) ? null : round(18 * (1750 * L[i] + noise(t * 1.1, 120)), 0); });
    var outR = times.map(function (t, i) { return gap(i) ? null : round(18 * (1750 * L[Math.max(0, i - 4)] + noise(t * 0.9, 90)), 0); });
    out.rates = { flowControl: false, role: 'prefill', notes: [], metrics: [
      { name: 'incoming', says: 'incoming rate', unit: 'tokens/s', values: inc, latest: lastNum(inc),
        query: 'sum(rate(llm_d_epp_prefix_prompt_tokens_sum{' + sel + '}[1m]))',
        text: 'Flow Control is off, from the EPP\'s configuration. The EPP dispatches each request when it arrives, so the prompt tokens its approx-prefix-cache-producer records per second, over 1m, are the arrival rate. They count each prompt whole, cached or not.' },
      { name: 'outgoing', says: 'outgoing rate', unit: 'tokens/s', values: outR, latest: lastNum(outR),
        query: 'sum(rate(vllm:prompt_tokens_total{' + discovered['prefill.selector'] + '}[1m]))',
        text: 'The prompt tokens per second the prefill pods finish, cached or not, over 1m: vLLM counts a request\'s prompt once its prefill is done.' }] };

    if (live) predict(out, req.predict || { window: 600, horizon: 1800 });
    return out;
  }

  // As timeline.gpus: a role's GPUs now and at the recommended size.
  function mockGpus(per, cur, fin) { return { perReplica: per, current: cur * per, recommended: fin * per, change: (fin - cur) * per }; }

  function lastNum(a) { for (var i = a.length - 1; i >= 0; i--) if (a[i] != null) return a[i]; return null; }
  function slope(times, vals, window) {
    var tEnd = times[times.length - 1], sx = 0, sy = 0, sxx = 0, sxy = 0, k = 0;
    for (var i = 0; i < times.length; i++) {
      if (times[i] < tEnd - window || vals[i] == null) continue;
      var x = times[i] - tEnd; sx += x; sy += vals[i]; sxx += x * x; sxy += x * vals[i]; k++;
    }
    if (k < 3) return { a: lastNum(vals) || 0, b: 0 };
    var b = (k * sxy - sx * sy) / (k * sxx - sx * sx || 1);
    return { a: sy / k - b * sx / k, b: b };
  }
  function predict(out, p) {
    var start = out.now, ptimes = [];
    var st = Math.max(60, Math.ceil(p.horizon / 60 / 60) * 60);
    for (var t = start; t <= start + p.horizon; t += st) ptimes.push(t);
    var minutes = Math.round((p.window || 600) / 60);
    out.roles.forEach(function (r) {
      var fits = r.terms.map(function (term) { return slope(out.times, term.values, (p.window || 600)); });
      var terms = r.terms.map(function (term, j) {
        return { label: term.label, values: ptimes.map(function (t) { return Math.max(0, Math.round((fits[j].a + fits[j].b * (t - out.end)) * 1000) / 1000); }) };
      });
      var need = ptimes.map(function (t, i) { return Math.max.apply(null, terms.map(function (x) { return x.values[i]; })); });
      var cur = null, max = null;
      for (var i = 0; i < ptimes.length; i++) {
        if (cur == null && need[i] > r.replicas) cur = ptimes[i] - start;
        if (max == null && need[i] > r.max) max = ptimes[i] - start;
      }
      var growing = fits.map(function (f, j) { return { f: f, j: j }; }).sort(function (a, b) { return b.f.b - a.f.b; })[0];
      var sentences = [];
      var label = r.terms[growing.j].label;
      if (max != null) sentences.push('At the current growth of ' + label + ', ' + r.name + ' will need more than its ' + r.max + ' replicas in about ' + Math.max(1, Math.round(max / 60)) + ' minutes.');
      if (cur != null && cur > 0) sentences.push('At its pace over the last ' + minutes + ' minutes, ' + r.name + ' will need more than its current ' + r.replicas + ' replicas in about ' + Math.max(1, Math.round(cur / 60)) + ' minutes.');
      else if (cur === 0) sentences.push(capital(r.name) + ' already needs more than its current ' + r.replicas + ' replicas.');
      r.prediction = { sentences: sentences, exceedsCurrentIn: cur, exceedsMaxIn: max };
      // Mock data has no trigger reads per term: take the first term as the one that reads
      // only rates, and fit its own values, which the server does from the rates themselves.
      r.forecast = {
        method: 'Only a term whose triggers are all rates is forecast: a trigger whose query takes rate(), irate() or increase(), and no histogram_quantile(). Each of its rates is extended along a straight line, the least-squares fit of its reads over the last ' + minutes + ' minutes, starting from its latest read and never below 0. The term is then recomputed with the formula from those values. A term that reads a level or a latency has no forecast, and the need, the largest term, is not forecast either, since its other terms are not.',
        window: p.window || 600, times: ptimes,
        terms: [{ label: r.terms[0].label, index: 0, values: terms[0].values,
          inputs: [{ name: 'rate', says: r.terms[0].label, latest: lastNum(r.terms[0].values) || 0, slope: fits[0].b, points: 40 }] }],
        skipped: r.terms.slice(1).map(function (t, j) { return { label: t.label, index: j + 1, why: 'it reads a level, which is not a rate' }; })
      };
    });
    out.slo.metrics.forEach(function (m) {
      var f = slope(out.times, m.values, (p.window || 600));
      if (f.b >= 0 || m.latest == null) return;
      if (m.latest < out.slo.target) {
        out.slo.prediction.push(capital(m.says) + ' attainment is already below the ' + Math.round(out.slo.target * 100) + ' percent target.');
        return;
      }
      var secs = (out.slo.target - f.a) / f.b;
      if (secs > 0 && secs <= p.horizon) {
        out.slo.prediction.push('At its pace over the last ' + minutes + ' minutes, ' + m.says + ' attainment falls below the ' + Math.round(out.slo.target * 100) + ' percent target in about ' + Math.max(1, Math.round(secs / 60)) + ' minutes.');
      }
    });
  }
  function capital(s) { return s.charAt(0).toUpperCase() + s.slice(1); }

  // Demo hooks for screenshots: ?mock&open=settings or ?mock&open=signals.
  var open = new URLSearchParams(location.search).get('open');
  if (open) setTimeout(function () {
    if (open === 'settings') { document.getElementById('btn-settings').click(); document.getElementById('advanced').open = true; }
    if (open === 'signals') document.querySelectorAll('details.signals').forEach(function (d) { d.open = true; });
    if (open === 'hover') {
      var hit = document.querySelectorAll('.role .hit')[1], r = hit.getBoundingClientRect();
      hit.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, clientX: r.left + r.width * 0.9, clientY: r.top + 80 }));
    }
  }, 1500);
})();
