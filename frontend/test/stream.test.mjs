import test from 'node:test';
import assert from 'node:assert/strict';

test('review outage keeps conversation status and recovery flag in live delivery',()=>{
  const projection=new ConversationProjection();
  projection.add({id:1,type:'delivery',turn_id:'t',run_id:'r',data:{status:'failed_acceptance',
    turn_status:'failed',review_retryable:true,content:'保留文件，稍后仅重试复核'}});
  const turn=projection.turns.get('t');
  assert.equal(turn.status,'failed');
  assert.equal(turn.execution_summary.review_retryable,true);
  assert.equal(turn.execution_summary.status,'failed_acceptance');
});

test('live conversation progress survives delayed turn metadata and snapshot replay',()=>{
  const projection=new ConversationProjection();
  const first={stage:'respond',status:'started',at:'2026-10-09T03:00:00Z',title:'生成答复'};
  const second={...first,status:'completed',at:'2026-10-09T03:00:01Z'};
  projection.add({id:1,type:'conversation_progress',turn_id:'t',data:first});
  projection.add({id:2,type:'conversation_progress',turn_id:'t',data:second});
  projection.mergeTurn({id:'t',question:'问题',execution_summary:{task_requirements:{inputs:['source.txt']}}});
  projection.mergeTurn({id:'t',execution_summary:{progress:[first,second],artifacts:[]}});
  assert.deepEqual(projection.turns.get('t').execution_summary.progress,[first,second]);
});

test('resuming a waiting task clears its inline action state before the final delivery', () => {
  const projection = new ConversationProjection();
  projection.mergeTurn({id:'turn',run_id:'run',status:'waiting',answer:'等待处理'});
  projection.add({id:1,type:'interrupt',turn_id:'turn',run_id:'run',data:{requests:[{id:'req'}]}});
  projection.add({id:2,type:'phase',turn_id:'turn',run_id:'run',data:{phase:'executing'}});
  assert.equal(projection.turns.get('turn').status,'running');
  assert.equal(projection.approvals.size,0);
});

test('explicit resume response replaces obsolete waiting state without requiring SSE',()=>{
 const projection=new ConversationProjection([{id:'t',status:'waiting',answer:'Old question',delivered:true,
   execution_summary:{pending_input:{id:'old'},progress:[{id:1}]}}]);
 projection.mergeTurn({id:'t',status:'routing',answer:null,execution_summary:{}},{resumed:true});
 const turn=projection.turns.get('t');
 assert.equal(turn.status,'routing');assert.equal(turn.answer,'');assert.equal(turn.delivered,false);
 assert.equal(turn.execution_summary.pending_input,undefined);
 assert.deepEqual(turn.execution_summary.progress,[{id:1}]);
});

test('late resume acknowledgement cannot erase a newer waiting question',()=>{
 const projection=new ConversationProjection([{id:'t',status:'waiting',answer:'old'}]);
 projection.add({id:1,type:'clarification_waiting',turn_id:'t',data:{content:'New question',pending_input:{id:'new'}}});
 projection.mergeTurn({id:'t',status:'routing',execution_summary:{}},{resumed:true,afterCursor:0});
 const turn=projection.turns.get('t');
 assert.equal(turn.status,'waiting');assert.equal(turn.answer,'New question');
 assert.equal(turn.execution_summary.pending_input.id,'new');
});

test('accepted human responses remain part of the replayed conversation', () => {
  const projection = new ConversationProjection();
  const response = {id:1,type:'human_response',turn_id:'turn',run_id:'run',data:{request_type:'question',decision:'chosen content'}};
  projection.add(response); projection.add(response);
  assert.deepEqual(projection.turns.get('turn').human_responses,[{id:1,request_type:'question',decision:'chosen content'}]);
  projection.mergeTurn({id:'turn',run_id:'run',status:'running',human_responses:[]});
  assert.equal(projection.turns.get('turn').human_responses[0].decision,'chosen content');
  projection.mergeTurn({id:'turn',human_responses:[{id:1,request_type:'question',decision:'chosen content'}]});
  assert.equal(projection.turns.get('turn').human_responses.length,1);
});
import {ConversationProjection, SSEParser, connectConversationStream, projectRunHistory} from '../src/stream.mjs';

