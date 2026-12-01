import {reactive} from 'vue';
import {api} from './auth_state.js';
import {ConversationWorkspace} from './session.js';
import {getToken} from './api.js';
import {authState} from './auth_state.js';
import {connectConversationStream} from './stream.mjs';

export const workspace = reactive(new ConversationWorkspace(api, (id, cursor, onEvent, signal) => {
  void connectConversationStream(id, cursor, onEvent, signal, {
    token: getToken,
    onUnauthorized: () => authState.resetIdentityState(),
    onError: () => { if(!signal.aborted)workspace.error = '进展连接暂时中断，正在自动重连；任务和补充已保存。'; },
    onConnected: () => { if(!signal.aborted&&workspace.error==='进展连接暂时中断，正在自动重连；任务和补充已保存。')workspace.error=''; },
  });
}, window.localStorage));
window.addEventListener('harness:identity-reset', () => workspace.resetIdentity());
