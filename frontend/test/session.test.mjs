import test from 'node:test';
import assert from 'node:assert/strict';
import {ConversationWorkspace} from '../src/session.js';

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

const snapshot = id => ({conversation: {id, title: id}, turns: [], event_cursor: 4});
test('restore selection only from owned list and clear it on identity reset',async()=>{
 const saved=new Map([['harness:selected-conversation','owned']]);
 const storage={getItem:key=>saved.get(key),setItem:(key,value)=>saved.set(key,value),removeItem:key=>saved.delete(key)};
 const workspace=new ConversationWorkspace(async path=>path==='/api/conversations'?[{id:'owned'}]:snapshot('owned'),()=>{},storage);
 await workspace.refreshList();assert.equal(workspace.selectedConversation.id,'owned');
 workspace.resetIdentity();assert.equal(saved.size,0);
 const foreign=new Map([['harness:selected-conversation','foreign']]);
 const other=new ConversationWorkspace(async()=>[],()=>{},{getItem:key=>foreign.get(key),removeItem:key=>foreign.delete(key)});
 await other.refreshList();assert.equal(other.selectedConversation,null);assert.equal(foreign.size,0);
});

test('explicit task uses the conversation task endpoint and retries the same frozen request', async () => {
  const requests = [];
  let failed = false;
  const workspace = new ConversationWorkspace(async (path, options) => {
    requests.push([path, options?.body]);
    if (!failed) { failed = true; throw new Error('network'); }
    return {id:'turn-1',conversation_id:'c1',question:'任务要求',status:'queued'};
  });
  workspace.selectedConversation = {id:'c1',title:'已有会话'};
  const requirements = {objective:'读取资料并交付',outputs:[{path:'report.md',condition:'exists'}],inputs:{'input.txt':'2'}};
  await assert.rejects(workspace.submitTask(requirements), /network/);
  await workspace.submitTask(requirements);
  assert.equal(requests[0][0], '/api/conversations/c1/tasks');
  assert.equal(requests[0][1].client_request_id, requests[1][1].client_request_id);
  assert.deepEqual(requests[1][1].inputs, {'input.txt':'2'});
  assert.equal(requests[1][1].question, undefined);
  assert.equal(workspace.turns[0].status,'queued');
});

test('a late prior conversation cannot replace the selected conversation', async () => {
  const requests = new Map();
  const subscriptions = [];
  const workspace = new ConversationWorkspace(async path => {
    const id = path.split('/')[3];
    const request = deferred();
    requests.set(id, request);
    return request.promise;
  }, (id, cursor) => subscriptions.push([id, cursor]));
  const old = workspace.select('conversation-a');
  const current = workspace.select('conversation-b');
  requests.get('conversation-b').resolve(snapshot('conversation-b'));
  await current;
  requests.get('conversation-a').resolve(snapshot('conversation-a'));
  await old;
  assert.equal(workspace.selectedConversation.id, 'conversation-b');
  assert.deepEqual(subscriptions, [['conversation-b', 4]]);
});

test('identity reset ignores a late snapshot and removes all identity state', async () => {
  const request = deferred();
  const workspace = new ConversationWorkspace(async () => request.promise);
  const pending = workspace.select('old-conversation');
  workspace.resetIdentity();
  request.resolve(snapshot('old-conversation'));
  await pending;
  assert.equal(workspace.selectedConversation, null);
  assert.deepEqual(workspace.turns, []);
  assert.equal(workspace.cursor, 0);
});

test('a repeated send shares one request and a failed send reuses its id', async () => {
  const requests = [];
  let rejectFirst;
  const firstResponse = new Promise((_resolve, reject) => { rejectFirst = reject; });
  const workspace = new ConversationWorkspace(async (path, options) => {
    requests.push([path, options.body]);
    if (requests.length === 1) return firstResponse;
    return {id: 'turn-1', conversation_id: 'c1', question: 'hello'};
  });
  workspace.selectedConversation = {id: 'c1'};
  const first = workspace.submit('hello', 'chat');
  const repeat = workspace.submit('hello', 'chat');
  assert.equal(first, repeat);
  assert.equal(requests.length, 1);
  rejectFirst(new Error('network'));
  await assert.rejects(first, /network/);
  await workspace.submit('hello', 'chat');
  assert.equal(requests.length, 2);
  assert.equal(requests[0][1].client_request_id, requests[1][1].client_request_id);
  await workspace.submit('next', 'chat');
  assert.notEqual(requests[1][1].client_request_id, requests[2][1].client_request_id);
});

