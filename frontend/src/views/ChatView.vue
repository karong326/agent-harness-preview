<script setup>
import {taskThread} from '../task_thread.js';
import {computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch} from 'vue';
import {api, authState} from '../auth_state.js';
import {workspace} from '../workspace_state.js';
import {downloadArtifact, getRunEvents, getTokenEmail} from '../api.js';
import {InspectorSession} from '../inspector.js';
import ChatSidebar from '../components/ChatSidebar.vue';
import MessageList from '../components/MessageList.vue';
import Composer from '../components/Composer.vue';
import ExecutionInspector from '../components/ExecutionInspector.vue';
import ResearchHistory from '../components/ResearchHistory.vue';
import SplitWorkspace from '../components/SplitWorkspace.vue';
import MemoryManager from '../components/MemoryManager.vue';
import {TurnInteractions} from '../turn_interactions.js';

const splitLayout = ref(null);
const inspectorOpen=ref(true);
const memoryOpen=ref(false);
const selectedTurnId=ref('');
const selectedTurn=computed(()=>taskThread(workspace.turns,selectedTurnId.value));
function inspectTask(runId){selectedTurnId.value=workspace.turns.find(turn=>turn.run_id===runId)?.id || '';inspectorOpen.value=true;void inspector.inspect(runId);}
function inspectTurn(turnId){selectedTurnId.value=turnId;inspectorOpen.value=true;}
watch(()=>{const turn=workspace.turns.at(-1);return [turn?.id,turn?.route,turn?.status];},([id,route,status])=>{
  if(id && !route && status==='routing' && workspace.turns.some(turn=>turn.id===selectedTurnId.value))return;
  selectedTurnId.value=id || '';
});
const interactions = reactive(new TurnInteractions({
  getDetail: runId => api(`/runs/${encodeURIComponent(runId)}`),
  getEvents: runId => getRunEvents(runId, {onUnauthorized: () => authState.resetIdentityState()}),
  resume: resumeTask,
}));
async function resumeTask(id,turnId,decision) {
  const generation=workspace.generation,afterCursor=workspace.projection.cursor;
  const turn=await api(`/api/conversations/${id}/turns/${turnId}/resume`,{method:'POST',body:{decision}});
  if(generation===workspace.generation && workspace.selectedConversation?.id===id) {
    workspace.projection.mergeTurn(turn,{resumed:true,afterCursor});
    workspace.turns=[...workspace.projection.turns.values()];
  }
  return turn;
}
const refreshInteractions = () => interactions.refresh(workspace.selectedConversation?.id || '', workspace.turns);
const pendingQuestion = turnId => {
  const requests=interactions.requests.get(turnId) || [];
  return requests.length===1 && requests[0].value?.type==='question' ? requests[0] : null;
};
workspace.pendingQuestion=pendingQuestion;
onBeforeUnmount(()=>{if(workspace.pendingQuestion===pendingQuestion)workspace.pendingQuestion=null;});
watch(() => [workspace.selectedConversation?.id || '', workspace.turns.map(turn => `${turn.id}:${turn.run_id}:${turn.status}`).join(',')], refreshInteractions, {immediate:true});

const inspector = reactive(new InspectorSession({
  conversationId: () => workspace.selectedConversation?.id,
  turnForRun: runId => workspace.turns.find(item => item.run_id === runId),
  getDetail: runId => api(`/runs/${encodeURIComponent(runId)}`),
  getEvents: runId => getRunEvents(runId, {onUnauthorized: () => authState.resetIdentityState()}),
  resume: resumeTask,
}));
const researchItems = ref([]);
const researchError = ref('');
const messages = ref(null);
let visibleConversationId = '';
let researchRequest = 0;
let standaloneRefreshTimer;
let standaloneRefreshBusy = false;

const currentRun = computed(() => inspector.historyRun || workspace.projection.runs.get(inspector.selectedRunId) || null);

onMounted(() => workspace.refreshList().catch(error => { workspace.error = error.message; }));

watch(() => [workspace.selectedConversation?.id || '', workspace.turns.length,
  workspace.turns.at(-1)?.answer?.length || 0], async ([conversationId]) => {
  const node = messages.value?.$el;
  const follow = conversationId !== visibleConversationId ||
    (node && node.scrollHeight - node.scrollTop - node.clientHeight < 100);
  visibleConversationId = conversationId;
  await nextTick();
  if (follow && messages.value?.$el) messages.value.$el.scrollTop = messages.value.$el.scrollHeight;
}, {flush: 'post'});

watch(() => workspace.selectedConversation?.id, async id => {
  inspector.reset();
  researchRequest++;
  researchItems.value = [];
  if (id) await refreshResearch(id);
});

