<script setup>
import {computed, onBeforeUnmount, onMounted, reactive, ref} from 'vue';
import {onBeforeRouteLeave, useRouter} from 'vue-router';
import {api, authState} from '../auth_state.js';
import {getToken} from '../api.js';
import {AdminState} from '../admin_state.js';

const router = useRouter();
const token = getToken();
const tab = ref('prompts');
let active = true;
const state = reactive(new AdminState(api, {
  isCurrent: () => active && getToken() === token,
  onForbidden: async () => {
    authState.identity = null;
    try {
      const identity = await authState.restoreIdentity();
      if (!identity) await router.replace('/login');
      else if (identity.role !== 'admin') await router.replace('/chat');
    } catch { await router.replace('/login'); }
  },
}));
const blocked = computed(() => state.loading || state.busy);
const date = value => value ? new Date(value).toLocaleString('zh-CN') : '暂无';
const mayDiscard = () => !state.dirty || window.confirm('提示词有未保存的修改，离开将丢失这些修改。确认继续？');
function beforeUnload(event) { if (state.dirty) { event.preventDefault(); event.returnValue = ''; } }
function identityReset() { state.items = []; state.drafts = {}; state.users = []; router.replace('/login'); }
onMounted(() => {
  window.addEventListener('beforeunload', beforeUnload);
  window.addEventListener('harness:identity-reset', identityReset);
  state.loadPrompts();
});
onBeforeUnmount(() => {
  active = false;
  window.removeEventListener('beforeunload', beforeUnload);
  window.removeEventListener('harness:identity-reset', identityReset);
});
onBeforeRouteLeave(() => !getToken() || mayDiscard());
async function switchTab(next) {
  if (next === tab.value || blocked.value) return;
  // Keep unsaved prompt text when visiting the user list.
  tab.value = next; state.error = ''; state.notice = '';
  if (next === 'users') await state.loadUsers();
}
async function reloadPrompts() { if (mayDiscard()) await state.loadPrompts(); }
async function logout() {
  if (blocked.value || !mayDiscard()) return;
  state.busy = true;
  try { await authState.logout(); await router.replace('/login'); }
  catch (error) { state.error = error.message; }
  finally { state.busy = false; }
}
function deleteUser(user) {
  if (window.confirm(`确认删除访问令牌用户「${user.email || '未命名用户'}」及其全部会话、资料和记忆吗？此操作无法撤销，邮箱登录用户不受影响。`)) state.deleteUser(user);
}
function clearUsers() {
  if (window.confirm('确认清空所有分页中的全部访问令牌用户及其会话、资料和记忆吗？此操作无法撤销，邮箱登录用户不受影响。')) state.clearUsers();
}
</script>

