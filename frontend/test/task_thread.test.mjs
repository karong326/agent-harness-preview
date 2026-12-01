import test from 'node:test';
import assert from 'node:assert/strict';
import {taskThread} from '../src/task_thread.js';
test('latest effective requirement is shown without erasing original goal',()=>{
 const root={id:'root',question:'B=3',execution_summary:{}};
 const revision={id:'next',question:'B=7',run_id:'new',execution_summary:{task_of:{turn_id:'root'},task_requirements:{objective:'A=2; B=7'}}};
 const view=taskThread([root,revision],'root');
 assert.equal(view.question,'A=2; B=7');assert.equal(view.original_question,'B=3');
});
test('linked clarification retains work identity and combines factual progress',()=>{
 const root={id:'one',question:'Analyze orders',run_id:'run',execution_summary:{progress:[{id:1}]}};
 const child={id:'two',question:'What is missing?',execution_summary:{task_of:{turn_id:'one'},progress:[{id:2}]}};
 const result=taskThread([root,child],'two');
 assert.equal(result.id,'one');assert.equal(result.question,root.question);
 assert.deepEqual(result.execution_summary.progress,[{id:1},{id:2}]);
 assert.equal(root.execution_summary.progress.length,1);
 assert.equal(taskThread([root,{id:'new',question:'New topic'}],'new').id,'new');
 assert.equal(taskThread([child],'two').id,'two');
});

test('live route association attaches a followup before its answer completes',async()=>{
 const {ConversationProjection}=await import('../src/stream.mjs');
 const p=new ConversationProjection([{id:'root',question:'work',execution_summary:{progress:[]}}]);
 p.add({id:1,type:'route_decision',turn_id:'child',data:{route:'clarify',task_of:{turn_id:'root'}}});
 assert.equal(taskThread([...p.turns.values()],'child').id,'root');
 assert.equal(p.turns.get('child').route,'clarify');
});

test('work progress keeps its root but uses the latest execution revision',()=>{
 const root={id:'root',question:'Original goal',run_id:'old',status:'cancelled',execution_summary:{progress:[{id:1}]}};
 const update={id:'new',question:'Budget change',run_id:'new-run',status:'waiting',execution_summary:{task_of:{turn_id:'root'},revision_of:{turn_id:'root'},progress:[{id:2}]}};
 const result=taskThread([root,update],'root');
 assert.equal(result.id,'root');assert.equal(result.run_id,'new-run');assert.equal(result.status,'waiting');
 assert.deepEqual(result.execution_summary.progress,[{id:1},{id:2}]);
});


test('execution created after a linked clarification supplies the real work timeline',()=>{
 const root={id:'root',question:'Original goal',status:'failed',execution_summary:{progress:[]}};
 const resumed={id:'retry',run_id:'continued-run',status:'succeeded',execution_summary:{task_of:{turn_id:'root'},progress:[]}};
 const question={id:'followup',status:'succeeded',execution_summary:{task_of:{turn_id:'root'},progress:[]}};
 const result=taskThread([root,resumed,question],'retry');
 assert.equal(result.id,'root');assert.equal(result.run_id,'continued-run');assert.equal(result.status,'succeeded');
});
