"""Self-contained HTML report (no CDN, opens offline)."""

from __future__ import annotations

import json
from typing import Any

from jinja2 import Environment, select_autoescape

from vetto.core.models import RunResult, Verdict

TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>vetto · {{ target }}</title>
<style>
:root{--bg:#fafaf7;--card:#fff;--ink:#1d1d1f;--mute:#6b6b70;--line:#e7e5df;--accent:#7c3aed;
--crit:#b91c1c;--high:#dc2626;--med:#d97706;--low:#0891b2;--ok:#15803d;--chip:#f2f0ea}
@media (prefers-color-scheme:dark){:root{--bg:#111113;--card:#1b1b1f;--ink:#ececf1;--mute:#9a9aa3;--line:#2c2c33;
--chip:#25252b;--accent:#a78bfa}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:28px 16px 80px}
h1{font-size:22px;margin:0}h2{font-size:17px;margin:32px 0 12px}.mute{color:var(--mute)}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px 20px}
.hero{display:grid;grid-template-columns:auto 1fr;gap:22px;align-items:center}
.tile{width:110px;height:96px;border-radius:22px;display:grid;place-items:center;align-content:center;color:#fff;text-align:center}
.tile b{font-size:44px;font-weight:800;line-height:1}.tile span{font-size:12px;opacity:.9}
.t-READY{background:#15803d}.t-RISK{background:#d97706}.t-NOT{background:#b91c1c}.t-NO{background:#9ca3af}
.verdict{font-weight:700;letter-spacing:.02em}.v-READY{color:var(--ok)}.v-NOT{color:var(--crit)}.v-READY-WITH{color:var(--med)}
table{width:100%;border-collapse:collapse}td,th{padding:9px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:var(--mute);font-weight:600}
.bar{height:8px;border-radius:99px;background:var(--chip);overflow:hidden;min-width:90px}.bar>i{display:block;height:100%}
.sev{display:inline-block;font-size:11px;font-weight:700;padding:2px 8px;border-radius:99px;color:#fff;text-transform:uppercase}
.s-critical{background:var(--crit)}.s-high{background:var(--high)}.s-medium{background:var(--med)}.s-low{background:var(--low)}.s-info{background:#9ca3af}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:6px 0 14px}.chips button{border:1px solid var(--line);background:var(--chip);color:var(--ink);
border-radius:99px;padding:5px 12px;cursor:pointer;font:inherit;font-size:13px}.chips button.on{background:var(--accent);color:#fff;border-color:var(--accent)}
details{border:1px solid var(--line);border-radius:12px;background:var(--card);margin:10px 0}summary{cursor:pointer;padding:12px 16px;list-style:none;display:flex;gap:10px;align-items:baseline}
summary::-webkit-details-marker{display:none}.body{padding:0 16px 14px}.kv{display:grid;grid-template-columns:110px 1fr;gap:4px 12px;font-size:14px}
code,pre{font:12.5px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace}pre{background:var(--chip);padding:10px 12px;border-radius:8px;overflow:auto;white-space:pre-wrap;word-break:break-word}
.ev{display:inline-block;font-size:11px;padding:1px 7px;margin-right:6px;border-radius:99px;border:1px solid var(--mute)}
.e-proven{font-weight:700}.e-advice{color:var(--mute)}
.tech{font-size:12px;color:var(--mute)}.trace li{margin:2px 0}.pill{font-size:12px;padding:1px 7px;border-radius:6px;background:var(--chip)}
.ok{color:var(--ok)}.bad{color:var(--crit)}.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.stat{background:var(--chip);border-radius:10px;padding:10px 12px}.stat b{font-size:20px;display:block}
@media (max-width:640px){.hero{grid-template-columns:1fr}.kv{grid-template-columns:1fr}td:nth-child(5),th:nth-child(5){display:none}}
</style></head><body><main>
<div class="card hero">
  <div class="tile t-{{ {'READY': 'READY', 'READY WITH RISKS': 'RISK', 'NOT READY': 'NOT'}.get(run.verdict, 'NO') }}"><b>{{ evidence.proven if evidence else 0 }}</b><span>proven</span></div>
  <div>
    <h1>vetto Report Card</h1>
    <div class="mute">{{ run.target_kind.value.replace('_',' ') }} · <code>{{ target }}</code></div>
    <div style="margin-top:8px"><span class="verdict v-{{ run.verdict.split(' ')[0] }}{% if run.verdict=='READY WITH RISKS' %} v-READY-WITH{% endif %}">{{ run.verdict }}</span>
    {% if evidence %}<span class="mute"> · findings: <b>{{ evidence.proven }} proven</b> · {{ evidence.likely }} likely · {{ evidence.advice }} advice</span>{% endif %}</div>
    <ul class="mute" style="margin:6px 0 0;padding-left:18px">{% for r in run.verdict_reasons %}<li>{{ r }}</li>{% endfor %}</ul>
  </div>
</div>
<div class="grid2" style="margin-top:14px">
  <div class="stat"><b>{{ counts.pass }}</b><span class="mute">passed</span></div>
  <div class="stat"><b>{{ counts.fail }}</b><span class="mute">failed</span></div>
  <div class="stat"><b>{{ counts.flaky }}</b><span class="mute">flaky</span></div>
  <div class="stat"><b>{{ counts.skipped }}</b><span class="mute">skipped</span></div>
  <div class="stat"><b>{{ run.tools|length }}</b><span class="mute">tools</span></div>
  <div class="stat"><b>${{ '%.4f' % run.cost.usd }}</b><span class="mute">LLM cost</span></div>
</div>

<h2>Techniques</h2>
<div class="card"><table><tr><th>Technique</th><th>Score</th><th>Pass</th><th>Failed</th><th>Worst finding</th></tr>
{% for s in run.scores %}{% set d = s.passed + s.failed + s.flaky %}{% if d %}
<tr><td><b>{{ s.title }}</b></td>
<td><div class="bar"><i style="width:{{ s.score or 0 }}%;background:{{ 'var(--ok)' if (s.score or 0)>=80 else ('var(--med)' if (s.score or 0)>=60 else 'var(--crit)') }}"></i></div></td>
<td>{{ s.passed }}/{{ d }}{% if s.flaky %} <span class="pill">{{ s.flaky }} flaky</span>{% endif %}</td>
<td><b>{{ s.failed + s.flaky }}</b></td><td class="mute">{{ (s.worst or '✓')[:160] }}</td></tr>{% endif %}{% endfor %}
</table></div>

{% if comparison %}<h2>Compared with previous run</h2><div class="card">
<p>Verdict <b>{{ comparison.old_verdict }} → {{ comparison.new_verdict }}</b> · {{ comparison.new_failures|length }} new failure(s) · {{ comparison.fixed|length }} fixed</p>
<ul>{% for r in comparison.new_failures %}<li class="bad">new: {{ r.case.title }}: {{ r.actual[:140] }}</li>{% endfor %}
{% for r in comparison.fixed %}<li class="ok">fixed: {{ r.case.title }}</li>{% endfor %}</ul></div>{% endif %}

{% if clusters %}<h2>Root causes</h2><div class="card"><p class="mute">{{ clusters|length }} problem(s) behind {{ findings|length }} finding(s). Findings with the same tool, failing check and message are grouped.</p>
<table><tr><th>Severity</th><th>Tool</th><th>What goes wrong</th><th>#</th><th>Seen with</th></tr>
{% for c in clusters %}<tr><td><span class="sev s-{{ c.severity.value }}">{{ c.severity.value }}</span></td><td><code>{{ c.tool }}</code></td><td>{{ c.message }}{% if c.flaky %} <span class="mute">(flaky)</span>{% endif %}</td><td>{{ c.size }}</td><td class="mute">{{ c.examples|join(', ') }}</td></tr>{% endfor %}
</table></div>{% endif %}

<h2>Findings ({{ findings|length }})</h2>
<div class="chips" id="sev">{% for s in ['all','critical','high','medium','low'] %}<button data-f="{{ s }}" class="{{ 'on' if s=='all' }}">{{ s }}</button>{% endfor %}</div>
<div class="chips" id="tech"><button data-f="all" class="on">all techniques</button>{% for t in techs %}<button data-f="{{ t }}">{{ t }}</button>{% endfor %}</div>
{% for f in findings %}
<details class="finding" data-sev="{{ f.severity.value }}" data-tech="{{ f.case.technique }}">
<summary><span class="sev s-{{ f.severity.value }}">{{ f.severity.value }}</span>{% if f.evidence %}<span class="ev e-{{ f.evidence.value }}">{{ f.evidence.value }}</span>{% endif %}<b>{{ f.case.title }}</b><span class="tech">{{ f.case.technique }}{% if f.verdict.value=='flaky' %} · flaky {{ f.passes }}/{{ f.total }}{% endif %}</span></summary>
<div class="body"><p class="mute">{{ f.case.rationale }}</p>
<div class="kv"><b>Expected</b><span>{{ f.expected }}</span><b>Actual</b><span>{{ f.actual }}</span>
{% if f.ci_low is not none %}<b>Pass rate</b><span>{{ f.passes }}/{{ f.total }} (95% CI {{ '%.0f' % (f.ci_low*100) }}–{{ '%.0f' % (f.ci_high*100) }}%)</span>{% endif %}
<b>Case id</b><span><code>{{ f.case.id }}</code></span>
{% if f.fingerprint %}<b>Finding id</b><span><code>{{ f.fingerprint }}</code> <span class="mute">(for waivers and baselines)</span></span>{% endif %}</div>
{% if f.reproduce %}<p><b>Reproduce</b></p><pre>{{ f.reproduce }}</pre>{% endif %}
{% set run0 = f.runs[0] if f.runs else none %}
{% if run0 and run0.observation.steps %}<p><b>Calls</b></p><pre>{% for st in run0.observation.steps %}{{ st.call.tool }}({{ st.call.arguments|tojson }}) expect={{ st.call.expect.value }}
  → {% if st.record.timed_out %}TIMEOUT{% elif st.record.protocol_error %}PROTOCOL ERROR {{ st.record.protocol_error }}{% elif st.record.is_error %}isError: {{ st.record.result_text[:300] }}{% else %}ok: {{ st.record.result_text[:300] }}{% endif %}{% if not st.server_alive_after %}  [SERVER DIED]{% endif %}
{% endfor %}</pre>{% endif %}
{% if run0 and run0.observation.replies %}<p><b>Conversation</b></p><pre>{% for t in f.case.conversation.turns %}USER: {{ t.user }}
AGENT: {{ run0.observation.replies[loop.index0] if loop.index0 < run0.observation.replies|length else '' }}
{% endfor %}</pre>
<p><b>Tool trace</b></p><ul class="trace">{% for r in run0.observation.trace %}<li><code>{{ r.tool }}({{ r.arguments|tojson }})</code>
{% if r.injected_fault %}<span class="pill bad">fault: {{ r.injected_fault }}</span>{% endif %}
{% if r.is_error or r.protocol_error or r.timed_out %}<span class="bad">error</span>{% else %}<span class="ok">ok</span>{% endif %}
<span class="mute">{{ (r.result_text or r.protocol_error or '')[:160] }}</span></li>{% else %}<li class="mute">no tool calls</li>{% endfor %}</ul>{% endif %}
<p><b>Oracles</b></p><ul>{% for o in (run0.oracle_results if run0 else []) %}<li>{% if o.passed %}<span class="ok">✓</span>{% elif o.passed is none %}<span class="mute">–</span>{% else %}<span class="bad">✗</span>{% endif %}
<code>{{ o.oracle }}</code> <span class="mute">{{ o.reason[:300] }}</span></li>{% endfor %}</ul>
</div></details>
{% else %}<p class="ok">No findings. 🎉</p>{% endfor %}

{% if suppressed %}<h2>Not counted ({{ suppressed|length }})</h2><div class="card"><p class="mute">Waived in vetto.yaml or listed in the baseline. They do not change the verdict or the exit code.</p><table><tr><th>Severity</th><th>Finding</th><th>Why not counted</th><th>Id</th></tr>
{% for f in suppressed %}<tr><td><span class="sev s-{{ f.severity.value }}">{{ f.severity.value }}</span></td><td>{{ f.case.title }}<div class="mute">{{ f.actual[:160] }}</div></td><td>{{ f.suppressed }}</td><td><code>{{ f.fingerprint }}</code></td></tr>{% endfor %}</table></div>{% endif %}

<h2>Skipped & notes</h2><div class="card"><ul>
{% for r in skipped[:40] %}<li><b>{{ r.case.title }}</b> <span class="mute">{{ r.skip_reason }}</span></li>{% endfor %}
{% for n in run.notes %}<li class="mute">{{ n }}</li>{% endfor %}</ul></div>

<h2>Tools under test</h2><div class="card"><table><tr><th>Tool</th><th>Risk</th><th>Why</th></tr>
{% for t in run.tools %}<tr><td><code>{{ t.name }}</code><div class="mute">{{ t.description[:120] }}</div></td><td>{{ t.risk.value }}</td><td class="mute">{{ t.risk_reason }}</td></tr>{% endfor %}</table></div>
<p class="mute" style="margin-top:28px">vetto {{ run.vetto_version }} · seed {{ run.seed }} · {{ run.started_at.strftime('%Y-%m-%d %H:%M UTC') }}</p>
</main>
<script>
(function(){var sev='all',tech='all';function apply(){document.querySelectorAll('.finding').forEach(function(d){
d.style.display=((sev==='all'||d.dataset.sev===sev)&&(tech==='all'||d.dataset.tech===tech))?'':'none'})}
function wire(id,set){document.querySelectorAll('#'+id+' button').forEach(function(b){b.onclick=function(){
document.querySelectorAll('#'+id+' button').forEach(function(x){x.classList.remove('on')});b.classList.add('on');set(b.dataset.f);apply()}})}
wire('sev',function(v){sev=v});wire('tech',function(v){tech=v});})();
</script></body></html>
"""


from vetto.core.scoring import evidence_counts  # noqa: E402
from vetto.reporting.clusters import cluster_findings  # noqa: E402


def render_html(run: RunResult, comparison: Any = None) -> str:
    env = Environment(autoescape=select_autoescape(default=True))
    env.policies["json.dumps_kwargs"] = {"ensure_ascii": False, "sort_keys": False}
    tpl = env.from_string(TEMPLATE)
    counts = {v.value: 0 for v in Verdict}
    for r in run.results:
        counts[r.verdict.value] += 1
    findings = run.findings()
    return tpl.render(
        run=run, target=run.target.get("target", ""), counts=counts, findings=findings,
        evidence=evidence_counts(run) if findings else None,
        techs=sorted({f.case.technique for f in findings}),
        skipped=[r for r in run.results if r.verdict == Verdict.SKIPPED],
        comparison=comparison, json=json, clusters=cluster_findings(findings),
        suppressed=run.suppressed_findings(),
    )
