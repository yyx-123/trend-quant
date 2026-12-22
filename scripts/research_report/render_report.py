"""Render the common research-report skeleton and module-specific evidence blocks."""
from __future__ import annotations
import argparse, copy, html, json
from pathlib import Path
from validate_report_data import compute_hash, validate_report_data

def esc(x): return html.escape(str(x),quote=True)
def fmt(x):
    if x is None: return '—'
    if isinstance(x,float): return f'{x:.4g}'
    return str(x)
def pct(x): return '—' if x is None else f'{float(x)*100:.2f}%'
def table_html(headers,rows,sortable=False):
    cls=' class="sortable"' if sortable else ''
    head=''.join(f'<th{cls}>{esc(h)}</th>' for h in headers)
    body=''.join('<tr>'+''.join(f'<td>{esc(v)}</td>' for v in row)+'</tr>' for row in rows)
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'
def table_md(headers,rows):
    return '\n'.join(['| '+' | '.join(map(str,headers))+' |','|'+ '|'.join(['---']*len(headers))+'|']+['| '+' | '.join(str(v).replace('|','&#124;') for v in row)+' |' for row in rows])
def compact_evidence(ev):
    keep=('experiment_summary','base_summary','deltas_vs_base','stats','regime_split','per_horizon','noise_band','clustering','p_value','primary_horizon','walk_forward','quantiles','buckets','baseline','unfilled_by_reason','fee_total','trades','window_mode','degenerate_legs')
    out={k:ev.get(k) for k in keep if k in ev}
    if isinstance(out.get('stats'),dict): out['stats']={k:v for k,v in out['stats'].items() if k in ('attempt_index','paired','dsr_gate_binding','psr')}
    return out
def metric_row(exp):
    ev=exp.get('evidence') or {}; m=ev.get('experiment_summary') or {}; d=ev.get('deltas_vs_base') or {}; paired=(ev.get('stats') or {}).get('paired') or {}
    if m: return [exp['id'],exp['evaluation_module'],pct(m.get('annual_return')),fmt(m.get('sharpe')),pct(m.get('max_drawdown')),fmt(m.get('turnover')),fmt(d.get('delta_sharpe')),fmt(paired.get('t_stat')),exp.get('verdict') or '—']
    ph=ev.get('per_horizon') or {}; primary=ev.get('primary_horizon'); row=ph.get(str(primary),ph.get(primary,{})) if isinstance(ph,dict) else {}
    effect=(row or {}).get('excess',(row or {}).get('delta_mean'))
    if effect is None: effect=ev.get('q_spread')
    return [exp['id'],exp['evaluation_module'],'—','—','—','—',fmt(effect),fmt((row or {}).get('t_stat')),exp.get('verdict') or '—']

CSS=""":root{--bg:#f5f7fb;--card:#fff;--ink:#172033;--muted:#64748b;--line:#e2e8f0;--blue:#2563eb}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:'Microsoft YaHei',system-ui,sans-serif;line-height:1.65}.wrap{max-width:1380px;margin:auto;padding:28px}.hero{background:#172033;color:white;padding:38px 0}.hero .wrap{padding-top:0;padding-bottom:0}.hero h1{margin:6px 0 10px}.chips{display:flex;gap:8px;flex-wrap:wrap}.chip{padding:4px 10px;border:1px solid #ffffff55;border-radius:999px;font-size:12px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px}.card,section{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;margin:18px 0}.card h3{margin:0 0 8px}.muted{color:var(--muted);font-size:13px}.callout{border-left:5px solid var(--blue);background:#eff6ff}.table-wrap{overflow:auto}table{border-collapse:collapse;width:100%;font-size:13px}th,td{padding:9px 11px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}th{background:#f1f5f9}.sortable{cursor:pointer}.sortable:hover{color:var(--blue)}details{margin:12px 0;border:1px solid var(--line);border-radius:10px;padding:10px 14px}summary{cursor:pointer;font-weight:700}pre{white-space:pre-wrap;word-break:break-word;background:#0f172a;color:#e2e8f0;padding:14px;border-radius:10px;max-height:520px;overflow:auto}img{max-width:100%;cursor:zoom-in}.lightbox{display:none;position:fixed;inset:0;background:#0f172aeF;z-index:99;padding:45px;align-items:center;justify-content:center}.lightbox.open{display:flex}.lightbox img{max-width:96%;max-height:92%;background:white}.lightbox button{position:absolute;right:20px;top:15px;font-size:28px}.next-actions td:nth-child(n+3){min-width:230px}@media print{body{background:white}.wrap{max-width:none}.lightbox{display:none}}"""
JS="""document.querySelectorAll('.sortable').forEach(th=>th.addEventListener('click',()=>{const col=[...th.parentNode.children].indexOf(th),tb=th.closest('table').tBodies[0],rows=[...tb.rows],asc=th.dataset.asc!=='1';th.dataset.asc=asc?'1':'0';rows.sort((a,b)=>{const x=a.cells[col].textContent,y=b.cells[col].textContent,nx=parseFloat(x),ny=parseFloat(y);return (Number.isFinite(nx)&&Number.isFinite(ny)?nx-ny:x.localeCompare(y))*(asc?1:-1)});rows.forEach(r=>tb.appendChild(r))}));const lb=document.getElementById('lightbox'),im=document.getElementById('lightbox-img');document.querySelectorAll('figure img').forEach(x=>x.addEventListener('click',()=>{im.src=x.src;lb.classList.add('open')}));lb.addEventListener('click',()=>lb.classList.remove('open'));document.addEventListener('keydown',e=>{if(e.key==='Escape')lb.classList.remove('open')});"""

