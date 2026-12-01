import test from 'node:test';
import assert from 'node:assert/strict';
import {AuthState, captchaImage, visitorId} from '../src/auth.js';

const storage = () => {
  const values = new Map();
  return {getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key)};
};

test('failed captcha refresh clears stale challenge and recovers on retry', async () => {
  let fails = true;
  const auth = new AuthState(async () => {
    if (fails) throw new Error('请求失败 (500)');
    return {challenge_id: 'new', image_data_url: 'data:image/png;base64,bmV3'};
  }, {session: storage(), local: storage()});
  auth.challenge = {challenge_id: 'stale'};
  await assert.rejects(auth.refreshChallenge(), /500/);
  assert.equal(auth.challenge, null);
  assert.equal(auth.challengeLoading, false);
  assert.match(auth.challengeError, /500/);
  fails = false;
  await auth.refreshChallenge();
  assert.equal(auth.challenge.challenge_id, 'new');
  assert.equal(auth.challengeError, '');
});

test('captcha renders the backend image_data_url', () => {
  assert.equal(captchaImage({image_data_url: 'data:image/png;base64,aGVsbG8='}), 'data:image/png;base64,aGVsbG8=');
  assert.equal(captchaImage({question: 'old field'}), '');
});

test('failed human check refreshes the one-time challenge', async () => {
  const calls = [];
  const auth = new AuthState(async (path) => {
    calls.push(path);
    if (path === '/api/auth/captcha') return {challenge_id: 'new', image_data_url: 'data:image/png;base64,bmV3'};
    throw new Error('人机验证答案不正确或已过期');
  }, {session: storage(), local: storage()});
  auth.challenge = {challenge_id: 'old', image_data_url: 'data:image/png;base64,b2xk'};
  await assert.rejects(auth.loginAccess('code', 'wrong'), /人机验证/);
  assert.equal(auth.challenge.challenge_id, 'new');
  assert.deepEqual(calls, ['/api/auth/human-check', '/api/auth/captcha']);
});

test('access login sends stable visitor identity and stores JWT', async () => {
  const session = storage(), local = storage();
  const calls = [];
  const auth = new AuthState(async (path, options) => {
    calls.push([path, options?.body]);
    if (path === '/api/auth/human-check') return {human_token: 'human'};
    return {access_token: 'jwt', user_id: 'user-1', role: 'user'};
  }, {session, local});
  auth.challenge = {challenge_id: 'challenge'};
  await auth.loginAccess('code', 'ABCDE');
  assert.equal(session.getItem('harness.jwt'), 'jwt');
  assert.equal(calls[1][1].visitor_id, visitorId(local));
  assert.equal(auth.identity.user_id, 'user-1');
  await auth.logout();
  assert.equal(session.getItem('harness.jwt'), null);
  assert.equal(auth.identity, null);
  assert.ok(visitorId(local).length >= 16);
});

test('logout revokes the current token before clearing the identity', async () => {
  const session = storage(), local = storage();
  session.setItem('harness.jwt', 'jwt');
  const calls = [];
  const auth = new AuthState(async path => {
    calls.push([path, session.getItem('harness.jwt')]);
    return null;
  }, {session, local});
  await auth.logout();
  assert.deepEqual(calls, [['/api/auth/logout', 'jwt']]);
  assert.equal(session.getItem('harness.jwt'), null);
  assert.equal(auth.identity, null);
});

test('failed logout keeps the identity so revocation can be retried', async () => {
  const session = storage();
  session.setItem('harness.jwt', 'jwt');
  const auth = new AuthState(async () => { throw new Error('服务暂时不可用'); },
    {session, local: storage()});
  await assert.rejects(auth.logout(), /服务暂时不可用/);
  assert.equal(session.getItem('harness.jwt'), 'jwt');
  assert.ok(auth.identity);
});

test('late logout response cannot clear a newer identity', async () => {
  const session = storage();
  session.setItem('harness.jwt', 'old');
  let finish;
  const auth = new AuthState(() => new Promise(resolve => { finish = resolve; }),
    {session, local: storage()});
  const pending = auth.logout();
  session.setItem('harness.jwt', 'new');
  auth.identity = {user_id: 'new-user'};
  finish(null);
  await pending;
  assert.equal(session.getItem('harness.jwt'), 'new');
  assert.equal(auth.identity.user_id, 'new-user');
});

test('verified access login consumes the provided human token without requesting another captcha', async () => {
  const calls = [];
  const auth = new AuthState(async (path, options) => {
    calls.push([path, options?.body]);
    return {access_token: 'jwt', user_id: 'user-1', role: 'user'};
  }, {session: storage(), local: storage()});
  await auth.loginAccessVerified('code', 'verified-human');
  assert.deepEqual(calls.map(([path]) => path), ['/api/auth/login/access-token']);
  assert.equal(calls[0][1].human_token, 'verified-human');
  assert.equal(calls[0][1].access_code, 'code');
});

test('verified email code request uses the same human token from the modal', async () => {
  const calls = [];
  const auth = new AuthState(async (path, options) => {
    calls.push([path, options?.body]);
    return {message: '验证码已发送'};
  }, {session: storage(), local: storage()});
  await auth.sendEmailCodeVerified('person@example.com', 'verified-human');
  assert.deepEqual(calls, [['/api/auth/email-code', {email: 'person@example.com', human_token: 'verified-human'}]]);
});

test('short email code shows an actionable error and can be corrected without requesting another code', async () => {
  const calls = [];
  const auth = new AuthState(async (path, options) => {
    calls.push([path, options.body]);
    return {access_token: 'jwt', user_id: 'user-1', role: 'user'};
  }, {session: storage(), local: storage()});
  await assert.rejects(auth.loginEmail('person@example.com', '123'), /请输入 6 位数字验证码/);
  assert.match(auth.error, /请输入 6 位数字验证码/);
  assert.equal(calls.length, 0);
  await auth.loginEmail('person@example.com', '123456');
  assert.deepEqual(calls.map(([path]) => path), ['/api/auth/login/email']);
});

test('wrong email code shows the server error and a second login uses the same email flow', async () => {
  const calls = [];
  const auth = new AuthState(async path => {
    calls.push(path);
    if (calls.length === 1) throw new Error('验证码不正确');
    return {access_token: 'jwt', user_id: 'user-1', role: 'user'};
  }, {session: storage(), local: storage()});
  await assert.rejects(auth.loginEmail('person@example.com', '654321'), /验证码不正确/);
  assert.equal(auth.error, '验证码不正确');
  await auth.loginEmail('person@example.com', '123456');
  assert.deepEqual(calls, ['/api/auth/login/email', '/api/auth/login/email']);
  assert.equal(auth.error, '');
});

test('busy auth state rejects overlapping submissions', async () => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  const auth = new AuthState(async path => path === '/api/auth/human-check'
    ? pending : {access_token: 'jwt', user_id: 'user-1', role: 'user'}, {session: storage(), local: storage()});
  auth.challenge = {challenge_id: 'challenge'};
  const first = auth.loginAccess('code', 'ABCDE');
  await assert.rejects(auth.loginAccess('code', 'ABCDE'), /正在处理/);
  release({human_token: 'human'});
  await first;
});
