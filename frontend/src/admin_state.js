export class AdminState {
  constructor(api, {onForbidden = () => {}, isCurrent = () => true} = {}) {
    this.api = api;
    this.onForbidden = onForbidden;
    this.isCurrent = isCurrent;
    this.items = [];
    this.drafts = {};
    this.version = null;
    this.users = [];
    this.total = 0;
    this.offset = 0;
    this.limit = 50;
    this.loading = false;
    this.busy = false;
    this.error = '';
    this.notice = '';
    this.promptsLoaded = false;
    this.usersLoaded = false;
  }
  get dirty() { return this.items.some(item => this.drafts[item.key] !== item.content); }
  async perform(action, loading = false, conflictText = null) {
    if (this.busy || this.loading || !this.isCurrent()) return false;
    this[loading ? 'loading' : 'busy'] = true;
    this.error = ''; this.notice = '';
    try { await action(); return this.isCurrent(); }
    catch (error) {
      if (!this.isCurrent()) return false;
      this.error = error.status === 409 && conflictText ? conflictText : error.message;
      if (error.status === 403) await this.onForbidden();
      return false;
    } finally { this[loading ? 'loading' : 'busy'] = false; }
  }
  acceptPrompts(result) {
    if (!this.isCurrent()) return;
    this.items = result.items;
    this.version = result.version;
    this.drafts = Object.fromEntries(result.items.map(item => [item.key, item.content]));
    this.promptsLoaded = true;
  }
  loadPrompts() { return this.perform(async () => this.acceptPrompts(await this.api('/api/admin/prompts')), true); }
  savePrompts() {
    if (this.version === null || !this.dirty) return false;
    return this.perform(async () => {
      const result = await this.api('/api/admin/prompts', {method: 'PUT', body: {version: this.version, prompts: {...this.drafts}}});
      this.acceptPrompts(result);
      this.notice = result.saved ? '提示词已保存，后续任务将使用新配置' : '提示词内容未变化';
    }, false, '提示词已被其他管理员更新。当前编辑已保留，请复制需要保留的内容，再重新加载后合并保存。');
  }
  restoreDefault(key) {
    if (this.busy || this.loading) return;
    const item = this.items.find(item => item.key === key);
    if (item) { this.drafts[key] = item.default_content; this.notice = '默认内容已填入编辑框，保存后生效'; }
  }
  async fetchUsers(offset = this.offset) {
    const result = await this.api(`/api/admin/access-users?offset=${offset}&limit=${this.limit}`);
    if (!this.isCurrent()) return;
    // A deletion can empty the final page; return to its preceding valid page.
    if (offset > 0 && offset >= result.total) return this.fetchUsers(Math.max(0, Math.floor((result.total - 1) / this.limit) * this.limit));
    this.users = result.items; this.total = result.total; this.offset = result.offset; this.usersLoaded = true;
  }
  loadUsers(offset = this.offset) { return this.perform(() => this.fetchUsers(offset), true); }
  setEnabled(user) {
    return this.perform(async () => {
      await this.api(`/api/admin/access-users/${encodeURIComponent(user.id)}`, {method: 'PATCH', body: {enabled: !user.enabled}});
      await this.fetchUsers(); this.notice = '用户状态已更新';
    });
  }
  deleteUser(user) {
    return this.perform(async () => {
      await this.api(`/api/admin/access-users/${encodeURIComponent(user.id)}`, {method: 'DELETE'});
      await this.fetchUsers(); this.notice = '该访问令牌用户已删除';
    });
  }
  clearUsers() {
    return this.perform(async () => {
      const result = await this.api('/api/admin/access-users', {method: 'DELETE'});
      await this.fetchUsers(0);
      this.notice = `已删除 ${result.deleted} 位访问令牌用户${result.skipped?.length ? `，${result.skipped.length} 位用户未删除，请刷新列表后检查` : ''}。邮箱用户不受影响。`;
      if (result.skipped?.length) this.notice += ` 未删除原因：${[...new Set(result.skipped.map(item => item.reason))].join('；')}`;
    });
  }
}