test('an event arriving before submit response keeps its answer when the turn metadata arrives', async () => {
  let onEvent;
  let resolveSubmit;
  const response = new Promise(resolve => { resolveSubmit = resolve; });
  const workspace = new ConversationWorkspace(async path => path.endsWith('/snapshot')
    ? snapshot('c1') : response, (_id, _cursor, receive) => { onEvent = receive; });
  await workspace.select('c1');
  const pending = workspace.submit('hello');
  onEvent({id: 5, type: 'answer_delta', turn_id: 't1', run_id: null, data: {content: 'early'}});
  resolveSubmit({id: 't1', conversation_id: 'c1', question: 'hello', answer: null, status: 'running'});
  await pending;
  assert.equal(workspace.turns[0].question, 'hello');
  assert.equal(workspace.turns[0].answer, 'early');
});

test('a late send from a previous conversation cannot clear the new send intent', async () => {
  const oldRequest = deferred();
  const newRequest = deferred();
  const workspace = new ConversationWorkspace(async path => {
    if (path.endsWith('/snapshot')) return snapshot(path.split('/')[3]);
    return path.includes('/old/') ? oldRequest.promise : newRequest.promise;
  });
  await workspace.select('old');
  const oldSend = workspace.submit('old question');
  await workspace.select('new');
  const newSend = workspace.submit('new question');
  const newIntent = workspace.intent.client_request_id;
  oldRequest.resolve({id: 'old-turn', conversation_id: 'old'});
  await oldSend;
  assert.equal(workspace.intent.client_request_id, newIntent);
  newRequest.resolve({id: 'new-turn', conversation_id: 'new'});
  await newSend;
});

test('late send from a previous visit cannot merge into a reopened conversation', async () => {
  const response = deferred();
  const workspace = new ConversationWorkspace(async path => path.endsWith('/snapshot')
    ? snapshot('same') : response.promise);
  await workspace.select('same');
  const oldSend = workspace.submit('old');
  await workspace.select('same');
  response.resolve({id: 'old-turn', conversation_id: 'same', question: 'old', status: 'running'});
  await oldSend;
  assert.deepEqual(workspace.turns, []);
});

test('new conversation is a local draft until the first message', async () => {
  const requests = [];
  const workspace = new ConversationWorkspace(async (path, options) => {
    requests.push([path, options]);
    if (path === '/api/conversations' && options?.method === 'POST') return {id: 'created', title: '新会话'};
    if (path === '/api/conversations') return [{id: 'created', title: 'first question'}];
    return {id: 'turn-1', conversation_id: 'created', question: 'first question'};
  });
  workspace.create();
  workspace.create();
  assert.deepEqual(requests, []);
  assert.equal(workspace.selectedConversation, null);
  assert.deepEqual(workspace.conversations, []);
  await workspace.submit('first question');
  assert.equal(requests.filter(([path, options]) => path === '/api/conversations' && options?.method === 'POST').length, 1);
  assert.equal(workspace.selectedConversation.id, 'created');
  assert.equal(workspace.selectedConversation.title, 'first question');
  assert.equal(workspace.conversations[0].title, 'first question');
});

test('duplicate first sends share one creation and one turn request', async () => {
  const creation = deferred();
  const requests = [];
  const workspace = new ConversationWorkspace(async (path, options) => {
    requests.push(path);
    if (path === '/api/conversations' && options?.method === 'POST') return creation.promise;
    if (path === '/api/conversations') return [{id: 'created', title: 'hello'}];
    return {id: 'turn-1', conversation_id: 'created', question: 'hello'};
  });
  const first = workspace.submit('hello');
  const repeat = workspace.submit('hello');
  assert.equal(first, repeat);
  assert.deepEqual(requests, ['/api/conversations']);
  creation.resolve({id: 'created', title: '新会话'});
  await first;
  assert.equal(requests.filter(path => path.endsWith('/turns')).length, 1);
});

test('a delayed first-send creation cannot replace a conversation selected meanwhile', async () => {
  const creation = deferred();
  const workspace = new ConversationWorkspace(async (path, options) => {
    if (path === '/api/conversations' && options?.method === 'POST') return creation.promise;
    if (path.endsWith('/snapshot')) return snapshot(path.split('/')[3]);
    if (path === '/api/conversations') return [];
    throw new Error('stale turn must not be sent');
  });
  const pending = workspace.submit('hello');
  await workspace.select('chosen');
  creation.resolve({id: 'created'});
  await assert.rejects(pending, /会话已切换/);
  assert.equal(workspace.selectedConversation.id, 'chosen');
});

test('normal composer answer resumes the pending turn instead of creating another', async () => {
  const calls=[];
  const workspace=new ConversationWorkspace(async(path,options)=>{calls.push([path,options.body]);return {id:'t',status:'routing'};});
  workspace.selectedConversation={id:'c',title:'Existing work'};
  workspace.turns=[{id:'t',status:'waiting',execution_summary:{pending_input:{id:'q'}}}];
  await workspace.submit('Use paid month');
  assert.deepEqual(calls,[['/api/conversations/c/turns/t/resume',{decision:{q:'Use paid month'}}]]);
  assert.equal(workspace.turns.length,1);
});

