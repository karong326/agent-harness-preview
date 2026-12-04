<script setup>
import {computed, ref} from 'vue';
import {approvalPresentation} from '../approval.js';

const props = defineProps({request: {type: Object, required: true}, onDecide: {type: Function, required: true}});
const preview = computed(() => approvalPresentation(props.request.value));
const pending = ref(false);
const error = ref('');
const answer = ref('');

async function decide(value) {
  if (pending.value) return;
  pending.value = true;
  error.value = '';
  try { await props.onDecide(props.request, value); }
  catch (cause) { error.value = cause.message; pending.value = false; }
}
</script>

<template>
  <section class="approval-card" :aria-label="preview.title">
    <h4>{{ preview.title }}</h4>
    <p v-if="request.value?.question" class="approval-question">{{ request.value.question }}</p>
    <div v-if="request.value?.plan" class="confirmation-plan">
      <p><strong>目标</strong> {{ request.value.plan.goal }}</p>
      <strong>步骤</strong>
      <ol><li v-for="(step, index) in request.value.plan.steps" :key="index">{{ step }}</li></ol>
      <strong>预期产物</strong>
      <ul><li v-for="(output, index) in request.value.plan.outputs" :key="index">{{ output }}</li></ul>
      <strong>验收方式</strong>
      <ul><li v-for="(check, index) in request.value.plan.acceptance" :key="index">{{ check }}</li></ul>
    </div>
    <p v-if="preview.notice">{{ preview.notice }}</p>
    <ul v-if="preview.items.length">
      <li v-for="(item, index) in preview.items" :key="index">
        <span>{{ item.title }}</span>
        <a v-if="item.href" :href="item.href" target="_blank" rel="noopener noreferrer">{{ item.url }}</a>
        <span v-else-if="item.url">{{ item.url }}</span>
      </li>
    </ul>
    <div v-if="request.value?.type === 'question'" class="approval-actions">
      <label>你的答复 <input v-model="answer" :disabled="pending" /></label>
      <button type="button" :disabled="pending || !answer.trim()" @click="decide(answer.trim())">提交答复</button>
    </div>
    <div v-else-if="preview.actions.length" class="approval-actions">
      <button v-for="action in preview.actions" :key="action.decision" type="button" :disabled="pending" @click="decide(action.decision)">{{ action.label }}</button>
    </div>
    <p v-if="pending" role="status">已提交，等待运行状态更新…</p>
    <p v-if="error" role="alert" class="form-error">{{ error }}</p>
  </section>
</template>

<style scoped>
.approval-question { white-space: pre-wrap; }
</style>
