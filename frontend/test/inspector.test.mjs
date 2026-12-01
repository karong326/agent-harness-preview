import test from 'node:test';
import assert from 'node:assert/strict';
import {InspectorSession} from '../src/inspector.js';

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}

test('switching Runs immediately hides old status and approvals, even if the new request fails', async () => {
  const second = deferred();
  const session = new InspectorSession({
    conversationId: () => 'c1', turnForRun: id => ({id: `turn-${id}`}),
    getDetail: id => id === 'r1' ? {status: 'waiting', artifacts: ['old.txt']} : second.promise,
    getEvents: async id => id === 'r1' ? [{id: 1, type: 'interrupt', data: {requests: [{id: 'approval'}]}}] : [],
    resume: async () => {},
  });
  await session.inspect('r1');
  assert.equal(session.restoredApprovals.length, 1);
  const pending = session.inspect('r2');
  assert.equal(session.runDetail, null);
  assert.deepEqual(session.restoredApprovals, []);
  assert.equal(session.historyRun, null);
  second.reject(new Error('offline'));
  await pending;
  assert.equal(session.runDetail, null);
  assert.equal(session.error, 'offline');
});

test('late old Run history cannot replace the newly selected Run', async () => {
  const first = deferred();
  const session = new InspectorSession({
    conversationId: () => 'c1', turnForRun: id => ({id: `turn-${id}`}),
    getDetail: id => id === 'r1' ? first.promise : Promise.resolve({status: 'succeeded'}),
    getEvents: async () => [], resume: async () => {},
  });
  const old = session.inspect('r1');
  await session.inspect('r2');
  first.resolve({status: 'waiting'});
  await old;
  assert.equal(session.selectedRunId, 'r2');
  assert.equal(session.runDetail.status, 'succeeded');
});

test('approval completion after a conversation switch cannot reopen the old Run', async () => {
  const resumed = deferred();
  let conversation = 'c1';
  const session = new InspectorSession({
    conversationId: () => conversation, turnForRun: id => conversation === 'c1' ? {id: `turn-${id}`} : null,
    getDetail: async () => ({status: 'waiting'}), getEvents: async () => [],
    resume: () => resumed.promise,
  });
  await session.inspect('r1');
  const pending = session.decide({run_id: 'r1', turn_id: 'turn-r1', id: 'approval'}, 'approve');
  conversation = 'c2';
  session.reset();
  resumed.resolve();
  await pending;
  assert.equal(session.selectedRunId, '');
  assert.equal(session.runDetail, null);
});

test('standalone advanced Run can be inspected without a conversation turn', async () => {
  const session = new InspectorSession({
    conversationId: () => null, turnForRun: () => null,
    getDetail: async () => ({status: 'running'}),
    getEvents: async () => [{id: 1, type: 'plan_update', data: {todos: [{content: 'task'}]}}],
    resume: async () => {},
  });
  await session.inspect('standalone');
  assert.equal(session.runDetail.status, 'running');
  assert.equal(session.historyRun.todos[0].content, 'task');
  assert.equal(session.needsStandaloneRefresh(), true);
  session.runDetail = {status: 'succeeded'};
  assert.equal(session.needsStandaloneRefresh(), false);
});
