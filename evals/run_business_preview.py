"""Bounded real-model synthetic business trial with held-out exact answers.

No human semantic labels are fabricated; supplied answers are not sent to Agent.
All raw evidence stays at the caller-selected output, never inside production data.
"""
from pathlib import Path
import argparse,hashlib,json
from agent_harness.tasks.contracts import load_settings
from agent_harness.evals.contracts import load_dataset
from agent_harness.evals.runner import run_dataset
from agent_harness.engine.models import create_model
from agent_harness.engine.runtime import Harness
from agent_harness.infrastructure.storage import Ledger
from evals.run_real_local import isolated_settings
from evals.business_acceptance import assess

ROOT=Path(__file__).resolve().parents[1]

def validate_goldens(raw: dict,case_ids: set[str]) -> dict:
    if not isinstance(raw,dict) or set(raw)!=case_ids:
        raise ValueError('Golden answer IDs must match the frozen dataset exactly')
    for name,item in raw.items():
        if not isinstance(item,dict) or set(item)!={'expected','preserve_inputs'} or type(item['preserve_inputs']) is not bool:
            raise ValueError('Golden entry requires expected and boolean preserve_inputs')
    return raw

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--max-model-calls',type=int,default=12,choices=range(1,13))
    parser.add_argument('--max-tool-calls',type=int,default=12,choices=range(1,13))
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--dataset', type=Path, required=True)
    parser.add_argument('--goldens', type=Path, required=True)
    args=parser.parse_args()
    dataset=load_dataset(args.dataset)
    golden_path=args.goldens
    golden_bytes=golden_path.read_bytes()
    golden_sha256=hashlib.sha256(golden_bytes).hexdigest()
    golden=validate_goldens(json.loads(golden_bytes),{c.case_id for c in dataset.cases})
    config=isolated_settings(load_settings(args.config),max_model_calls=min(8,args.max_model_calls),max_tool_calls=min(8,args.max_tool_calls))
    config.max_model_calls=args.max_model_calls;config.max_tool_calls=args.max_tool_calls
    config.mcp_authority={};config.model.max_retries=0
    config.model.extra_body={**config.model.extra_body,'enable_thinking':False}
    if args.dry_run:
        print(json.dumps({'cases':len(dataset.cases),'max_logical_model_calls':len(dataset.cases)*args.max_model_calls,'dataset_sha256':dataset.sha256,'real_calls_made':0}));return
    batch=run_dataset(dataset,lambda cfg:Harness(cfg,lambda:create_model(cfg.model,streaming=False)),args.output,settings=config)
    cases={c.case_id:c for c in dataset.cases};scores=[]
    for trial in batch.trials:
        case=cases[trial.case_id];root=Ledger(batch.output_dir/f'{trial.case_id}-{trial.trial_index}'/'data',False).artifact_root(trial.run_id) if trial.run_id else None
        try:actual=json.loads((root/'result.json').read_text(encoding='utf-8')) if root else None
        except (OSError,ValueError):actual=None
        preserved=bool(root) and all((root/name).is_file() and (root/name).read_bytes()==content.encode() for name,content in case.task.inputs.items())
        score=assess(status=trial.status,actual=actual,expected=golden[case.case_id]['expected'],preserved=preserved if golden[case.case_id]['preserve_inputs'] else True)
        scores.append({'case_id':trial.case_id,'trial_index':trial.trial_index,'run_status':trial.status,**score,'actual':actual})
    result={'dataset_sha256':dataset.sha256,'goldens_sha256':golden_sha256,
        'source_fingerprint':batch.manifest.source_fingerprint,'n':len(scores),'accepted':sum(s['accepted'] for s in scores),'scores':scores,
        'scope':'synthetic business inputs; exact held-out outputs, workflow and source preservation; not human semantic calibration'}
    (batch.output_dir/'business-acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'n':result['n'],'accepted':result['accepted'],'report':str(batch.output_dir/'business-acceptance.json')}))

if __name__=='__main__':main()
