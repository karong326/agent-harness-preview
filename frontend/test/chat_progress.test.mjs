import test from 'node:test';
import assert from 'node:assert/strict';
import {chatProgress} from '../src/chat_progress.js';

test('correlates research start and observed finish without losing other progress',()=>{
  const items=chatProgress([
    {stage:'respond',title:'生成回复',at:'a'},
    {stage:'research',operation_id:'1',status:'started',title:'查询',detail:'查什么',at:'b'},
    {stage:'research',operation_id:'1',status:'failed',detail:'被阻止',at:'c',sources:[{url:'https://example.com'}]},
  ]);
  assert.equal(items.length,2);
  assert.equal(items[1].at,'b');
  assert.equal(items[1].finished_at,'c');
  assert.equal(items[1].outcome,'被阻止');
  assert.equal(items[1].status,'failed');
});

test('unfinished or truncated query is never marked completed',()=>{
  const [item]=chatProgress([{stage:'research',operation_id:'1',status:'started',at:'a'}]);
  assert.equal(item.status,'started');
  assert.equal(item.finished_at,undefined);
});
