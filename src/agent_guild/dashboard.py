"""Self-contained live Web Dashboard for Agent Guild (zero external assets)."""

from __future__ import annotations

DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Agent Guild · Multi-Agent Co-Evolution Console</title>
<style>
  :root {
    --bg: #0b1020; --panel: #131a2e; --border: #25304d; --text: #e6ecf8;
    --muted: #93a3c6; --accent: #5b9bff; --green: #3ddc97; --amber: #f7b955; --red: #ff6b7a;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); }
  header { padding: 18px 24px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: center; }
  header h1 { margin: 0; font-size: 18px; letter-spacing: .3px; }
  header .sub { color: var(--muted); font-size: 13px; }
  main { max-width: 1200px; margin: 0 auto; padding: 20px; display: grid; gap: 18px; }
  .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; }
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); gap: 18px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
  .card h2 { margin: 0 0 12px; font-size: 15px; color: #c7d6f5; display: flex; justify-content: space-between; align-items: center; }
  .metric { font-size: 26px; font-weight: 700; margin-top: 6px; }
  .label { font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: .6px; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }
  .ok { background: rgba(61,220,151,.15); color: var(--green); }
  .warn { background: rgba(247,185,85,.15); color: var(--amber); }
  .bad { background: rgba(255,107,122,.15); color: var(--red); }
  .info { background: rgba(91,155,255,.15); color: var(--accent); }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 8px 6px; border-bottom: 1px solid var(--border); vertical-align: top; }
  th { color: var(--muted); font-weight: 600; font-size: 12px; }
  input, textarea, button { font-family: inherit; font-size: 13px; border-radius: 7px; border: 1px solid var(--border); }
  input, textarea { width: 100%; background: #0e1426; color: var(--text); padding: 8px 10px; margin-bottom: 8px; }
  button { background: var(--accent); color: #071124; font-weight: 600; padding: 8px 14px; cursor: pointer; border: none; }
  button.secondary { background: #223052; color: var(--text); }
  .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
</style>
</head>
<body>
<header>
  <div>
    <h1 id="guild-title">Agent Guild</h1>
    <div class="sub">Standalone Multi-Agent Co-Evolution Console · Loopback Local Control Plane</div>
  </div>
  <div class="row">
    <button class="secondary" onclick="runDream()">Run Nightly Dream</button>
    <button onclick="refresh()">Refresh</button>
  </div>
</header>
<main>
  <section class="grid-4" id="metrics"></section>

  <section class="grid-2">
    <div class="card">
      <h2>Active Guild Roles <span class="badge info" id="pipeline-badge"></span></h2>
      <table>
        <thead><tr><th>Role</th><th>Capability</th><th>Backend / Model</th><th>Mode</th></tr></thead>
        <tbody id="roles-body"></tbody>
      </table>
    </div>
    <div class="card">
      <h2>Dispatch Ticket (Local Inbox)</h2>
      <input id="t-title" placeholder="Short ticket title (e.g. Add rate limiter)" />
      <textarea id="t-req" rows="3" placeholder="Full requirement and acceptance criteria..."></textarea>
      <div class="row">
        <label style="font-size:12px;color:var(--muted)"><input type="checkbox" id="t-defect" style="width:auto;margin:0 6px 0 0" />Simulate round-1 defect (mock demo)</label>
        <button onclick="dispatchTicket()">Dispatch & Run</button>
      </div>
      <div id="dispatch-msg" class="sub" style="margin-top:8px"></div>
    </div>
  </section>

  <section class="card">
    <h2>Recent Tickets</h2>
    <table>
      <thead><tr><th>ID</th><th>Title</th><th>Status</th><th>Round</th><th>Score</th><th>Summary</th></tr></thead>
      <tbody id="tickets-body"></tbody>
    </table>
  </section>

  <section class="card">
    <h2>Permanent-ID Gap Ledger <span id="gate-badge" class="badge ok"></span></h2>
    <table>
      <thead><tr><th>ID</th><th>Severity</th><th>Status</th><th>Title</th><th>Source</th><th>Action</th></tr></thead>
      <tbody id="gaps-body"></tbody>
    </table>
  </section>
</main>
<script>
const api = async (path, opts={}) => {
  const res = await fetch(path, { headers: {'Content-Type':'application/json', ...(opts.headers||{})}, ...opts });
  return res.json();
};
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const statusBadge = st => {
  if (st === 'passed' || st === 'resolved') return 'ok';
  if (st === 'reworking' || st === 'reviewing' || st === 'running' || st === 'P2') return 'warn';
  if (st === 'P0' || st === 'P1' || st === 'failed' || st === 'needs_human' || st === 'stopped_no_improvement') return 'bad';
  return 'info';
};
async function refresh() {
  const data = await api('/api/overview');
  document.getElementById('guild-title').textContent = `Agent Guild · ${data.guild.name}`;
  document.getElementById('pipeline-badge').textContent = (data.guild.pipeline || []).join(' → ');
  const st = data.scores_7d || {};
  const m = data.memory || {};
  document.getElementById('metrics').innerHTML = `
    <div class="card"><div class="label">Roles Enabled</div><div class="metric">${data.roles.filter(r=>r.enabled).length} / ${data.roles.length}</div></div>
    <div class="card"><div class="label">Tickets</div><div class="metric">${data.tickets.length}</div></div>
    <div class="card"><div class="label">7d Avg Score</div><div class="metric">${st.avg_score ?? '—'}</div></div>
    <div class="card"><div class="label">Memory Bounds</div><div class="metric">${m.memory_lines}/${m.memory_max_lines} L · ${m.playbook_rules}/${m.playbook_max_rules} R</div></div>
  `;
  document.getElementById('roles-body').innerHTML = data.roles.map(r => `
    <tr>
      <td><b>${esc(r.name)}</b><div class="sub">${esc(r.title)}</div></td>
      <td><span class="badge info">${esc(r.capability)}</span></td>
      <td class="mono">${esc(r.backend.kind)} / ${esc(r.backend.model)}</td>
      <td>${r.readonly ? '<span class="badge warn">read-only</span>' : (r.can_merge ? '<span class="badge ok">can-merge</span>' : 'standard')}</td>
    </tr>
  `).join('');
  document.getElementById('tickets-body').innerHTML = data.tickets.map(t => `
    <tr>
      <td class="mono">${esc(t.id)}</td>
      <td>${esc(t.title)}</td>
      <td><span class="badge ${statusBadge(t.status)}">${esc(t.status)}</span></td>
      <td>${t.current_round}</td>
      <td>${t.latest_score ?? '—'}</td>
      <td>${esc((t.latest_summary || '').slice(0, 140))}</td>
    </tr>
  `).join('') || '<tr><td colspan="6" class="sub">No tickets yet.</td></tr>';
  const gate = data.gap_gate || {};
  const gb = document.getElementById('gate-badge');
  gb.className = 'badge ' + (gate.pass ? 'ok' : 'bad');
  gb.textContent = gate.pass ? 'GATE PASS (0 P0/P1)' : `GATE BLOCKED (${gate.reason})`;
  document.getElementById('gaps-body').innerHTML = data.gaps.map(g => `
    <tr>
      <td class="mono">${esc(g.id)}</td>
      <td><span class="badge ${statusBadge(g.severity)}">${esc(g.severity)}</span></td>
      <td><span class="badge ${statusBadge(g.status)}">${esc(g.status)}</span></td>
      <td>${esc(g.title)}</td>
      <td>${esc(g.source)}</td>
      <td>${g.status === 'open' ? `<button class="secondary" onclick="resolveGap('${esc(g.id)}')">Resolve</button>` : '—'}</td>
    </tr>
  `).join('') || '<tr><td colspan="6" class="sub">No gaps recorded.</td></tr>';
}
async function dispatchTicket() {
  const title = document.getElementById('t-title').value.trim();
  const request = document.getElementById('t-req').value.trim();
  const simulate_defect_round1 = document.getElementById('t-defect').checked;
  if (!title || !request) { document.getElementById('dispatch-msg').textContent = 'Title and request are required.'; return; }
  document.getElementById('dispatch-msg').textContent = 'Running pipeline...';
  const res = await api('/api/tickets', {
    method: 'POST',
    body: JSON.stringify({ title, request, run_now: true, runtime_context: { simulate_defect_round1 } }),
  });
  document.getElementById('dispatch-msg').textContent = res.ok
    ? `Done: ${res.ticket.id} -> ${res.status} (score ${res.ticket.latest_score ?? 'n/a'})`
    : `Finished: ${res.status || res.error}`;
  refresh();
}
async function resolveGap(id) {
  await api(`/api/gaps/${id}/resolve`, { method: 'POST', body: JSON.stringify({ actor: 'human', note: 'Resolved via dashboard' }) });
  refresh();
}
async function runDream() {
  const res = await api('/api/dream', { method: 'POST', body: '{}' });
  alert(res.summary || 'Dream cycle finished');
  refresh();
}
refresh();
</script>
</body>
</html>
"""
