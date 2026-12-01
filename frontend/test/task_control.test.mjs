import test from 'node:test';
import assert from 'node:assert/strict';
import {revisionDraft, canStopTask, canReviseTask} from '../src/task_control.js';
test('preparation can stop before a run exists without exposing revision',()=>{
 const turn={id:'preparing',status:'routing'};
 assert.equal(canStopTask(turn),true);assert.equal(canReviseTask(turn),false);
 assert.equal(canStopTask({...turn,status:'cancelled'}),false);
});

test('revision copies visible requirements without mutating frozen turn or inventing inputs',()=>{
  const turn={id:'old',run_id:'r',status:'running',question:'old goal',execution_summary:{task_requirements:{
    objective:'old goal',outputs:[{path:'a.txt',condition:'exact',expected:'A'}],inputs:['source.csv'],quality_requirements:'only inputs'}}};
  const draft=revisionDraft(turn);
  draft.outputs[0].expected='B';
  assert.equal(turn.execution_summary.task_requirements.outputs[0].expected,'A');
  assert.deepEqual(draft.inputs,{});
  assert.equal(draft.objective,'old goal');
  assert.equal(canStopTask(turn),true);
  assert.equal(canReviseTask(turn),true);
  assert.equal(canStopTask({...turn,status:'succeeded'}),false);
  assert.equal(canReviseTask({...turn,run_id:null}),false);
});
