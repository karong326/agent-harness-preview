export class LoginVerification {
  constructor(auth) {
    this.auth = auth;
    this.action = '';
    this.busy = false;
  }

  selectAction(action) {
    if (this.busy) return false;
    this.action = action;
    return true;
  }

  canClose() { return !this.busy; }

  async verify(answer, email) {
    if (this.busy) throw new Error('正在验证，请稍候');
    this.busy = true;
    const action = this.action;
    const selectedEmail = email;
    try {
      const {human_token} = await this.auth.humanCheck(answer);
      if (action === 'email') {
        await this.auth.sendEmailCodeVerified(selectedEmail, human_token);
        return {type: 'email'};
      }
      if (action === 'access') return {type: 'access', humanToken: human_token};
      throw new Error('登录方式不可用');
    } finally { this.busy = false; }
  }
}