test('new review attempt resets current findings but retains event history',()=>{
 const state=new ConversationProjection();
 state.add({id:1,type:'check_result',run_id:'r',data:{check:'numeric:coverage:a.csv',passed:false}});
 state.add({id:2,type:'review_result',run_id:'r',data:{passed:false,findings:[{check:'rubric',passed:false}]}});
 state.add({id:3,type:'phase',run_id:'r',data:{phase:'reviewing'}});
 assert.deepEqual(state.runs.get('r').checks,[]);
 assert.equal(state.runs.get('r').review,null);
 assert.equal(state.runs.get('r').events.length,3);
});

const event = (id, type, turn_id, run_id, data) => ({id, type, turn_id, run_id, data});

test('ordinary response does not create Run verification phases', () => {
  const state = new ConversationProjection();
  state.add(event(1, 'answer_delta', 't1', null, {content: 'hello'}));
  state.add(event(2, 'answer_completed', 't1', null, {status: 'succeeded'}));
  assert.equal(state.turns.get('t1').answer, 'hello');
  assert.equal(state.turns.get('t1').status, 'succeeded');
  assert.equal(state.runs.size, 0);
});

test('reopened partial answer keeps its prefix and completion reconciles full text', () => {
  const state = new ConversationProjection([{id: 't1', answer: 'Hello ', status: 'running'}], 4);
  state.add(event(5, 'answer_delta', 't1', null, {content: 'world'}));
  assert.equal(state.turns.get('t1').answer, 'Hello world');
  state.add(event(6, 'answer_completed', 't1', null, {content: 'Hello world!', status: 'succeeded'}));
  assert.equal(state.turns.get('t1').answer, 'Hello world!');
  assert.equal(state.turns.get('t1').status, 'succeeded');
});

test('delivery replaces a partial answer and replay cannot duplicate it', () => {
  const state = new ConversationProjection([{id: 't1', question: 'q', answer: null, status: 'running'}], 10);
  state.add(event(11, 'answer_delta', 't1', null, {content: 'part'}));
  state.add(event(12, 'delivery', 't1', 'r1', {content: 'complete', status: 'succeeded'}));
  state.add(event(12, 'delivery', 't1', 'r1', {content: 'duplicate', status: 'succeeded'}));
  assert.equal(state.turns.get('t1').answer, 'complete');
  assert.equal(state.runs.get('r1').status, 'succeeded');
  assert.equal(state.cursor, 12);
});

test('new Run and next turn do not inherit previous failure or checks', () => {
  const state = new ConversationProjection();
  state.add(event(1, 'plan_update', 't1', 'run-old', {todos: [{content: 'old'}]}));
  state.add(event(2, 'check_result', 't1', 'run-old', {check: 'old', passed: false}));
  state.add(event(3, 'error', 't1', 'run-old', {message: 'failed'}));
  state.add(event(4, 'answer_delta', 't2', null, {content: 'new'}));
  state.add(event(5, 'created', 't2', 'run-new', {}));
  assert.equal(state.turns.get('t1').status, 'failed');
  assert.equal(state.turns.get('t2').answer, 'new');
  assert.deepEqual(state.runs.get('run-new').todos, []);
  assert.deepEqual(state.runs.get('run-new').checks, []);
  assert.equal(state.runs.get('run-old').checks.length, 1);
});

test('approval keys use turn and interrupt identities', () => {
  const state = new ConversationProjection();
  state.add(event(1, 'interrupt', 't1', 'r1', {requests: [{id: 'same', value: {type: 'tool_approval'}}]}));
  state.add(event(2, 'interrupt', 't2', 'r2', {requests: [{id: 'same', value: {type: 'tool_approval'}}]}));
  assert.deepEqual([...state.approvals.keys()], ['t1:same', 't2:same']);
});

