import test from 'node:test';
import assert from 'node:assert/strict';
import {deliveryAttachments,deliveryAnswer} from '../src/delivery.js';
test('historical delivery list excludes undeclared intermediate artifacts',()=>{
 const turn={execution_summary:{task_requirements:{outputs:[{path:'report.md'}]},artifacts:[{path:'report.md'},{path:'workspace/report.md'},{path:'.harness/private'}]}};
 assert.deepEqual(deliveryAttachments(turn),[{path:'report.md'}]);
 turn.answer='交付文件已通过所选复核条件，内容复核已通过。产物：report.md、workspace/report.md';
 assert.equal(deliveryAnswer(turn),'交付文件已通过所选复核条件，内容复核已通过。产物：report.md');
});