test('requirements and files resume the exact pending task and refresh its state', async () => {
  const calls=[];
  const workspace=new ConversationWorkspace(async(path,options)=>{calls.push([path,options.body]);return {id:'t',status:'routing'};});
  workspace.selectedConversation={id:'c',title:'Existing work'};
  workspace.turns=[{id:'t',status:'waiting',execution_summary:{pending_input:{id:'q'}}}];
  const requirements={objective:'Use paid month',inputs:{'rules.md':'New rule'},outputs:[],mode:'task'};
  await workspace.submitTask(requirements);
  assert.deepEqual(calls,[['/api/conversations/c/turns/t/resume',{decision:{q:'Use paid month'},requirements}]]);
  assert.equal(workspace.turns.length,1);
  assert.equal(workspace.turns[0].status,'routing');
});

test('configuration changes to a waiting Run use explicit revision without approving it',async()=>{
 const calls=[];
 const workspace=new ConversationWorkspace(async(path,options)=>{calls.push([path,options.body]);return {id:'revision',status:'routing'};});
 workspace.selectedConversation={id:'c'};
 workspace.turns=[{id:'t',run_id:'run',status:'waiting'}];
 await workspace.submitTask({objective:'Budget reduced',inputs:{},quality_requirements:'Budget limit changed',mode:'task'});
 assert.equal(calls.length,1);
 assert.equal(calls[0][0],'/api/conversations/c/turns/t/revise');
 assert.equal(calls[0][1].inherit_inputs,true);
 assert.equal(calls[0][1].decision,undefined);
});

test('plain composer text answers a waiting execution question, never an approval',async()=>{
 const calls=[];
 const workspace=new ConversationWorkspace(async(path,options)=>{calls.push([path,options.body]);return {id:'t',run_id:'run',status:'running'};});
 workspace.selectedConversation={id:'c'};
 workspace.turns=[{id:'t',run_id:'run',status:'waiting'}];
 workspace.pendingQuestion=()=>({id:'q',value:{type:'question'}});
 await workspace.submit('Risk first');
 assert.deepEqual(calls,[['/api/conversations/c/turns/t/resume',{decision:{q:'Risk first'}}]]);
 workspace.turns=[{id:'t',run_id:'run',status:'waiting'}];
 workspace.pendingQuestion=()=>null;
 await assert.rejects(workspace.submit('approve'),/待处理卡片/);
 assert.equal(calls.length,1);
});

test('task mode with no actual configuration changes still answers the current question',async()=>{
 const calls=[];
 const workspace=new ConversationWorkspace(async(path,options)=>{calls.push([path,options.body]);return {id:'t',run_id:'run',status:'queued'};});
 workspace.selectedConversation={id:'c'};
 workspace.turns=[{id:'t',run_id:'run',status:'waiting'}];
 workspace.pendingQuestion=()=>({id:'q',value:{type:'question'}});
 await workspace.submitTask({objective:'LOCAL_ONLY',mode:'task',inputs:{},outputs:[],quality_requirements:''});
 assert.deepEqual(calls,[['/api/conversations/c/turns/t/resume',{decision:{q:'LOCAL_ONLY'}}]]);
 assert.equal(workspace.turns.length,1);
});

test('running work receives normal supplementary text through durable revision',async()=>{
 const requests=[];
 const workspace=new ConversationWorkspace(async(path,options)=>{requests.push([path,options.body]);return{id:'rev1',status:'routing',execution_summary:{revision_of:{turn_id:'old'}}};});
 workspace.selectedConversation={id:'c1',title:'Work'};
 workspace.turns=[{id:'old',run_id:'run1',status:'running'}];
 await workspace.submit('Budget is now 120000','auto');
 assert.equal(requests[0][0],'/api/conversations/c1/turns/old/revise');
 assert.equal(requests[0][1].objective,'Budget is now 120000');
 assert.equal(requests[0][1].inherit_inputs,true);
});

test('an older unanswered question cannot hijack retry of a newer execution', async () => {
  const calls=[];
  const workspace=new ConversationWorkspace(async(path,options)=>{
    calls.push([path,options?.body]);
    if(path==='/api/conversations')return [{id:'c',title:'Work'}];
    return {id:'retry',status:'routing'};
  });
  workspace.selectedConversation={id:'c',title:'Work'};
  workspace.turns=[{id:'old-question',status:'waiting',execution_summary:{pending_input:{id:'q'}}},
    {id:'new-work',run_id:'run',status:'failed'}];
  await workspace.submit('重试');
  assert.equal(calls[0][0],'/api/conversations/c/turns');
  assert.equal(calls[0][1].question,'重试');
});
