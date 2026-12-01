import test from 'node:test';
import assert from 'node:assert/strict';
import {LoginVerification} from '../src/login_flow.js';

test('pending access verification cannot switch to email or send an email code', async () => {
  let finishCheck;
  const calls = [];
  const auth = {
    humanCheck: () => new Promise(resolve => { finishCheck = resolve; }),
    sendEmailCodeVerified: async () => { calls.push('email-code'); },
  };
  const flow = new LoginVerification(auth);
  assert.equal(flow.selectAction('access'), true);
  const pending = flow.verify('ABCDE', '');
  assert.equal(flow.canClose(), false);
  assert.equal(flow.selectAction('email'), false);
  finishCheck({human_token: 'verified-human'});
  assert.deepEqual(await pending, {type: 'access', humanToken: 'verified-human'});
  assert.deepEqual(calls, []);
  assert.equal(flow.canClose(), true);
});

test('email verification sends its code to the selected email address', async () => {
  const calls = [];
  const auth = {
    humanCheck: async answer => {
      calls.push(['human-check', answer]);
      return {human_token: 'verified-human'};
    },
    sendEmailCodeVerified: async (email, token) => { calls.push(['email-code', email, token]); },
  };
  const flow = new LoginVerification(auth);
  flow.selectAction('email');
  assert.deepEqual(await flow.verify('ABCDE', 'person@example.com'), {type: 'email'});
  assert.deepEqual(calls, [
    ['human-check', 'ABCDE'],
    ['email-code', 'person@example.com', 'verified-human'],
  ]);
});
