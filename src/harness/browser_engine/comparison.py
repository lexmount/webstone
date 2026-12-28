"""Link median cells to the observations that contributed to them."""


def trial_filter(labels, names, t):
    def select(key, label, all_label, items):
        options = "".join(
            f'<option value="{value}">{text}</option>' for value, text in items.items()
        )
        return f'<label>{label} <select id="{key}"><option value="">{all_label}</option>{options}</select></label>'

    anchors = "".join(
        f'<span id="{metric}/{method}"></span>' for metric in labels for method in names
    )
    return (
        anchors
        + select("metric", t("Metric"), t("All metrics"), labels)
        + " "
        + select("method", t("Browser"), t("All browsers"), names)
    )


SCRIPT = """
const metric=document.getElementById('metric');
const method=document.getElementById('method');
if(metric && method){
  function applyFilter(){
    const [field,browser]=location.hash.slice(1).split('/');
    metric.value=field||'';
    method.value=browser||'';
    for(const select of [metric,method]) if(select.selectedIndex<0) select.value='';
    document.querySelectorAll('tbody tr').forEach(row=>{
      row.hidden=(metric.value && row.dataset.trial!==metric.value) ||
                 (method.value && row.dataset.method!==method.value);
    });
  }
  for(const select of [metric,method]) select.addEventListener('change',()=>{
    location.hash=metric.value+(method.value?'/'+method.value:'');
  });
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
main td[data-metric] a{color:inherit;text-decoration:underline dotted var(--muted);text-underline-offset:4px}
main td[data-metric] a:hover{color:var(--accent);text-decoration:underline}
main select{font:inherit;background:var(--panel);color:inherit;border:1px solid var(--line);border-radius:6px;padding:6px;max-width:100%}
main span[id]{scroll-margin-top:100px}
main label{display:inline-block;margin:0 10px 8px 0}
main details code{display:block;white-space:normal;overflow-wrap:anywhere;max-width:30ch}
main summary{cursor:pointer}
main [hidden]{display:none!important}
main pre{white-space:pre-wrap;overflow-wrap:anywhere}
@media(max-width:720px){
main{padding:22px 16px}
main th,main td{padding:10px}
}
"""
