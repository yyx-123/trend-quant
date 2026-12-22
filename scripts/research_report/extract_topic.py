"""Extract a normalized report draft from Research SQLite (read-only)."""
from __future__ import annotations
import argparse, json, sqlite3, subprocess
from datetime import datetime, timezone
from pathlib import Path
from core.paths import research_db_path, default_db_path

def ro(path):
    db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True); db.row_factory=sqlite3.Row; return db

def main():
    p=argparse.ArgumentParser(); p.add_argument('--topic',required=True); p.add_argument('--out',required=True); a=p.parse_args()
    db=ro(research_db_path())
    topic_row=db.execute('select * from research_topics where id=?',(a.topic,)).fetchone()
    if topic_row is None: raise SystemExit(f'topic not found: {a.topic}')
    topic=dict(topic_row); experiments=[]; windows=[]; warnings=set()
    rows=db.execute('select * from research_experiments where topic_id=? order by id',(a.topic,)).fetchall()
    for row in rows:
        exp=dict(row); spec=json.loads(exp.get('spec_json') or '{}')
        if spec.get('window'): windows.append(spec['window'])
        verdict=db.execute('select * from research_verdicts where experiment_id=? order by (supersedes is not null),id desc limit 1',(exp['id'],)).fetchone()
        evidence=json.loads(verdict['evidence_json']) if verdict else {}
        report=json.loads(verdict['report_json']) if verdict else {}
        vw=json.loads(verdict['warnings_json']) if verdict else []
        warnings.update(vw)
        runs=[r[0] for r in db.execute('select engine_run_id from research_runs where experiment_id=? and engine_run_id is not null',(exp['id'],))]
        trade_chain=[]
        for run_id in runs:
            trade_chain.extend(dict(r) for r in db.execute("""select f.run_id,f.order_id,f.symbol,f.fill_date,f.fill_price,f.quantity,
                o.side,o.reason,o.module_ref from engine_fills f join engine_orders o
                on o.run_id=f.run_id and o.order_id=f.order_id where f.run_id=? order by f.id""",(run_id,)))
        experiments.append({'id':exp['id'],'title':exp['title'],'evaluation_module':exp['evaluation_module'],'status':exp['status'],'verdict':verdict['final_verdict'] if verdict else None,'error':exp.get('error'),'spec':spec,'run_ids':runs,'evidence':evidence,'human_readable_chain':report.get('human_readable_chain',''),'trade_chain':trade_chain,'zero_trades':bool(runs) and not trade_chain,'zero_trade_explanation':report.get('zero_trade_explanation',''),'walk_forward_stitched':spec.get('window_mode')=='walk_forward','stitched_trade_explanation':report.get('stitched_trade_explanation',''),'warnings':vw,'engineering_only':False,'holdout_touched':bool(exp.get('holdout_touched'))})
    try:
        code_version=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    except Exception: code_version='unknown'
    market=ro(default_db_path()); data_as_of=market.execute('select max(time) from market_data_qfq').fetchone()[0]; market.close(); db.close()
    conclusion=str(topic.get('conclusion') or '')
    headline=conclusion.splitlines()[0] if conclusion else 'TODO: 用一句话写清主结论、显著性与边界'
    if windows:
        time_range=f'{min(w[0] for w in windows)} 至 {max(w[1] for w in windows)}'
    else: time_range='TODO: 填写实际样本窗口'
    data={'schema_version':'1.0','report_contract_version':'1.1','topic':{'id':topic['id'],'title':topic['title'],'question':topic['question'],'status':topic['status'],'grade':topic.get('conclusion_grade'),'concluded_at':topic.get('concluded_at')},
      'source':{'research_db':str(research_db_path()),'market_db':str(default_db_path()),'market_data_as_of':data_as_of,'code_version':code_version,'extracted_at':datetime.now(timezone.utc).isoformat()},
      'holdout_touched':any(e.get('holdout_touched') for e in experiments),
      'coverage':{'universe':'TODO: 根据 spec、gateway_audit 与年度数据覆盖填写','time_range':time_range,'notes':sorted(warnings),'by_year':[]},
      'summary':{'headline':headline,'supported':[],'not_supported':[],'boundaries':[]},
      'experiments':experiments,'figures':[],'custom_sections':[],'next_actions':[],'limitations':sorted(warnings)}
    out=Path(a.out); out.parent.mkdir(parents=True,exist_ok=True); out.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'ok':True,'out':str(out),'experiments':len(experiments),'next':'填写 coverage/summary/next_actions，必要时增加 figures/custom_sections，再运行 render_report.py'},ensure_ascii=False))

if __name__=='__main__': main()
