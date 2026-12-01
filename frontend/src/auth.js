import {clearToken, getToken, setToken} from './api.js';

export const captchaImage = challenge => typeof challenge?.image_data_url === 'string' ? challenge.image_data_url : '';
export const identityHome = identity => identity?.role === 'admin' ? '/admin' : '/chat';

export function visitorId(storage = globalThis.localStorage) {
  let id = storage.getItem('harness.visitor');
  if (!id) {
    id = globalThis.crypto.randomUUID();
    storage.setItem('harness.visitor', id);
  }
  return id;
}

export class AuthState {
  constructor(api, {session = globalThis.sessionStorage, local = globalThis.localStorage, onReset = () => {}} = {}) {
    this.api = api;
    this.session = session;
    this.local = local;
    this.onReset = onReset;
    this.challenge = null;
    this.challengeLoading = false;
    this.challengeError = '';
    this.identity = getToken(session) ? {restored: true} : null;
    this.busy = false;
    this.error = '';
    this.emailEnabled = false;
    this.accessEnabled = true;
  }

  async loadConfig() {
    const config = await this.api('/api/auth/config');
    this.emailEnabled = config.email_login_enabled === true;
    this.accessEnabled = config.access_login_enabled === true;
  }

  async refreshChallenge() {
    if (this.challengeLoading) return;
    this.challengeLoading = true;
    this.challenge = null;
    this.challengeError = '';
    try {
      this.challenge = await this.api('/api/auth/captcha');
      return this.challenge;
    } catch (error) {
      this.challengeError = error.message;
      throw error;
    } finally { this.challengeLoading = false; }
  }

  async humanCheck(answer) {
    if (!this.challenge?.challenge_id) throw new Error('请先获取图片验证码');
    return this.api('/api/auth/human-check', {
      method: 'POST', body: {challenge_id: this.challenge.challenge_id, answer: answer.trim()},
    });
  }

  async loginAccess(accessCode, answer) {
    return this.submit(async () => {
      const {human_token} = await this.humanCheck(answer);
      const result = await this.api('/api/auth/login/access-token', {
        method: 'POST', body: {human_token, access_code: accessCode, visitor_id: visitorId(this.local)},
      });
      this.acceptLogin(result);
      return result;
    }, true);
  }

  async loginAccessVerified(accessCode, humanToken) {
    return this.submit(async () => {
      const result = await this.api('/api/auth/login/access-token', {
        method: 'POST', body: {human_token: humanToken, access_code: accessCode, visitor_id: visitorId(this.local)},
      });
      this.acceptLogin(result);
      return result;
    });
  }

  async sendEmailCode(email, answer) {
    return this.submit(async () => {
      const {human_token} = await this.humanCheck(answer);
      return this.api('/api/auth/email-code', {method: 'POST', body: {email, human_token}});
    }, true);
  }

  async sendEmailCodeVerified(email, humanToken) {
    return this.submit(() => this.api('/api/auth/email-code', {
      method: 'POST', body: {email, human_token: humanToken},
    }));
  }

  async loginEmail(email, code) {
    return this.submit(async () => {
      if (!/^\d{6}$/.test(code)) throw new Error('请输入 6 位数字验证码');
      const result = await this.api('/api/auth/login/email', {method: 'POST', body: {email, code}});
      this.acceptLogin(result);
      return result;
    });
  }

  async submit(action, refreshOnFailure = false) {
    if (this.busy) throw new Error('正在处理，请稍候');
    this.busy = true;
    this.error = '';
    try {
      return await action();
    } catch (error) {
      this.error = error.message;
      if (refreshOnFailure) await this.refreshChallenge().catch(() => {});
      throw error;
    } finally {
      this.busy = false;
    }
  }

  acceptLogin(result) {
    if (!result?.access_token || !result?.user_id) throw new Error('登录响应不完整');
    setToken(result.access_token, this.session);
    this.identity = {user_id: result.user_id, role: result.role};
    this.challenge = null;
  }

  resetIdentityState() {
    clearToken(this.session);
    this.identity = null;
    this.challenge = null;
    this.error = '';
    this.onReset();
  }

  async restoreIdentity() {
    const token = getToken(this.session);
    if (!token) { this.identity = null; return null; }
    try {
      const identity = await this.api('/api/auth/me');
      if (getToken(this.session) !== token) return this.restoreIdentity();
      this.identity = identity;
      return identity;
    } catch (error) {
      if (getToken(this.session) !== token) return this.restoreIdentity();
      this.identity = null;
      throw error;
    }
  }

  async logout() {
    const token = getToken(this.session);
    if (token) {
      try { await this.api('/api/auth/logout', {method: 'POST'}); }
      catch (error) {
        if (getToken(this.session) === token) throw error;
      }
    }
    if (getToken(this.session) === token) this.resetIdentityState();
  }
}

export const resetIdentityState = auth => auth.resetIdentityState();
