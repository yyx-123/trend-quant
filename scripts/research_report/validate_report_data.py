"""Validate normalized research-report data without third-party dependencies."""
from __future__ import annotations
import copy, hashlib, json
from pathlib import Path

ALLOWED_MODULES={'event_study@1','bucket_analysis@1','distribution@1','portfolio_backtest@1','head_to_head@1'}

def compute_hash(data:dict)->str:
    payload=copy.deepcopy(data); payload.pop('data_hash',None)
    raw=json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]

def validate_report_data(data:dict,base_dir:str|Path|None=None,require_final:bool=True)->list[str]:
    errors=[]
    if data.get('schema_version')!='1.0': errors.append('schema_version must be 1.0')
    if require_final and data.get('report_contract_version')!='1.1':
        errors.append('report_contract_version must be 1.1 for final reports')
    topic=data.get('topic') or {}
    for key in ('id','title','question','status'):
        if not str(topic.get(key) or '').strip(): errors.append(f'topic.{key} is required')
    source=data.get('source') or {}
    if not source.get('research_db'): errors.append('source.research_db is required')
    coverage=data.get('coverage') or {}
    if require_final:
        if not str(coverage.get('universe') or '').strip() or str(coverage.get('universe')).startswith('TODO'): errors.append('coverage.universe must describe the actual universe')
        if not str(coverage.get('time_range') or '').strip() or str(coverage.get('time_range')).startswith('TODO'): errors.append('coverage.time_range is required')
    summary=data.get('summary') or {}
    headline=str(summary.get('headline') or '').strip()
    if require_final and (not headline or headline.startswith('TODO')): errors.append('summary.headline is required')
    for key in ('supported','not_supported','boundaries'):
        if not isinstance(summary.get(key,[]),list): errors.append(f'summary.{key} must be a list')
    experiments=data.get('experiments')
    if not isinstance(experiments,list) or not experiments: errors.append('experiments must be a non-empty list'); return errors
    ids=set()
    for i,exp in enumerate(experiments):
        eid=exp.get('id'); ids.add(eid)
        if not eid: errors.append(f'experiments[{i}].id is required')
        if exp.get('evaluation_module') not in ALLOWED_MODULES: errors.append(f'{eid}: unsupported evaluation_module')
        if exp.get('status')=='verdicted' and not exp.get('evidence'): errors.append(f'{eid}: verdicted experiment has no evidence')
        if not isinstance(exp.get('warnings',[]),list): errors.append(f'{eid}: warnings must be a list')
        if require_final and exp.get('evaluation_module')=='portfolio_backtest@1':
            if not str(exp.get('human_readable_chain') or '').strip():
                errors.append(f'{eid}: human_readable_chain must explain universe, entry, sizing, exits, risk and fills')
            trade_chain=exp.get('trade_chain') or []
            if not trade_chain:
                if exp.get('zero_trades'):
                    if not str(exp.get('zero_trade_explanation') or '').strip():
                        errors.append(f'{eid}: zero_trade_explanation is required when trade_chain is empty')
                elif exp.get('walk_forward_stitched'):
                    if not str(exp.get('stitched_trade_explanation') or '').strip():
                        errors.append(f'{eid}: stitched_trade_explanation is required for walk-forward evidence')
                else:
                    errors.append(f'{eid}: actual fills trade_chain is required')
    if len(ids)!=len(experiments): errors.append('experiment ids must be unique')
    actions=data.get('next_actions') or []
    if require_final and len(actions)<3: errors.append('at least three next_actions are required')
    for i,a in enumerate(actions):
        for key in ('priority','title','action','acceptance'):
            if not str(a.get(key) or '').strip(): errors.append(f'next_actions[{i}].{key} is required')
    if data.get('holdout_touched') and not source.get('holdout_authorized_by'): errors.append('holdout_touched requires source.holdout_authorized_by')
    expected=compute_hash(data)
    if data.get('data_hash') and data['data_hash']!=expected: errors.append(f'data_hash mismatch: expected {expected}')
    if base_dir is not None:
        root=Path(base_dir)
        for fig in data.get('figures',[]):
            path=fig.get('path','')
            if path and not (root/path).exists(): errors.append(f'figure not found: {path}')
    return errors

def main():
    import argparse
    p=argparse.ArgumentParser(); p.add_argument('input'); p.add_argument('--base-dir'); p.add_argument('--draft',action='store_true')
    a=p.parse_args(); data=json.loads(Path(a.input).read_text(encoding='utf-8'))
    errors=validate_report_data(data,a.base_dir,not a.draft)
    if errors:
        print(json.dumps({'ok':False,'errors':errors},ensure_ascii=False,indent=2)); raise SystemExit(1)
    print(json.dumps({'ok':True,'experiments':len(data['experiments']),'data_hash':compute_hash(data)},ensure_ascii=False))

if __name__=='__main__': main()