watch(() => workspace.turns.map(turn => turn.run_id).join(','), (ids, previous = '') => {
  const latest = [...workspace.turns].reverse().find(turn => turn.run_id);
  if (latest && (!inspector.selectedRunId || !previous.split(',').includes(latest.run_id))) {
    void inspector.inspect(latest.run_id, false);
  }
}, {immediate:true});

watch(() => workspace.cursor, () => {
  if (inspector.selectedRunId) void inspector.inspect(inspector.selectedRunId, false);
  if (workspace.selectedConversation) void refreshResearch(workspace.selectedConversation.id);
});

watch(() => [inspector.selectedRunId, inspector.runDetail?.status], () => {
  clearInterval(standaloneRefreshTimer);
  if (!inspector.needsStandaloneRefresh()) return;
  standaloneRefreshTimer = setInterval(async () => {
    if (standaloneRefreshBusy || !inspector.needsStandaloneRefresh()) return;
    standaloneRefreshBusy = true;
    try { await inspector.inspect(inspector.selectedRunId, false); }
    finally { standaloneRefreshBusy = false; }
  }, 1500);
}, {immediate: true});

onBeforeUnmount(() => clearInterval(standaloneRefreshTimer));

async function refreshResearch(id) {
  const request = ++researchRequest;
  try {
    const page = await api(`/api/research?conversation_id=${encodeURIComponent(id)}`);
    if (request === researchRequest && workspace.selectedConversation?.id === id) {
      researchItems.value = page.items || [];
      researchError.value = '';
    }
  } catch (error) {
    if (request === researchRequest) researchError.value = error.message;
  }
}

async function download(path, runId = inspector.selectedRunId) {
  try {
    const {blob, filename} = await downloadArtifact(runId, path, {
      onUnauthorized: () => authState.resetIdentityState(),
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) { inspector.error = error.message; }
}

const create = () => workspace.create();
const remove = id => {
  if (window.confirm('确定删除这个会话吗？')) workspace.remove(id).catch(error => { workspace.error = error.message; });
};
const logout = () => authState.logout().catch(error => { workspace.error = error.message; });
const accountLabel = computed(() => authState.identity ? getTokenEmail() : '账号');
</script>

<template>
  <SplitWorkspace ref="splitLayout" :inspector-open="inspectorOpen">
    <template #sidebar>
    <ChatSidebar :items="workspace.conversations" :selected-id="workspace.selectedConversation?.id" :account-label="accountLabel" @select="id => workspace.select(id)" @create="create" @delete="remove" @logout="logout" @memories="memoryOpen=true" />
    </template>
    <section class="chat-main">
      <header class="chat-header"><div class="chat-heading"><h1>{{ workspace.selectedConversation?.title || '新对话' }}</h1></div><button type="button" :aria-expanded="inspectorOpen" @click="inspectorOpen=!inspectorOpen">{{ inspectorOpen?'收起任务进展':'展开任务进展' }}</button></header>
      <p v-if="workspace.error" role="alert" class="form-error">{{ workspace.error }}</p>
      <template v-if="workspace.selectedConversation">
        <MessageList ref="messages" :turns="workspace.turns" :interactions="interactions.requests" :interaction-errors="interactions.errors" :on-decide="interactions.decide.bind(interactions)" :on-stop="workspace.stop.bind(workspace)" :on-revise="workspace.revise.bind(workspace)" @inspect="inspectTask" @inspect-turn="inspectTurn" @retry-interactions="refreshInteractions" @download="download($event.path, $event.runId)" />
        <ResearchHistory v-if="researchItems.length" :items="researchItems" />
        <p v-if="researchError" role="alert" class="form-error">{{ researchError }}</p>
      </template>
      <section v-else class="empty-workspace" aria-label="新会话引导">
        <div class="empty-workspace-card">
          <span class="empty-workspace-mark" aria-hidden="true">H</span>
          <h2>开始一个新的工作会话</h2>
          <p>描述你的目标、期望的交付结果和必要约束，系统会协助整理需求、执行工作并复核结果。</p>
          <p class="empty-workspace-hint">你可以先从一句清晰的目标开始，后续再补充文件、条件或人工决定。</p>
        </div>
      </section>
      <Composer :key="workspace.generation" :disabled="workspace.selecting" :on-send="workspace.submit.bind(workspace)" :on-task="workspace.submitTask.bind(workspace)" />
    </section>
    <template #inspector>
    <ExecutionInspector :run-id="selectedTurn?.run_id || ''" :run="selectedTurn?.run_id?currentRun:null" :detail="selectedTurn?.run_id?inspector.runDetail:null" :error="selectedTurn?.run_id?inspector.error:''" :objective="selectedTurn?.question || ''" :turn="selectedTurn" />
    </template>
  </SplitWorkspace>
  <MemoryManager :open="memoryOpen" :api="api" @close="memoryOpen=false" />
</template>