<template>
  <main class="admin-page">
    <header><div><h1>Harness 管理后台</h1><p>提示词与访问令牌用户管理</p></div><button :disabled="blocked" @click="logout">退出登录</button></header>
    <nav aria-label="管理功能"><button :class="{active: tab === 'prompts'}" :disabled="blocked" @click="switchTab('prompts')">提示词<span v-if="state.dirty"> · 未保存</span></button><button :class="{active: tab === 'users'}" :disabled="blocked" @click="switchTab('users')">访问令牌用户</button></nav>
    <div class="status" aria-live="polite"><p v-if="state.error" role="alert" class="error">{{ state.error }}</p><p v-else-if="state.notice">{{ state.notice }}</p><p v-else-if="state.loading" role="status">正在加载…</p></div>
    <section v-if="tab === 'prompts'" class="prompts" aria-label="提示词管理">
      <div class="toolbar"><p>修改后需保存才能生效。切换标签会保留未保存的内容。</p><button :disabled="blocked" @click="reloadPrompts">{{ state.loading ? '加载中…' : '重新加载' }}</button></div>
      <p v-if="state.promptsLoaded && !state.items.length">暂无可配置的提示词。</p>
      <article v-for="item in state.items" :key="item.key"><label :for="`prompt-${item.key}`">{{ item.label }}</label><p>{{ item.description }}</p><textarea :id="`prompt-${item.key}`" v-model="state.drafts[item.key]" :disabled="blocked" rows="12" spellcheck="false"></textarea><button :disabled="blocked" @click="state.restoreDefault(item.key)">填入默认内容</button></article>
      <div v-if="state.items.length" class="save-row"><button class="primary" :disabled="blocked || !state.dirty" @click="state.savePrompts">{{ state.busy ? '保存中…' : '保存配置' }}</button><span>{{ state.dirty ? '有未保存的修改' : '所有修改已保存' }}</span></div>
    </section>
    <section v-else aria-label="访问令牌用户管理">
      <div class="toolbar"><p>共 {{ state.total }} 位访问令牌用户，邮箱登录用户不在此列表中。</p><div class="actions"><button :disabled="blocked" @click="state.loadUsers()">刷新列表</button><button class="danger" :disabled="blocked || !state.total" @click="clearUsers">清空全部访问令牌用户</button></div></div>
      <p v-if="state.usersLoaded && !state.users.length && !state.loading" class="empty">暂无访问令牌用户。</p>
      <ul><li v-for="user in state.users" :key="user.id"><div><strong>{{ user.email || '访问令牌用户' }}</strong><span class="badge" :class="{disabled: !user.enabled}">{{ user.enabled ? '已启用' : '已禁用' }}</span><p>创建：{{ date(user.created_at) }}</p><p>最近登录：{{ date(user.last_login_at) }} · 会话：{{ user.conversation_count }}</p></div><div class="actions"><button :disabled="blocked" @click="state.setEnabled(user)">{{ user.enabled ? '禁用' : '启用' }}</button><button class="danger" :disabled="blocked" @click="deleteUser(user)">删除</button></div></li></ul>
      <div v-if="state.total" class="pagination"><button :disabled="blocked || !state.offset" @click="state.loadUsers(Math.max(0, state.offset - state.limit))">上一页</button><span>第 {{ Math.floor(state.offset / state.limit) + 1 }} / {{ Math.ceil(state.total / state.limit) }} 页</span><button :disabled="blocked || state.offset + state.limit >= state.total" @click="state.loadUsers(state.offset + state.limit)">下一页</button></div>
    </section>
  </main>
</template>

<style scoped>
.admin-page {box-sizing:border-box;height:100dvh;overflow-y:auto;overflow-x:hidden;max-width:1100px;margin:0 auto;padding:28px;color:#0f172a;font-family:inherit;font-size:14px;background:#fff;width:100%}
header,.toolbar,li,.save-row,.pagination,.actions {display:flex;justify-content:space-between;gap:12px;align-items:center}header {align-items:start}h1 {font-size:26px;margin:0 0 8px}p {margin:4px 0;color:#64748b;line-height:1.6}nav {display:flex;gap:8px;margin:24px 0 12px;flex-wrap:wrap}button {border:0;border-radius:8px;padding:9px 12px;background:#e0e7ff;color:#1e3a8a;font:inherit;font-weight:600;cursor:pointer}button.active,button.primary {background:#2563eb;color:#fff}button.danger {background:#fee2e2;color:#b91c1c}button:disabled {opacity:.5;cursor:not-allowed}button:focus-visible,textarea:focus-visible {outline:2px solid #2563eb;outline-offset:2px}.status {min-height:30px;overflow-wrap:anywhere}.error {color:#b91c1c}.prompts {display:grid;gap:20px}article {display:grid;gap:8px}label {font-size:16px;font-weight:600}article button {justify-self:start}textarea {box-sizing:border-box;width:100%;padding:10px;border:1px solid #cbd5e1;border-radius:8px;font:inherit;line-height:1.6;resize:vertical;min-height:150px}ul {display:grid;gap:8px;padding:0;list-style:none}li {padding:16px;border:1px solid #e2e8f0;border-radius:8px;overflow-wrap:anywhere}li>div:first-child {min-width:0}strong {font-size:15px}.badge {display:inline-block;margin-left:10px;padding:2px 8px;border-radius:12px;background:#dcfce7;color:#166534;font-size:12px}.badge.disabled {background:#f1f5f9;color:#64748b}.actions {flex-wrap:wrap;justify-content:flex-end;flex-shrink:0}.save-row {justify-content:start;color:#64748b;position:sticky;bottom:-28px;padding:16px 0;background:#fff}.empty {padding:32px;text-align:center}.pagination {justify-content:center;margin:24px 0}@media(max-width:640px){.admin-page {padding:20px 16px}h1 {font-size:21px}.toolbar,li {align-items:start;flex-direction:column}.toolbar .actions {justify-content:start}.save-row {bottom:-20px}.actions button {padding:8px 10px}}
</style>
