import test from 'node:test';
import assert from 'node:assert/strict';
import {AdminState} from '../src/admin_state.js';
import {createIdentityGuard} from '../src/admin_navigation.js';
import {AuthState, identityHome} from '../src/auth.js';
import {createApi, getToken, setToken} from '../src/api.js';

function storage() { const map = new Map(); return {getItem: k => map.get(k), setItem: (k,v) => map.set(k,v), removeItem: k => map.delete(k)}; }
const prompts = {version: 'one', items: [{key: 'system', label: '系统提示词', content: 'original', default_content: 'default'}]};
test('role home and guarded deep links use server identity, ignoring cached administrator', async () => {
  const session = storage(); setToken('jwt', session);
  const auth = new AuthState(async path => { assert.equal(path, '/api/auth/me'); return {user_id: 'u', role: 'user'}; }, {session});
  auth.identity = {role: 'admin'};
  assert.equal(identityHome({role: 'admin'}), '/admin');
  assert.equal(identityHome({role: 'user'}), '/chat');
  const guard = createIdentityGuard(auth);
  assert.equal(await guard({path: '/admin'}), '/chat');
  assert.equal(await guard({path: '/'}), '/chat');
  auth.api = async () => ({role: 'admin'});
  assert.equal(await guard({path: '/login'}), '/admin');
  assert.equal(await guard({path: '/chat'}), '/admin');
  session.removeItem('harness.jwt');
  assert.equal(await guard({path: '/admin'}), '/login');
});
test('identity restoration cannot apply an old account response after switching accounts', async () => {
  const session = storage(); setToken('old', session);
  let respond;
  const auth = new AuthState(() => getToken(session) === 'old' ? new Promise(resolve => { respond = resolve; }) : Promise.resolve({role: 'user', user_id: 'new'}), {session});
  const pending = auth.restoreIdentity(); setToken('new', session); respond({role: 'admin', user_id: 'old'});
  assert.equal((await pending).user_id, 'new');
  assert.equal(auth.identity.role, 'user');
});
test('403 denies protected navigation and invalidates identity without deleting session token', async () => {
  const session = storage(); setToken('valid', session);
  const api = createApi({storage: session, fetchImpl: async () => new Response('{"detail":"无权访问"}', {status: 403})});
  const auth = new AuthState(api, {session}); auth.identity = {role: 'admin'};
  assert.equal(await createIdentityGuard(auth)({path: '/admin'}), '/login');
  assert.equal(getToken(session), 'valid'); assert.equal(auth.identity, null);
});
test('prompt save conflict preserves input and version and defaults require manual saving', async () => {
  const calls = [];
  const state = new AdminState(async (path, options) => { calls.push([path, options]); if (options) throw Object.assign(new Error('conflict'), {status: 409}); return prompts; });
  await state.loadPrompts(); state.drafts.system = 'my draft';
  assert.equal(await state.savePrompts(), false);
  assert.equal(state.drafts.system, 'my draft'); assert.equal(state.version, 'one'); assert.ok(state.dirty);
  assert.match(state.error, /当前编辑已保留/);
  assert.deepEqual(calls[1][1].body, {version: 'one', prompts: {system: 'my draft'}});
  state.restoreDefault('system'); assert.equal(state.drafts.system, 'default'); assert.equal(calls.length, 2);
});
test('failed user mutation retains visible page and permits retry; duplicate operations are blocked', async () => {
  let respond, calls = 0;
  const state = new AdminState(async () => { calls++; return new Promise((_resolve, reject) => { respond = reject; }); });
  const user = {id: 'u', enabled: true}; state.users = [user];
  const pending = state.setEnabled(user);
  assert.equal(await state.deleteUser(user), false); assert.equal(calls, 1);
  respond(new Error('暂时不可用')); assert.equal(await pending, false);
  assert.deepEqual(state.users, [user]); assert.equal(state.busy, false); assert.match(state.error, /暂时不可用/);
  state.api = async (_path, options) => options ? {} : {items: [{...user, enabled: false}], total: 1, offset: 0};
  assert.equal(await state.setEnabled(user), true); assert.equal(state.users[0].enabled, false);
});
test('list pagination is retained after failures and adjusts after deleting final page', async () => {
  const calls = [];
  const state = new AdminState(async (path, options) => {
    calls.push([path, options]);
    if (options) return {deleted: true};
    return path.includes('offset=50') ? {items: [], total: 50, offset: 50} : {items: [{id: 'first'}], total: 50, offset: 0};
  });
  state.offset = 50; state.users = [{id: 'last'}];
  await state.deleteUser(state.users[0]);
  assert.equal(state.offset, 0); assert.equal(state.users[0].id, 'first'); assert.equal(calls.length, 3);
});
test('management 403 invokes permission refresh; stale identity responses never populate management state', async () => {
  let denied = 0, current = true, respond;
  const state = new AdminState(async () => { throw Object.assign(new Error('forbidden'), {status: 403}); }, {onForbidden: () => denied++, isCurrent: () => current});
  await state.loadUsers(); assert.equal(denied, 1);
  state.api = () => new Promise(resolve => { respond = resolve; });
  const pending = state.loadPrompts(); current = false; respond(prompts); await pending;
  assert.equal(state.items.length, 0);
});
test('active-account deletion reports the server reason rather than a prompt edit conflict', async () => {
  const state = new AdminState(async () => { throw Object.assign(new Error('用户仍有活动运行，请先停止任务'), {status:409}); });
  await state.deleteUser({id:'active-user'});
  assert.match(state.error, /活动运行/);
  assert.doesNotMatch(state.error, /提示词/);
});