test('persisted Run history restores its plan, checks, review, and timeline', () => {
  const history = [
    {id: 1, type: 'plan_update', time: '2026-10-08T01:00:00Z', data: {todos: [{content: 'inspect', status: 'done'}]}},
    {id: 2, type: 'check_result', data: {check: 'files', passed: true}},
    {id: 3, type: 'review_result', data: {verdict: 'pass'}},
  ];
  const run = projectRunHistory('r1', 't1', history);
  assert.equal(run.todos[0].content, 'inspect');
  assert.equal(run.checks[0].passed, true);
  assert.equal(run.review.verdict, 'pass');
  assert.deepEqual(run.events.map(item => item.type), ['plan_update', 'check_result', 'review_result']);
  assert.equal(run.events[0].time, '2026-10-08T01:00:00Z');
});

test('SSE parser handles split frames and heartbeat comments', () => {
  const received = [];
  const parser = new SSEParser(item => received.push(item));
  parser.push(': heartbeat\n\nid: 7\nevent: answer_delta\ndata: {"id":7,"type":"answer_');
  parser.push('delta","turn_id":"t1","run_id":null,"data":{"content":"hi"}}\n\n');
  assert.deepEqual(received, [event(7, 'answer_delta', 't1', null, {content: 'hi'})]);
});

test('event transport reconnects from the last delivered cursor', async () => {
  const controller = new AbortController();
  const paths = [];
  const received = [];
  const payloads = [event(5, 'answer_delta', 't1', null, {content: 'A'}),
    event(6, 'answer_completed', 't1', null, {status: 'succeeded'})];
  await connectConversationStream('c1', 4, value => {
    received.push(value.id);
    if (value.id === 6) controller.abort();
  }, controller.signal, {token: () => 'jwt', retryDelay: 0, fetchImpl: async path => {
    paths.push(path);
    const payload = payloads.shift();
    return new Response(`data: ${JSON.stringify(payload)}\n\n`, {headers: {'Content-Type': 'text/event-stream'}});
  }});
  assert.deepEqual(paths, ['/api/conversations/c1/events?after=4&follow=true',
    '/api/conversations/c1/events?after=5&follow=true']);
  assert.deepEqual(received, [5, 6]);
});

test('old stream 401 cannot reset a newly authenticated identity', async () => {
  const controller = new AbortController();
  let currentToken = 'old';
  let resets = 0;
  await connectConversationStream('c1', 0, () => {}, controller.signal, {
    token: () => currentToken,
    onUnauthorized: () => resets++,
    fetchImpl: async () => {
      currentToken = 'new';
      return new Response('{}', {status: 401});
    },
  });
  assert.equal(resets, 0);
});

test('transient disconnect reports reconnection then clears connection state without losing cursor',async()=>{
 const controller=new AbortController();let calls=0;const states=[];
 await connectConversationStream('c1',7,()=>controller.abort(),controller.signal,{
  retryDelay:0,onError:()=>states.push('disconnected'),onConnected:()=>states.push('connected'),
  fetchImpl:async path=>{calls++;assert.match(path,/after=7/);if(calls===1)throw new TypeError('Failed to fetch');return new Response(`data: ${JSON.stringify(event(8,'answer_completed','t1',null,{status:'succeeded'}))}\n\n`);}
 });
 assert.deepEqual(states,['disconnected','connected']);assert.equal(calls,2);
});

test('delivered revision keeps its Run and files after a delayed revise acknowledgement', () => {
  const state = new ConversationProjection();
  const files = [{path:'修订计划.md',sha256:'checked'}];
  state.add(event(1, 'delivery', 'revision', null, {
    run_id:'revision-run', status:'succeeded', artifacts:files,
  }));
  assert.equal(state.turns.get('revision').run_id, 'revision-run');
  state.mergeTurn({id:'revision',run_id:null,status:'routing',delivery_artifacts:null,
    execution_summary:{task_requirements:{outputs:[{path:'原排期.md'}]}}});
  const turn = state.turns.get('revision');
  assert.equal(turn.status, 'succeeded');
  assert.equal(turn.run_id, 'revision-run');
  assert.deepEqual(turn.delivery_artifacts, files);
});
