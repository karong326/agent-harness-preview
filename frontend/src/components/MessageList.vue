<script setup>
import {renderMarkdown} from '../markdown.js';
import {publicTurnAnswer, publicTurnError, shouldShowTurnError} from '../user_facing.js';
import ApprovalCard from './ApprovalCard.vue';
import TaskControls from './TaskControls.vue';
import {deliveryAttachments,deliveryAnswer} from '../delivery.js';

defineProps({turns: {type: Array, required: true}, interactions:{type:Map, default:()=>new Map()},
  interactionErrors:{type:Map, default:()=>new Map()}, onDecide:{type:Function, default:async()=>{}},
  onStop:{type:Function,default:async()=>{}},onRevise:{type:Function,default:async()=>{}}});
defineEmits(['inspect','inspect-turn','retry-interactions','download']);
const attachments = deliveryAttachments;
const isPlanningFailureQuestion = (turn, question) => question === '你希望得到什么结果，或者解决哪个具体问题？' && (turn.execution_summary?.progress || []).some(step => step.stage === 'planning' && step.status === 'failed');
const responseText = response => response.request_type === 'question' ? String(response.decision || '')
  : ({approve:'批准执行',reject:'拒绝执行',retry:'确认并重试',skip:'跳过此步骤'}[response.decision] || '已提交选择');
const statusLabel = status => ({succeeded: '已完成', failed: '失败', failed_acceptance: '验收未通过',
  cancelled:'已停止', waiting: '等待处理', running: '运行中', queued: '准备执行', routing: '处理中', clarifying: '待补充'}[status] || '处理中');
const requirements = turn => turn.execution_summary?.task_requirements;
const conditionLabel = value => ({exists:'文件存在',contains:'包含指定文本',exact:'精确内容',valid_json:'有效 JSON'}[value] || '按约定复核');
</script>

<template>
  <div class="message-list" role="log" aria-label="对话历史">
    <template v-for="turn in turns" :key="turn.id">
      <div class="user-message">
      <div class="turn-heading"><span class="turn-avatar user-avatar" aria-hidden="true">你</span><span>你的消息</span></div>
      <p class="question">{{ turn.question || '收到的任务' }}</p>
      <p v-if="turn.execution_summary?.revision_of" class="task-help">基于第 {{turn.execution_summary.revision_of.turn_number}} 轮任务调整；本轮重新执行和复核。</p>
      <details v-if="requirements(turn)" class="message-requirements"><summary>任务要求与输入资料</summary>
        <ul><li v-for="output in requirements(turn).outputs || []" :key="output.path">{{ output.path }} · {{ conditionLabel(output.condition) }}<pre v-if="output.expected">{{ output.expected }}</pre></li></ul>
        <p v-if="requirements(turn).inputs?.length">输入资料：{{ requirements(turn).inputs.join('、') }}</p>
        <p v-if="requirements(turn).quality_requirements">补充约束：{{ requirements(turn).quality_requirements }}</p>
      </details>
      </div>
      <section class="assistant-message" aria-label="Harness 回复">
      <div v-for="response in turn.human_responses || []" :key="response.id" class="intervention-history">
        <p v-if="response.question && !isPlanningFailureQuestion(turn,response.question)" class="intervention-question">{{ response.question }}</p>
        <div class="human-response"><span>你的{{ response.request_type === 'question' ? '补充' : '选择' }}</span><p>{{ responseText(response) }}</p></div>
      </div>
      <div class="reply-block">
        <div class="turn-heading"><span class="turn-avatar agent-avatar" aria-hidden="true">H</span><span>Harness</span></div>
        <div v-if="turn.answer && !turn.execution_summary?.pending_input" class="answer markdown" v-html="renderMarkdown(publicTurnAnswer(deliveryAnswer(turn)))" />
        <p v-else-if="!turn.execution_summary?.pending_input" class="answer pending-answer">{{ turn.status === 'waiting' ? '等待人工输入或审批' : turn.status === 'failed' ? '本轮失败' : '处理中…' }}</p>
      </div>
      <div v-if="turn.status === 'succeeded' && turn.run_id && attachments(turn).length" class="delivery-attachments" aria-label="本次交付文件">
        <button v-for="item in attachments(turn)" :key="item.path" type="button" @click="$emit('download',{runId:turn.run_id,path:item.path})">↓ {{ item.path }}</button>
      </div>
      <div v-if="turn.status === 'waiting'" class="inline-interactions">
        <ApprovalCard v-for="request in interactions.get(turn.id) || []" :key="`${turn.id}:${request.id}`" :request="request" :on-decide="onDecide" />
        <p v-if="interactionErrors.has(turn.id)" role="alert">{{ interactionErrors.get(turn.id) }}<button type="button" @click="$emit('retry-interactions')">重试加载</button></p>
      </div>
      <p v-if="shouldShowTurnError(turn.answer, turn.error)" class="form-error">{{ publicTurnError(turn.error) }}</p>
      <footer>
        <span class="status-chip" :data-status="turn.status">{{ turn.route==='respond' && turn.status==='succeeded' ? '已回复' : statusLabel(turn.route==='clarify' && turn.status==='succeeded'?'clarifying':turn.status) }}</span>
        <button v-if="turn.run_id" type="button" @click="$emit('inspect', turn.run_id)">查看任务进展</button>
        <button v-else type="button" @click="$emit('inspect-turn',turn.id)">查看交流进展</button>
      </footer>
      <TaskControls :turn="turn" :on-stop="onStop" :on-revise="onRevise" />
      </section>
    </template>
  </div>
</template>
