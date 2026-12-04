import test from 'node:test';
import assert from 'node:assert/strict';
import {createApi, downloadArtifact, getRunEvents, getToken, getTokenEmail, setToken, uploadArtifact} from '../src/api.js';

const storage = () => {
  const values = new Map();
  return {getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key)};
};

test('sidebar account uses the email in the current login token', () => {
  const session = storage();
  const payload = Buffer.from(JSON.stringify({email: 'user@example.com'})).toString('base64url');
  setToken(`header.${payload}.signature`, session);
  assert.equal(getTokenEmail(session), 'user@example.com');
  setToken('malformed', session);
  assert.equal(getTokenEmail(session), '账号');
});

test('authenticated request sends bearer and decodes backend detail', async () => {
  const session = storage();
  setToken('secret', session);
  let authorization;
  const api = createApi({storage: session, fetchImpl: async (_url, options) => {
    authorization = options.headers.get('Authorization');
    return new Response(JSON.stringify({detail: '无权访问'}), {status: 404, headers: {'Content-Type': 'application/json'}});
  }});
  await assert.rejects(api('/api/conversations'), /无权访问/);
  assert.equal(authorization, 'Bearer secret');
});

test('401 clears token and calls identity reset without exposing credentials', async () => {
  const session = storage();
  setToken('secret', session);
  let resets = 0;
  const api = createApi({storage: session, onUnauthorized: () => resets++, fetchImpl: async () =>
    new Response(JSON.stringify({detail: '未登录'}), {status: 401, headers: {'Content-Type': 'application/json'}})});
  await assert.rejects(api('/api/conversations'), /未登录/);
  assert.equal(getToken(session), null);
  assert.equal(resets, 1);
});

test('late 401 from an old identity cannot clear the new token', async () => {
  const session = storage();
  setToken('old', session);
  let respond;
  let resets = 0;
  const api = createApi({storage: session, onUnauthorized: () => resets++, fetchImpl: () => new Promise(resolve => { respond = resolve; })});
  const pending = api('/api/conversations');
  setToken('new', session);
  respond(new Response('{}', {status: 401}));
  await assert.rejects(pending);
  assert.equal(getToken(session), 'new');
  assert.equal(resets, 0);
});

test('artifact download enforces bearer authorization and exposes a helpful error', async () => {
  const session = storage();
  setToken('secret', session);
  let authorization;
  await assert.rejects(downloadArtifact('run-1', 'report.pdf', {
    storage: session, fetchImpl: async (_path, options) => {
      authorization = options.headers.Authorization;
      return new Response(JSON.stringify({detail: 'run not found'}), {status: 404, headers: {'Content-Type': 'application/json'}});
    },
  }), /run not found/);
  assert.equal(authorization, 'Bearer secret');
});

test('Run history returns persisted event payloads under the current bearer', async () => {
  const session = storage();
  setToken('secret', session);
  const events = await getRunEvents('run-1', {storage: session, fetchImpl: async (path, options) => {
    assert.equal(path, '/runs/run-1/events?after=0');
    assert.equal(options.headers.Authorization, 'Bearer secret');
    return new Response('id: 1\nevent: interrupt\ndata: {"id":1,"type":"interrupt","data":{"requests":[]}}\n\n');
  }});
  assert.deepEqual(events, [{id: 1, type: 'interrupt', data: {requests: []}}]);
});

test('artifact upload sends original bytes with owner token before execution', async () => {
  const session = storage();
  setToken('secret', session);
  const file = new File(['contents'], 'input.txt', {type: 'text/plain'});
  let uploaded;
  await uploadArtifact('run-1', file, {storage: session, fetchImpl: async (_path, options) => {
    uploaded = options;
    return new Response(JSON.stringify({path: 'input.txt'}), {headers: {'Content-Type': 'application/json'}});
  }});
  assert.equal(uploaded.method, 'PUT');
  assert.equal(uploaded.body, file);
  assert.equal(uploaded.headers.Authorization, 'Bearer secret');
});

test('structured clarification errors preserve the reason shown to the user', async () => {
  const api = createApi({
    storage: null,
    fetchImpl: async () => new Response(JSON.stringify({detail: {
      code: 'confirmation_stale', message: '当前确认已更新，请使用最新确认问题。',
    }}), {status: 409}),
  });
  await assert.rejects(api('/api/confirmation'), {
    message: '当前确认已更新，请使用最新确认问题。',
    code: 'confirmation_stale',
    status: 409,
  });
});
