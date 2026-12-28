"""Explore raw observations alongside the median, using a common scale per metric."""

from html import escape

from harness.results.export import distribution


def comparisons(adapter, names, samples, t, prefix):
    controls, panels = [], []
    for index, (metric, (title, _, n)) in enumerate(adapter.METRICS.items()):
        unit, scale, note = adapter.DISPLAY[metric]
        label = t(title)
        controls.append(
            f'<button type="button" aria-pressed="{str(index == 0).lower()}" '
            f'aria-controls="plot-{metric}">{label}</button>'
        )
        series = {key: [v * scale for v in samples[key, metric]] for key in names}
        peak = max(max(values) for values in series.values())
        rows = []
        for key, values in series.items():
            stats = distribution(values)
            median = stats["p50"]
            detail = (
                " · ".join(f"{v:,.1f}" for v in values)
                if n <= 3
                else (
                    f"{t('Range')} {min(values):,.1f}–{max(values):,.1f} · P95 {stats['p95']:,.1f}"
                )
            )
            markers = "".join(
                f'<i title="{t("Round")} {i} · {v:,.1f} {unit}" style="left:{100 * v / peak:.4f}%"></i>'
                for i, v in enumerate(values, 1)
            )
            rows.append(
                f'<div class="observation"><b>{names[key]}</b>'
                f'<div class="track"><span style="width:{100 * median / peak:.4f}%"></span>{markers}</div>'
                f"<strong>{median:,.1f} {unit}</strong>"
                f"<small>{detail} {unit}</small></div>"
            )
        panels.append(
            f'<section id="plot-{metric}" class="plot" {"" if index == 0 else "hidden"}>'
            f"<p>{t(note)}</p>{''.join(rows)}"
            f'<a href="{prefix}trials.html#{metric}">{t("View observations")} · {label} ↗</a></section>'
        )
    return (
        f"<h2>{t('How much did the runs vary?')}</h2>"
        f"<p>{t('Bars start at zero and show the median. Dots mark individual observations. The scale is shared across browsers for each metric.')}</p>"
        f'<div class="choices" role="group" aria-label="{t("Metric")}">{"".join(controls)}</div>'
        + "".join(panels)
    )


def trial_filter(labels, t):
    options = "".join(
        f'<option id="{escape(key)}" value="{escape(key)}">{label}</option>'
        for key, label in labels.items()
    )
    return f'<label>{t("Metric")} <select id="filter"><option value="">{t("All metrics")}</option>{options}</select></label>'


SCRIPT = """
document.querySelectorAll('.choices button').forEach(button=>button.addEventListener('click',()=>{
  for(const sibling of button.parentElement.children){
    const selected=sibling===button;
    sibling.setAttribute('aria-pressed',String(selected));
    document.getElementById(sibling.getAttribute('aria-controls')).hidden=!selected;
  }
}));
const filter=document.getElementById('filter');
if(filter){
  function applyFilter(){
    const key=location.hash.slice(1);
    filter.value=Array.from(filter.options).some(o=>o.value===key)?key:'';
    document.querySelectorAll('tbody tr').forEach(row=>row.hidden=!!filter.value&&row.dataset.trial!==filter.value);
  }
  filter.addEventListener('change',()=>{location.hash=filter.value});
  window.addEventListener('hashchange',applyFilter);
  applyFilter();
}
"""

STYLE = """
main{max-width:1160px;padding:32px 24px 60px}
main h1{font-size:clamp(28px,3vw,40px);margin:9px 0 15px;letter-spacing:-.035em}
main h2{font-size:24px;margin:28px 0 8px}
main p{margin:10px 0 15px;max-width:78em}
main small{color:var(--muted)}
main .intro{font-size:clamp(17px,1.5vw,20px);line-height:1.6;max-width:none;text-wrap:pretty}
main .reading{border-left:3px solid var(--accent);background:var(--accent-soft);padding:12px 18px;margin:18px 0 30px}
main .scroll{border-radius:10px;border:1px solid var(--line);background:var(--panel);overflow:auto}
main .scroll table{table-layout:auto;width:max-content;min-width:100%;margin:0;font-size:14px}
main th,main td{padding:12px 14px;white-space:nowrap;text-align:right}
main th:first-child,main td:first-child{text-align:left}
main td:first-child{white-space:normal;max-width:180px;overflow-wrap:anywhere}
main tr:last-child td{border-bottom:0}
main td small{display:block;font-size:12px}
main td[data-metric]{font-weight:650}
main td[data-metric] i{display:block;height:4px;background:var(--line);border-radius:4px;margin-top:6px;overflow:hidden}
main td[data-metric] i b{display:block;height:100%;background:var(--accent)}
main td.win i b{background:var(--good)}
main .choices{display:flex;flex-wrap:wrap;gap:6px}
main .choices button,main select{border:1px solid var(--line);border-radius:7px;background:var(--panel);padding:7px 11px;font:inherit;color:var(--ink);cursor:pointer}
main .choices button[aria-pressed=true]{background:var(--accent);color:var(--panel);border-color:var(--accent)}
main .plot{margin:12px 0 22px;padding:18px 22px;background:var(--panel);border:1px solid var(--line);border-radius:10px}
main [hidden]{display:none!important}
main .plot p{margin-top:0}
.observation{display:grid;align-items:center;grid-template-columns:165px 1fr 128px;gap:2px 20px;padding:12px 0;border-top:1px solid var(--line);font-variant-numeric:tabular-nums}
.observation strong{text-align:right}
.observation small{grid-column:2/-1}
.observation .track{height:10px;position:relative;background:var(--panel2);border-radius:2px}
.observation .track span{background:var(--accent);display:block;height:100%;opacity:.55}
.observation .track i{position:absolute;top:50%;transform:translate(-50%,-50%);width:9px;height:9px;border:1px solid var(--panel);background:var(--ink);border-radius:50%}
main pre{white-space:pre-wrap;overflow-wrap:anywhere}
@media(max-width:720px){
main{padding:22px 16px}main .plot{padding:14px}
.observation{grid-template-columns:1fr auto;gap:8px}
.observation .track{grid-column:1/-1;grid-row:2}
.observation small{grid-column:1/-1}
main .choices button{font-size:13px}
main th,main td{padding:10px}
}
"""
