/* The run builder's stages that another page can draw too, each the HTML of a recipe: Where, with what its machines
   are asked. One factory, NulliusStages({root, schema, C, r, changed, shown, request}): the page's root, its schema, the
   recipe core and the recipe it holds (r()); `changed(what)` draws the page again ('form': the open stage, 'plan': the
   recipe checked again, 'page': both and the page's own parts), `shown(step)` says whether a stage is on screen,
   `request` is nulliusFetch. It adds no listener: the page passes its events to on(event). One window global in a page
   (NulliusStages), the same factory under Node. */
(function (global, stages) {
  if (typeof module === 'object' && module.exports) module.exports = stages(require('./parts.js'));
  else global.NulliusStages = stages(global.NulliusParts);
})(typeof globalThis !== 'undefined' ? globalThis : this, parts => function NulliusStages(given) {
  'use strict';
  const {root, schema, C, r, changed, shown, request} = given, $ = s => root.querySelector(s);
  const {esc, button, words, tile, radioOf, icon, machineTile, field} = parts;
  // what a unit is: the benchmark's, or a setup's own when only setups run (a conversation, where the paper batches its questions)
  const unitsOf = rec => { const b = C.standardBench(rec) || {}, runs = C.runsOf(rec), own = (b.setups || []).filter(x => runs.includes(x.key));
    return own.length && own.length === runs.length ? own[0].units : b.units || {noun: 'unit', nouns: 'units'}; };
  // The yes to an agent running as you: asked only for the local backend, where it is no sandbox. Its field names the
  // error asking for it, said under the box (fieldErrors).
  const consentBox = rec => `<label class="nb-field nb-consent"><span><input type="checkbox" data-field="unsandboxed" data-std-unsandboxed ${rec.unsandboxed ? 'checked' : ''}> Run it as me, not sandboxed</span></label>`;
  // A benchmark whose units each boot a VM of their own (OSWorld's guest): a Where option has a value declaring
  // one (needs.<value>.vm); vmMemory, that VM's memory in GB under the chosen values, 0 for none.
  const bootsVms = b => Object.values((b || {}).options || {}).some(o => o.step === 'where' && Object.values(o.needs || {}).some(n => n && n.vm));
  const vmMemory = (rec, b) => Math.max(0, ...Object.entries((b || {}).options || {}).filter(([, o]) => o.step === 'where')
    .map(([n, o]) => (((o.needs || {})[(rec.bench_options || {})[n] ?? o.default] || {}).vm || {}).memory_gb || 0));
  // Boat's sizes as the account offers them (nullius/standard/backends/boat.py, SIZES), each with why it cannot be chosen:
  // the account cannot start one, or it is too small to boot the unit's own VM (boat.fits).
  const boatSizes = (rec, b) => { const mem = vmMemory(rec, b);
    return ((schema.standardHere || {}).boatSizes || []).map(z => z.why ? {...z, note: 'Not on this account', why: 'Not on this account: ' + z.why}
      : mem && typeof z.memory_gb === 'number' && z.memory_gb <= mem ? {...z, note: 'Too small', why: `Too small for ${b.label}'s ${mem} GB VM`} : {...z, why: ''}); };
  // A container run's network tier (recipe.py: network, network_allow, network_hosts; run --network, --allow): what the
  // benchmark grants a unit beyond the model route, narrowed. Containers alone hold one, so it is asked under Container.
  function networkTier(rec, own) {
    const here = schema.standardHere || {}, tier = rec.network || '', allow = rec.network_allow || [], presets = C.networkPresets(rec) || [];
    // a setup runs the benchmark's own scripts, whose network no tier holds (recipe.py refuses it): nothing to choose
    const why = own ? `${own.label} runs the benchmark's own scripts, whose network no tier holds` : '';
    return '<div class="nb-sectionhead std-wherehead"><h3>Network</h3></div>'
      + `<div class="nb-pick-grid std-backends std-boat-sizes">${(here.networkTiers || []).map(t => tile({attr: 'std-network', key: t.key, on: tier === t.key && !(why && t.key),
          disabled: !!(why && t.key), why, note: why && t.key ? 'Not with ' + own.label : '', title: t.label, tip: t.says})).join('')}</div>`
      // what an allowlist lets through, under its own head: its presets are no more tiers
      + (tier === 'allowlist' && !why ? '<div class="nb-sectionhead std-wherehead"><h3>Allowlist</h3></div>'
        + (presets.length ? `<div class="nb-pick-grid std-backends std-boat-sizes">${presets.map(p => tile({attr: 'std-allow', key: p.key, on: allow.includes(p.key), title: p.label})).join('')}</div>` : '')
        + field('Hosts', 'network_hosts', rec.network_hosts || '', {placeholder: 'example.com:443 *.example.org'}) : '');
  }
  // The standard's Where step. Machines: hosts (this machine, Settings hosts; one shard each) or Boat sandboxes (a VM
  // per unit, as many at once as the account runs), never both. How it runs: on hosts, local processes or a container;
  // in a sandbox, or for a benchmark whose units boot VMs of their own (which a container cannot start), fixed.
  function standardWhere(rec) {
    const here = schema.standardHere || {}, list = C.whereList(rec), H = schema.hosts || [], b = C.standardBench(rec);
    const sandboxes = rec.backend === 'boat', vms = bootsVms(b), noun = unitsOf(rec).noun;
    const backend = rec.backend || 'local';
    const selected = C.standardOthers(rec).filter(o => C.chosenOf(rec).includes(o.key));
    const dockerWhy = list.includes('local') && here.docker ? 'Not on this machine: ' + here.docker : '';
    // Review's rule (nullius/standard/pages/recipe.py): a setup's image installs what has an install; nothing else reaches its container
    const cannot = selected.some(o => o.setup) ? optionNeeds(rec).host.filter(n => (b.host || {})[n] && !b.host[n].install.length) : [];
    const containerWhy = dockerWhy || (cannot.length ? cannot.map(n => b.host[n].label).join(', ') + ' cannot be provided in a container: choose local processes.' : '');
    const agentRun = b && selected.some(o => !o.control && !o.setup && o.kind === 'agent');      // Review's rule (recipe.py): an agent runs as you
    const kind = (v, label, why = '') => `<button type="button" data-std-machines="${v}" aria-pressed="${(v === 'boat') === sandboxes}"${why ? ` disabled aria-disabled="true" title="${esc(why)}"` : ''}>${label}</button>`;
    const machine = (v, t, sub) => machineTile('std-where', v, t, sub, list.includes(v));
    const how = (v, t, sub, why) => tile({attr: 'std-backend', key: v, on: backend === v && !why, disabled: !!why, why, note: why ? (v === 'local' ? why : 'Not usable here') : v === 'local' ? 'Not sandboxed' : `Each ${noun} in a container`, mark: v === 'local' ? icon('terminal') : icon('container'), title: t, tip: sub});
    const dockerOnly = Object.entries((b || {}).environments || {}).filter(([, e]) => !e.local_ok).map(([n]) => n);
    const web = agentRun && Object.values((b || {}).environments || {}).some(e => e.network);   // an agent's public web proxy
    // a VM benchmark's provider of one value goes on the fixed line; several are its cards (benchOptions)
    const provider = vms && Object.values(b.options || {}).find(o => o.step === 'where' && o.values && o.values.length === 1 && Object.values(o.needs || {}).some(n => n && n.vm));
    let sizes = '';
    if (sandboxes && !here.boat) {
      const offered = boatSizes(rec, b);
      const size = rec.boat_size || 'small';
      sizes = '<div class="nb-sectionhead std-wherehead"><h3>VM size</h3></div>'
        + `<div class="nb-pick-grid std-backends std-boat-sizes">${offered.map(z => tile({attr: 'std-boat-size', key: z.key, on: size === z.key && !z.why,
          disabled: !!z.why, why: z.why, note: z.note || z.spec, title: z.label})).join('')}</div>`;
    }
    return '<div class="nb-sectionhead"><h2>Where does it run?</h2></div>'
      + `<div class="std-machines" role="group" aria-label="Machines">${kind('hosts', 'Hosts')}${kind('boat', 'Sandboxes', here.boatKey ? here.boat || '' : '')}</div>`
      + (sandboxes ? `<div class="std-boat-card${here.boat ? ' off' : ''}"><strong><img class="std-boat-logo on-light-bg" src="/static/brand/boat.svg" alt="" aria-hidden="true"><img class="std-boat-logo on-dark-bg" src="/static/brand/boat-dark.svg" alt="" aria-hidden="true">Boat</strong>${here.boat ? (here.boatKey ? `<span class="nb-error">${esc(here.boat)}</span>` : button('Add API Key', 'data-href="/settings#sandbox-boat-key"', 'nb-inlinebutton std-boat-key')) : ''}</div>` + sizes
        : `<div class="nb-pick-grid nb-where std-hosts">${machine('local', 'This machine', 'Runs here')}${H.map(h => machine(h.entry, h.label, 'Over SSH')).join('')}</div>`
        + (list.some(w => w !== 'local') ? button('Test connection', 'id="nb-test-host"') + ' <span id="nb-hosttest" class="nb-note"></span>' : ''))
      + '<div class="nb-sectionhead std-wherehead"><h3>Isolation</h3></div>'
      + (sandboxes || vms
        ? (vms && !sandboxes ? `<div class="nb-fixed std-isolation"><span>As you, on the machine</span><small>A container that Nullius starts cannot start the ${esc(noun)}s' VMs</small></div>` : '')
          + `<div class="nb-fixed std-isolation"><span>${vms ? `Each ${esc(noun)} in its own VM` : `The agent alone in each ${esc(noun)}'s VM`}</span>`
          + `<small>${vms ? (provider ? (sandboxes ? `${esc((provider.names || {})[provider.values[0]] || words(provider.values[0]))}, inside the ${esc(noun)}'s Boat VM` : `${esc(provider.label)}: ${esc((provider.names || {})[provider.values[0]] || words(provider.values[0]))}, used by ${esc(b.label)} itself`) : '') : 'Answers and keys stay on this machine'}</small></div>`
        : `<div class="nb-pick-grid std-backends">${how('local', 'Local processes', 'Its commands run as you, on the machine, not sandboxed.', C.containerOnly(rec) ? `Every ${noun} needs a container` : '')}`
          + how('container', 'Container', web ? 'Sandboxed: Nullius starts a container for each unit, whose only ways out are its relay and a public web proxy.'
            : 'Sandboxed: Nullius starts a container for each unit, whose only way out is its relay.', containerWhy) + '</div>'
          + (backend === 'container' ? networkTier(rec, selected.find(o => o.setup)) : ''))
      + (b ? benchOptions(rec, b, 'where') : '')
      + (agentRun && backend === 'local' ? consentBox(rec) : '')
      + (dockerOnly.length && backend !== 'container' && agentRun ? `<p class="nb-note nb-error">${esc(dockerOnly.join(', '))}: ${dockerOnly.length > 1 ? 'these environments need' : 'this environment needs'} a container - ${sandboxes ? 'in a Boat VM' : 'on local processes'} their units are recorded as not run.</p>` : '')
      + (sandboxes ? '' : hostSetup(rec));
  }
  // What the chosen options of the benchmark need: an embedding model, requirements of the machine (standard.json host).
  function optionNeeds(rec) {
    const b = C.standardBench(rec), out = {embeddings: [], host: []};
    if (!b) return out;
    // each participant's values, as the run gets them (definitions.bench_options_of): the setups chosen, and
    // 'yours' for every agent, Module or check; an option applies under its setups and its `when`
    const runs = C.runsOf(rec), setups = (b.setups || []).map(x => x.key);
    const scopes = [...runs.filter(k => setups.includes(k)), ...(runs.some(k => !setups.includes(k)) || !runs.length ? ['yours'] : [])];
    for (const scope of scopes) {
      const opts = Object.entries(b.options || {}).filter(([, o]) => (!o.datasets.length || C.datasetsOf(rec).some(id => o.datasets.includes(id)))
        && (o.setups || ['yours']).some(s => s === scope || (scope === 'yours' && s === 'agent')));
      const vals = Object.fromEntries(opts.map(([n, o]) => [n, (rec.bench_options || {})[n]
        ?? (scope === 'yours' && o.yours && !Object.keys(o.by || {}).length ? o.yours : o.default)]));
      for (const [n, o] of opts) {
        if (!Object.entries(o.when || {}).every(([k, vs]) => vs.includes(vals[k] ?? (b.options[k] || {}).default))) continue;
        const need = (o.needs || {})[vals[n]] || {};
        if (need.embeddings && !out.embeddings.includes(need.embeddings)) out.embeddings.push(need.embeddings);
        for (const h of need.host || []) if (!out.host.includes(h)) out.host.push(h);
      }
    }
    return out;
  }
  // The machines' setup for those requirements: each chosen machine's state, a check, an install on an explicit
  // click (sudo -n: a machine whose sudo asks for a password is told the commands instead), the commands to copy.
  const hostState = {};                                       // benchmark:entry:requirement -> {missing, error, said}
  function hostSetup(rec) {
    const b = C.standardBench(rec), need = optionNeeds(rec).host;
    if (!b || !need.length) return '';
    // a container setup's image installs what it can, and Review refuses the rest: nothing is asked of a machine
    const chosen = C.standardOthers(rec).filter(o => C.chosenOf(rec).includes(o.key));
    if ((rec.backend || 'local') === 'container' && chosen.length && chosen.every(o => o.setup)) return '';
    const reqs = need.map(n => [n, (b.host || {})[n]]).filter(([, r]) => r);
    const local = ((schema.standardHere || {}).host || {})[b.key] || {};
    const lacks = [];                     // a chosen machine known to lack one: said once, under the requirements
    return reqs.map(([name, req]) => {
      const lines = req.install || [];
      const machines = C.whereList(rec);
      const rows = machines.map(w => {
        const st = hostState[b.key + ':' + w + ':' + name] || (w === 'local' ? {missing: local[name] ? {[name]: local[name]} : {}} : null);
        const missing = st && st.missing && st.missing[name];
        if (missing && missing.length) lacks.push(`${w === 'local' ? 'This machine' : C.machineLabel(w)} lacks ${req.label} (${missing.join(', ')})`);
        const state = !st ? 'Not checked' : st.error ? st.error : missing && missing.length ? 'Missing' : 'Ready';
        const attrs = `data-hostreq-name="${esc(name)}"`;
        return `<div class="std-hostreq-row">${machines.length > 1 || w !== 'local' ? `<strong>${esc(w === 'local' ? 'This machine' : C.machineLabel(w))}</strong>` : ''}`
          + `<span class="std-hostreq-names">${esc(req.summary || req.label)}</span>`
          + `<div class="std-hostreq-actions"><span class="${!st || st.error || missing && missing.length ? 'nb-error' : ''}"${missing ? ` title="${esc(missing.join(', '))}"` : ''}>${esc(state)}</span>`
          + button('Check', `data-hostreq-check="${esc(w)}" ${attrs}`, 'nb-button')
          + (lines.length && (missing && missing.length || st && st.error) ? button('Install', `data-hostreq-install="${esc(w)}" ${attrs}`, 'nb-button nb-primary') : '')
          + `</div>${st && st.said ? `<small>${esc(st.said)}</small>` : ''}</div>`;
      }).join('');
      return `<div class="nb-sectionhead std-wherehead"><h3>${esc(req.label)}</h3></div><div class="std-hostreq">${rows}`
        + (lines.length ? `<details><summary>Install manually</summary><div class="std-code"><div class="std-code-head"><span></span><button type="button" class="std-copy" data-copy-code>Copy</button></div><pre><code>${esc(lines.join('\n'))}</code></pre></div></details>` : '') + '</div>';
    }).join('') + (lacks.length ? `<p class="nb-note nb-error std-hostreq-lacks" role="status">${esc(lacks.join('; '))}: ${esc(b.label)} cannot run there. Run waits until it is there.</p>` : '');
  }
  async function hostReq(entry, what, name) {
    const rec = r(), b = C.standardBench(rec), key = b.key + ':' + entry + ':' + name;
    hostState[key] = {...(hostState[key] || {}), said: what === 'install' ? 'Installing…' : 'Checking…', error: ''};
    changed('form');
    try {
      const res = await request('/new-run/host/' + what, {method: 'POST', headers: {'X-CSRF-Token': schema.csrf},
        body: new URLSearchParams({entry, benchmark: b.key, requirements: name})});
      const j = await res.json();
      if (what === 'install' && j.ok) return hostReq(entry, 'check', name);
      hostState[key] = j.ok ? {missing: j.missing || {}} : {...(hostState[key] || {}), error: j.error || ('HTTP ' + res.status), said: j.manual ? 'Use Install manually below' : ''};
    } catch (e) { hostState[key] = {error: String(e)}; }
    changed('form');
  }
  // A benchmark's own options (a search, a mode), for the chosen datasets they apply to, and what a value needs of this
  // machine. Those an agent's or Module's run takes ('yours') on the Setup step, with the agents; those only a setup
  // takes (a retriever, a top-k of the paper's pipeline) in the procedure's tab, while it runs.
  // A benchmark with agents of its own: its agent option is each one's own choice, and an option whose `when` names
  // agents is in the tab of each of them (scope 'own', `agent` the one); else the options of `scope`.
  function benchOptions(rec, b, scope = 'yours', agent = null) {
    const local = ((schema.standardHere || {}).host || {})[b.key] || {};
    const chosen = C.runsOf(rec), owned = C.ownAgentsOf(b).length > 0;
    const given = {...(rec.bench_options || {}), ...(agent ? {agent: agent.agent} : {})};
    return Object.entries(b.options || {}).filter(([, o]) => !o.limit && o.step === (['where', 'dataset'].includes(scope) ? scope : ''))   // a bound of the upstream's own is with the limits
      .filter(([n, o]) => !owned || (n !== 'agent' && (scope === 'own') === !!(o.when || {}).agent))
      .filter(([, o]) => !o.datasets.length || C.datasetsOf(rec).some(id => o.datasets.includes(id)))
      // one that applies only under another's values (a top-k, only with a retrieval) is left out otherwise
      .filter(([, o]) => Object.entries(o.when || {}).every(([k, vs]) => vs.includes(given[k] ?? (b.options[k] || {}).default)))
      .filter(([, o]) => {
        if (scope === 'own') return true;
        const on = o.setups || ['yours'];
        if (o.step) return on.some(s => s === 'yours' ? chosen.some(k => !(b.setups || []).some(x => x.key === k)) : chosen.includes(s));
        const shared = on.includes('yours') && on.includes('original');
        if (scope === 'shared') return shared;
        if (shared) return false;
        // 'agent': an agent's run alone takes it, shown with the agents
        return scope === 'setup' ? !on.includes('yours') && !on.includes('agent') && on.some(k => chosen.includes(k)) : on.includes('yours') || on.includes('agent');
      })
      .map(([n, o]) => {
      // the defaults of the participants it applies to: the setups' own, an agent's or a Module's (yours) when it
      // has one; a value some setups alone take (only) is left out when none of them runs
      const yours = ['shared', 'yours'].includes(scope) && chosen.some(k => !(b.setups || []).some(x => x.key === k)),
        theirs = scope !== 'yours' && (o.setups || []).some(s => chosen.includes(s));
      const defaults = new Set([...(theirs || !yours ? [o.default] : []), ...(yours ? [o.yours && !Object.keys(o.by || {}).length ? o.yours : o.default] : [])]);
      const values = o.values && o.values.filter(v => !(o.only || {})[v] || o.only[v].some(s => chosen.includes(s)));
      const given_ = (rec.bench_options || {})[n], cur = given_ ?? [...defaults][0];
      if (values) o = {...o, values};
      if (scope === 'where' && o.values.length === 1 && Object.values(o.needs || {}).some(x => x && x.vm)) return '';   // on the How it runs line
      if (scope === 'where' && o.values.length === 1) return `<div class="nb-sectionhead std-wherehead"><h3 title="${esc(o.summary)}">${esc(o.label)}</h3></div><p class="nb-fixed"${(o.about || {})[cur] ? ` title="${esc(o.about[cur])}"` : ''}>${esc((o.names || {})[cur] || cur)}</p>`;
      if (o.pattern) return `<label class="nb-field std-optselect" title="${esc(o.summary)}${o.example ? esc(' e.g. ' + o.example) : ''}">${esc(o.label)}<input data-bench-opt-select="${esc(n)}" value="${esc(cur === o.default ? '' : cur)}" placeholder="${esc(o.default === 'default' && !o.limit ? 'Provider default' : o.default)}" aria-label="${esc(o.label)}" pattern="${esc(o.pattern)}" autocomplete="off" spellcheck="false"></label>`;
      const on = v => given_ === undefined ? defaults.has(v) : v === cur, radio = radioOf(o.values, on);
      const tileOf = v => { const need = (o.needs || {})[v] || {};
        const foot = [need.embeddings ? `<span class="nb-tick" title="${esc(need.embeddings)} through the run's relay">${need.embeddings.includes('/') ? 'OpenRouter key' : 'OpenAI or OpenRouter key'}</span>` : '',
          need.reranker ? `<span class="nb-tick">reranker ${esc(need.reranker)}</span>` : '',
          ...(need.host || []).filter(h => local[h]).map(h => `<span class="nb-tick no" title="${esc(((b.host || {})[h] || {}).summary || '')}">needs ${esc(((b.host || {})[h] || {}).label || h)}</span>`),
          defaults.has(v) ? '<span class="nb-tag">default</span>' : ''].join('');
        return tile({attr: 'bench-opt', key: n, data: ` data-bench-val="${esc(v)}"`, on: on(v), radio: radio(v), title: (o.names || {})[v] || v, mark: '', tip: (o.about || {})[v] || '', foot}); };
      return `<div class="nb-sectionhead std-wherehead"><h3 title="${esc(o.summary)}">${esc(o.label)}${o.datasets.length ? ' · ' + esc(o.datasets.join(', ')) : ''}</h3></div>`
        // by the data: every value with its line (or a need) - cards of one size, the line whole; plain values - one small
        // card each, all one size, or a select past five of them (a line some have is their tooltip)
        + (o.values.some(v => ((o.needs || {})[v] || {}).embeddings || ((o.needs || {})[v] || {}).reranker || (((o.needs || {})[v] || {}).host || []).some(h => local[h]))
          ? `<div class="nb-pick-grid std-optgrid" role="radiogroup" aria-label="${esc(o.label)}">${o.values.map(tileOf).join('')}</div>`
          : o.values.length > 5
          ? `<label class="nb-field std-optselect"><select data-bench-opt-select="${esc(n)}" aria-label="${esc(o.label)}">${o.values.map(v => `<option value="${esc(v)}"${v === cur ? ' selected' : ''} title="${esc((o.about || {})[v] || '')}">${esc(v === 'default' && !(o.names || {})[v] ? 'Default' : ((o.names || {})[v] || v) + (defaults.has(v) ? ' (default)' : ''))}</option>`).join('')}</select></label>`
          : `<div class="std-valgrid" style="--w:${Math.max(7, ...o.values.map(v => String((o.names || {})[v] || v).length))}ch" role="radiogroup" aria-label="${esc(o.label)}">${o.values.map(v => `<button class="nb-tile std-val" data-bench-opt="${esc(n)}" data-bench-val="${esc(v)}" ${radio(v)} title="${esc((o.about || {})[v] || (defaults.has(v) ? 'default' : v))}"><strong>${esc((o.names || {})[v] || v)}</strong>${defaults.has(v) ? '<small>default</small>' : ''}</button>`).join('')}</div>`);
    }).join('');
  }
  // What Where holds that its benchmark or the account cannot take, changed before Where is drawn (drawing changes
  // nothing): a container for units that boot VMs, local processes where every unit needs a container, a Boat size the
  // account cannot start or too small for their VM.
  function keepWhere(rec) {
    const here = schema.standardHere || {}, b = C.standardBench(rec), vms = bootsVms(b);
    if (vms && rec.backend === 'container') {                               // recipe.py refuses it: nothing to choose
      rec.backend = 'local'; delete rec.network; delete rec.network_allow; delete rec.network_hosts;      // a tier is a container's
    }
    C.keepContainer(rec);
    if (rec.backend === 'boat' && !here.boat) {
      const offered = boatSizes(rec, b), fit = offered.find(z => !z.why);
      if (fit && !offered.some(z => z.key === (rec.boat_size || 'small') && !z.why)) rec.boat_size = fit.key;
    }
  }
  async function testHost(entry){
    if(entry==='local')return;
    const out=$('#nb-hosttest'), st=root.querySelector(`[data-host-state="${CSS.escape(entry)}"]`);
    out.textContent='testing…';
    try{const res=await request('/settings/hosts/test',{method:'POST',headers:{'X-CSRF-Token':schema.csrf},body:new URLSearchParams({entry})});const j=await res.json();
      // only what can stop this recipe there: docker for a Harbor run, docker or podman for the standard's container backend (uv is installed when missing)
      const rec=r(),harbor=rec.harness==='harbor',needsEngine=harbor||(C.isStandard(rec)&&rec.backend==='container');
      const engine=harbor?(j.docker?'docker':null):j.engine,engineOk=engine&&j[engine+'_ok'];
      out.innerHTML=!j.ok?'<svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> '+esc(j.error||('HTTP '+res.status)):needsEngine&&!engineOk?'<svg class="ic" aria-hidden="true"><use href="#i-check-circle"/></svg> Connected · <svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> '+esc((engine?engine+' not usable by this user':(harbor?'docker':'docker or podman')+' missing')+': this run needs it'):'<svg class="ic" aria-hidden="true"><use href="#i-check-circle"/></svg> Connected';
      if(st){st.textContent=j.ok?'connected':'unreachable';st.className='nb-state nb-hoststate '+(j.ok?'':'warn');}
      if(j.ok&&C.isStandard(r())&&optionNeeds(r()).host.length)hostReq(entry,'check');   // and what the chosen search needs of it
    }catch(e){out.innerHTML='<svg class="ic" aria-hidden="true"><use href="#i-alert-circle"/></svg> '+esc(e);}
  }
  // The page's events on what these stages draw: true when one is taken (a click's, once its work is done).
  async function click(event) {
    const b=event.target.closest('button');if(!b)return false;const d=b.dataset;
    if(d.benchOpt!==undefined){const rec=r(),o=((C.standardBench(rec)||{}).options||{})[d.benchOpt]||{};rec.bench_options={...(rec.bench_options||{})};if(d.benchVal===o.default)delete rec.bench_options[d.benchOpt];else rec.bench_options[d.benchOpt]=d.benchVal;changed('form');changed('plan');return true;}
    if(d.hostreqCheck!==undefined){hostReq(d.hostreqCheck,'check',d.hostreqName);return true;}
    if(d.hostreqInstall!==undefined){hostReq(d.hostreqInstall,'install',d.hostreqName);return true;}
    if(d.copyCode!==undefined){const t=b.closest('.std-code').querySelector('code').textContent;try{await navigator.clipboard.writeText(t);b.textContent='Copied';}catch{b.textContent='Select it';}setTimeout(()=>{b.textContent='Copy';},1500);return true;}
    // the standard's machines: each a toggle, one at least; several split the run into shards
    if(d.stdWhere){const rec=r(),list=C.whereList(rec),on=list.includes(d.stdWhere),next=on?list.filter(w=>w!==d.stdWhere):[...list,d.stdWhere];if(!next.length)return true;rec.where=next.length>1?next:next[0];}
    // hosts or Boat sandboxes: a sandbox run starts from this machine alone
    else if(d.stdMachines){const rec=r();if(d.stdMachines==='boat'){rec.backend='boat';rec.where='local';delete rec.network;delete rec.network_allow;delete rec.network_hosts;}else if(rec.backend==='boat')rec.backend='local';}
    else if(d.stdBackend){const rec=r();rec.backend=d.stdBackend;if(d.stdBackend!=='container'){delete rec.network;delete rec.network_allow;delete rec.network_hosts;}}   // a tier is a container's
    else if(d.stdNetwork!==undefined){const rec=r();if(d.stdNetwork)rec.network=d.stdNetwork;else delete rec.network;}   // an allowlist's entries stay for when it is chosen again: another tier takes none (recipe.py)
    else if(d.stdAllow){const rec=r(),on=rec.network_allow||[];rec.network_allow=on.includes(d.stdAllow)?on.filter(k=>k!==d.stdAllow):[...on,d.stdAllow];}
    else if(d.stdBoatSize){r().boat_size=d.stdBoatSize;}
    else if(b.id==='nb-test-host'){for(const w of C.whereList(r()))if(w!=='local')await testHost(w);return true;}
    else return false;
    changed('page');
    return true;
  }
  function on(event) {
    if (event.type === 'click') return click(event);
    const el = event.target, d = el.dataset;
    if (event.type === 'input') return d.stdUnsandboxed !== undefined;   // a box's value is no tick: its change sets the recipe
    if (event.type !== 'change') return false;
    if(d.stdUnsandboxed!==undefined){r().unsandboxed=el.checked;changed('plan');}
    // an option at its default is left out: the recipe names only what was changed. A select's value can show or hide
    // the options that apply under it (`when`): the step is drawn again; a typed value is left as it is
    else if(d.benchOptSelect!==undefined){const rec=r(),n=d.benchOptSelect,o=((C.standardBench(rec)||{}).options||{})[n]||{};rec.bench_options={...(rec.bench_options||{})};const v=el.value.trim();if(!v||v===o.default)delete rec.bench_options[n];else rec.bench_options[n]=v;
      if(el.tagName==='SELECT')changed('form');changed('plan');}
    else return false;
    return true;
  }
  // Forget what the machines answered (hostState)
  const reset = () => { for (const k of Object.keys(hostState)) delete hostState[k]; };
  return {where: standardWhere, keepWhere, unitsOf, benchOptions, on, reset};
});
