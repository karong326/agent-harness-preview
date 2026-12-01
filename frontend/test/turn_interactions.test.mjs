import test from 'node:test';
import assert from 'node:assert/strict';
import {TurnInteractions} from '../src/turn_interactions.js';

test('inline actions restore each waiting turn and ignore terminal runs', async () => {
  const resumed = [];
  const session = new TurnInteractions({getDetail:async id=>({status:id==='done'?'succeeded':'waiting'}),
    getEvents:async()=>[{type:'interrupt',data:{requests:[{id:'request',value:{type:'question',question:'请选择'}}]}}],
    resume:async (...args)=>resumed.push(args)});
  await session.refresh('c',[{id:'t1',run_id:'r1',status:'waiting'},{id:'t2',run_id:'r2',status:'waiting'},{id:'t3',run_id:'done',status:'waiting'}]);
  assert.equal(session.requests.get('t1').length,1);
  assert.equal(session.requests.get('t2').length,1);
  assert.equal(session.requests.has('t3'),false);
  await session.decide(session.requests.get('t2')[0],'chosen');
  assert.deepEqual(resumed,[['c','t2',{request:'chosen'}]]);
  assert.equal(session.requests.has('t2'),false);
});

test('answering one parallel interrupt keeps the other card and addresses the exact request', async () => {
  const decisions=[];
  const session=new TurnInteractions({getDetail:async()=>({status:'waiting'}),
    getEvents:async()=>[{type:'interrupt',data:{requests:[{id:'one'},{id:'two'}]}}],resume:async(...args)=>decisions.push(args)});
  await session.refresh('c',[{id:'t',run_id:'r',status:'waiting'}]);
  await session.decide(session.requests.get('t')[0],'approve');
  assert.deepEqual(decisions,[['c','t',{one:'approve'}]]);
  assert.deepEqual(session.requests.get('t').map(item=>item.id),['two']);
});

test('a delayed old conversation cannot restore its actions into a new conversation', async () => {
  let complete;
  const session = new TurnInteractions({getDetail:()=>new Promise(resolve=>{complete=resolve}), getEvents:async()=>[],resume:async()=>{}});
  const old = session.refresh('old',[{id:'t',run_id:'r',status:'waiting'}]);
  await session.refresh('new',[]);
  complete({status:'waiting'}); await old;
  assert.equal(session.conversationId,'new');
  assert.equal(session.requests.size,0);
  await assert.rejects(session.decide({id:'x',turn_id:'t',run_id:'r'},'approve'),/已更新/);
});

test('pre-execution questions resume the existing turn without a Run', async () => {
  const resumed=[];
  const session=new TurnInteractions({getDetail:async()=>{throw Error('unexpected Run');},getEvents:async()=>[],resume:async(...args)=>resumed.push(args)});
  await session.refresh('c',[{id:'t',status:'waiting',execution_summary:{pending_input:{id:'q',value:{type:'question',question:'确认退款口径'}}}}]);
  assert.equal(session.requests.get('t')[0].value.question,'确认退款口径');
  await session.decide(session.requests.get('t')[0],'按到账月份');
  assert.deepEqual(resumed,[['c','t',{q:'按到账月份'}]]);
});
