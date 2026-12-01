import sys,time,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_harness import ScriptModel,action,settings,task
from agent_harness.engine.runtime import Harness
from langchain_core.messages import AIMessage

root=Path(sys.argv[2]);cfg=settings(root)
if sys.argv[1].startswith('start'):
    class BlockingModel(ScriptModel):
        def _generate(self,*args,**kwargs):
            if self._position==1:
                (root/'ready-to-kill').write_text('ready')
                while True:time.sleep(.1)
            return super()._generate(*args,**kwargs)
    model=BlockingModel(responses=[action('write_text',{'path':'result.txt','content':'accepted'},'once')])
    harness=Harness(cfg,lambda:model);run_id=harness.create(task())
    (root/'run-id').write_text(run_id)
    if sys.argv[1]=='start-answer':
        harness.model_factory=lambda:ScriptModel(responses=[action('ask_user',{'question':'Budget?'},'budget')])
        assert harness.execute(run_id)['status']=='waiting'
        request=harness.ledger.latest_event_of_kind(run_id,'interrupt')['data']['requests'][0]
        decision={request['id']:'120000'}
        (root/'resume-decision').write_text(json.dumps(decision))
        harness.model_factory=lambda:model
        harness.execute(run_id,resume=True,decision=decision)
    else:
        harness.execute(run_id)
else:
    harness=Harness(cfg,lambda:ScriptModel(responses=[AIMessage(content='Finished')]))
    run_id=(root/'run-id').read_text()
    decision=json.loads((root/"resume-decision").read_text()) if (root/"resume-decision").exists() else None
    result=harness.execute(run_id,resume=True,decision=decision)
    assert result['status']=='succeeded',result
    events=harness.ledger.events(run_id)
    assert len([e for e in events if e['type']=='tool_start' and e['data']['tool']=='write_text'])==1
    print('CRASH_RECOVERY_OK')
