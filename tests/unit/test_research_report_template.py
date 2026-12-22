import copy, json, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts'/'research_report'))
from validate_report_data import validate_report_data, compute_hash
from render_report import render

def sample():
    base={'schema_version':'1.0','report_contract_version':'1.1','topic':{'id':'T999','title':'模板测试','question':'多模块能否同源渲染？','status':'concluded','grade':'insufficient-evidence'},
      'source':{'research_db':'research.db','code_version':'abc'},'coverage':{'universe':'测试池10只','time_range':'2015-2024','notes':['幸存者偏差'],'by_year':[{'year':'2015','symbols':10}]},
      'summary':{'headline':'仅测试模板，不构成投资结论','supported':['可复现'],'not_supported':['不证明收益'],'boundaries':['仅限合成数据']},
      'experiments':[],'figures':[],'custom_sections':[{'kind':'table','title':'扩展表','columns':['A','B'],'rows':[[1,2]]}],
      'next_actions':[{'priority':f'P{i}','title':f'动作{i}','why':'测试','action':'执行','acceptance':'通过'} for i in range(3)],'limitations':['合成数据']}
    specs={'portfolio_backtest@1':{'base':'blank-base@1','diff':[{'slot':'universe','to':'category_filter@1','params':{}}]},'event_study@1':{'event':{'module':'trend_score_cross@1'}},'bucket_analysis@1':{'feature':'er_10'},'distribution@1':{'metric':'er_10'},'head_to_head@1':{'base':'a','ref':'b'}}
    for i,module in enumerate(specs,1):
        ev={'experiment_summary':{'annual_return':.1,'sharpe':1.,'max_drawdown':-.1,'turnover':2},'stats':{'paired':{'t_stat':1.2}},'per_horizon':{'20':{'excess':.01,'t_stat':.5}},'primary_horizon':20} if module!='distribution@1' else {'quantiles':{'0.5':10}}
        item={'id':f'E{i}','title':module,'evaluation_module':module,'status':'verdicted','verdict':'inconclusive','spec':specs[module],'run_ids':[f'R{i}'],'evidence':ev,'warnings':[]}
        if module=='portfolio_backtest@1':
            item['human_readable_chain']='从标的池、入场、定量、退出、风控到成交的完整人话链路'
            item['trade_chain']=[{'run_id':f'R{i}','order_id':'O1','side':'buy','reason':'signal_entry'}]
        base['experiments'].append(item)
    base['experiments'].append({'id':'E6','title':'分折','evaluation_module':'portfolio_backtest@1','status':'verdicted','verdict':'inconclusive','spec':{'base':'blank-base@1','window_mode':'walk_forward'},'run_ids':[],'evidence':{'walk_forward':{'folds':[{'fold':0,'delta_sharpe':.1}]}},'human_readable_chain':'逐折独立运行并重新初始化资金，拼接仅作诊断','walk_forward_stitched':True,'stitched_trade_explanation':'各折独立成交，拼接路径不伪造单一fills链','warnings':[]})
    base['experiments'].append({'id':'E7','title':'取消','evaluation_module':'portfolio_backtest@1','status':'failed','verdict':None,'spec':{},'run_ids':[],'evidence':{},'human_readable_chain':'工程失败，未进入实际交易阶段','zero_trades':True,'zero_trade_explanation':'任务取消，无候选、委托或成交','warnings':[],'error':'cancelled'})
    return base

def test_render_all_modules(tmp_path):
    data=sample(); data_hash=render(data,tmp_path)
    html=(tmp_path/'REPORT.html').read_text(encoding='utf-8'); md=(tmp_path/'REPORT.md').read_text(encoding='utf-8')
    assert all(x in html and x in md for x in ('E1','E6','event_study@1','Walk-forward','下一步路线',data_hash))
    assert not validate_report_data(json.loads((tmp_path/'report_data.json').read_text(encoding='utf-8')),tmp_path)

def test_quality_gate_and_holdout(tmp_path):
    data=sample(); data['coverage']['universe']='TODO'; data['next_actions']=[]
    errors=validate_report_data(data,tmp_path); assert any('coverage.universe' in e for e in errors); assert any('next_actions' in e for e in errors)
    data=sample(); data['holdout_touched']=True
    assert any('holdout' in e for e in validate_report_data(data,tmp_path))

def test_hash_detects_mutation():
    data=sample(); data['data_hash']=compute_hash(data); data['summary']['headline']='被改动'
    assert any('data_hash' in e for e in validate_report_data(data))