def render(data:dict,outdir:Path,draft=False):
    outdir.mkdir(parents=True,exist_ok=True)
    payload=copy.deepcopy(data); payload.pop('data_hash',None); payload['data_hash']=compute_hash(payload)
    errors=validate_report_data(payload,outdir,not draft)
    if errors: raise ValueError('; '.join(errors))
    topic=payload['topic']; summary=payload['summary']; coverage=payload['coverage']; experiments=payload['experiments']; source=payload['source']
    metrics=[metric_row(e) for e in experiments if e.get('status')=='verdicted']
    metric_headers=['实验','评估模块','年化','Sharpe','MDD','换手','Δ/超额','配对t','判定']
    exp_rows=[[e['id'],e['title'],e['evaluation_module'],e['status'],e.get('verdict') or '—',e.get('error') or '—'] for e in experiments]
    action_rows=[[a['priority'],a['title'],a.get('why',''),a['action'],a['acceptance']] for a in payload.get('next_actions',[])]
    action_headers=['优先级','方向','为什么','具体动作','通过标准']
    H=[]; M=[]
    H.append('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+esc(topic['title'])+'</title><style>'+CSS+'</style></head><body>')
    H.append(f'<header class="hero"><div class="wrap"><div>{esc(topic["id"])} · RESEARCH REPORT</div><h1>{esc(topic["title"])}</h1><p>{esc(topic["question"])}</p><div class="chips"><span class="chip">{esc(topic["status"])}</span><span class="chip">{esc(topic.get("grade") or "未关题")}</span><span class="chip">{len(experiments)} 个实验</span><span class="chip">{esc(coverage.get("time_range",""))}</span></div></div></header><main class="wrap">')
    M += [f'# {topic["id"]} {topic["title"]}','',f'> **核心结论：** {summary.get("headline","草稿")}','',f'**问题：** {topic["question"]}','',f'**状态：** {topic["status"]} · **等级：** {topic.get("grade") or "未关题"} · **实验数：** {len(experiments)}','']
    H.append('<section class="callout"><h2>核心结论</h2><p><b>'+esc(summary.get('headline','草稿'))+'</b></p><div class="grid">')
    for key,title in [('supported','有证据支持'),('not_supported','未获支持'),('boundaries','结论边界')]:
        items=summary.get(key) or ['未填写']
        H.append('<div><h3>'+title+'</h3><ul>'+''.join('<li>'+esc(x)+'</li>' for x in items)+'</ul></div>')
        M += ['',f'### {title}']+[f'- {x}' for x in items]
    H.append('</div></section>')
    cov_rows=[['时间范围',coverage.get('time_range','')],['标的范围',coverage.get('universe','')],['行情数据截止',source.get('market_data_as_of','')],['代码版本',source.get('code_version','')]]
    H.append('<section><h2>研究范围与数据</h2>'+table_html(['项目','范围'],cov_rows)+'</section>')
    M += ['','## 研究范围与数据','',table_md(['项目','范围'],cov_rows),'']
    if coverage.get('by_year'):
        rows=[[r.get('period',r.get('year','')),r.get('symbols',r.get('count',''))] for r in coverage['by_year']]
        H.append('<section><h3>分时段覆盖</h3>'+table_html(['时段','标的数'],rows,True)+'</section>'); M += ['',table_md(['时段','标的数'],rows),'']
    H.append('<section><h2>核心指标</h2>'+table_html(metric_headers,metrics,True)+'</section>')
    M += ['','## 核心指标','',table_md(metric_headers,metrics),'']
    H.append('<section><h2>实验清单与血缘</h2>'+table_html(['实验','标题','模块','状态','判定','错误/取消原因'],exp_rows,True)+'</section>')
    M += ['','## 实验清单与血缘','',table_md(['实验','标题','模块','状态','判定','错误/取消原因'],exp_rows),'']
    for exp in experiments:
        H.append(f'<details><summary>{esc(exp["id"])} · {esc(exp["title"])} · {esc(exp["evaluation_module"])}</summary>')
        M += ['',f'<details><summary><b>{exp["id"]} · {exp["title"]}</b></summary>','']
        spec=exp.get('spec') or {}; diff=spec.get('diff') or []
        if diff:
            rows=[[d.get('slot',''),d.get('to',d.get('module','')),json.dumps(d.get('params') or {},ensure_ascii=False)] for d in diff]
            H.append('<h3>七槽/spec</h3>'+table_html(['槽位','模块','参数'],rows)); M += ['',table_md(['槽位','模块','参数'],rows),'']
        wf=(exp.get('evidence') or {}).get('walk_forward') or {}; folds=wf.get('folds') or []
        if folds:
            keys=sorted({k for f in folds for k in f}); rows=[[fmt(f.get(k)) for k in keys] for f in folds]
            H.append('<h3>Walk-forward 逐折证据</h3>'+table_html(keys,rows,True)); M += ['','### Walk-forward 逐折证据',table_md(keys,rows),'']
        evidence=json.dumps(compact_evidence(exp.get('evidence') or {}),ensure_ascii=False,indent=2)
        if len(evidence)>12000: evidence=evidence[:12000]+'\n…证据过长已截断，完整值见 Research SQLite。'
        run_ids=', '.join(exp.get('run_ids') or []) or '无 engine run'
        H.append('<p class="muted">run_id: '+esc(run_ids)+'</p><pre>'+esc(evidence)+'</pre></details>')
        M += ['',f'**run_id：** {run_ids}','','```json',evidence,'```','','</details>']
    if payload.get('figures'):
        H.append('<section><h2>图表</h2><div class="grid">'); M += ['','## 图表','']
        for fig in payload['figures']:
            H.append(f'<figure><img src="{esc(fig["path"])}" alt="{esc(fig.get("title","图表"))}"><figcaption>{esc(fig.get("caption",fig.get("title","")))}</figcaption></figure>')
            M += [f'![{fig.get("title","图表")}]({fig["path"]})','',fig.get('caption',''),'']
        H.append('</div></section>')
    for sec in payload.get('custom_sections',[]):
        title=sec.get('title','扩展分析'); H.append('<section><h2>'+esc(title)+'</h2>'); M += ['','## '+title,'']
        if sec.get('kind')=='table':
            H.append(table_html(sec.get('columns',[]),sec.get('rows',[]),True)); M += [table_md(sec.get('columns',[]),sec.get('rows',[])),'']
        elif sec.get('kind')=='figure':
            H.append(f'<figure><img src="{esc(sec["path"])}"><figcaption>{esc(sec.get("caption",""))}</figcaption></figure>'); M += [f'![{title}]({sec["path"]})','']
        H.append('</section>')
    H.append('<section><h2>下一步路线</h2>'+table_html(action_headers,action_rows,True)+'</section>')
    M += ['','## 下一步路线','',table_md(action_headers,action_rows),'']
    limitations=payload.get('limitations') or coverage.get('notes') or []
    H.append('<section><h2>限制与不得外推</h2><ul>'+''.join('<li>'+esc(x)+'</li>' for x in limitations)+'</ul></section>')
    M += ['','## 限制与不得外推']+[f'- {x}' for x in limitations]
    H.append('<section><p class="muted">Research DB: '+esc(source.get('research_db',''))+'<br>数据哈希: '+esc(payload['data_hash'])+' · HTML/Markdown 同源</p></section><div class="lightbox" id="lightbox"><button>×</button><img id="lightbox-img"></div></main><script>'+JS+'</script></body></html>')
    M += ['','---',f'**同源数据哈希：** `{payload["data_hash"]}`','',f'**Research DB：** `{source.get("research_db","")}`','']
    (outdir/'REPORT.html').write_text('\n'.join(H),encoding='utf-8')
    (outdir/'REPORT.md').write_text('\n'.join(M),encoding='utf-8')
    (outdir/'report_data.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
    return payload['data_hash']

def main():
    p=argparse.ArgumentParser(); p.add_argument('--input',required=True); p.add_argument('--outdir',required=True); p.add_argument('--draft',action='store_true'); a=p.parse_args()
    data=json.loads(Path(a.input).read_text(encoding='utf-8')); h=render(data,Path(a.outdir),a.draft)
    print(json.dumps({'ok':True,'outdir':a.outdir,'data_hash':h},ensure_ascii=False))

if __name__=='__main__': main()
