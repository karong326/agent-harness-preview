<script setup>
import {ref} from 'vue';
import {api, authState} from '../auth_state.js';
import {uploadArtifact} from '../api.js';

const props = defineProps({onOpenRun: {type: Function, required: true}});
const objective = ref('');
const checks = ref('[{"kind":"exists","path":"report.md"}]');
const inputs = ref('{}');
const files = ref([]);
const runId = ref('');
const busy = ref(false);
const error = ref('');

function captureFiles(event) { files.value = [...event.target.files]; }

async function loadTemplate() {
  error.value = '';
  try {
    const template = await api('/templates/shopping-task.json');
    objective.value = template.objective;
    checks.value = JSON.stringify(template.checks, null, 2);
    inputs.value = JSON.stringify(template.inputs, null, 2);
  } catch (cause) { error.value = cause.message; }
}

async function createRun() {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  try {
    const body = {objective: objective.value.trim(), checks: JSON.parse(checks.value),
      inputs: JSON.parse(inputs.value), rubric: ''};
    if (!Array.isArray(body.checks) || !body.checks.length) throw new Error('至少需要一项验收条件');
    const created = await api('/runs', {method: 'POST', body});
    runId.value = created.run_id;
    for (const file of files.value) await uploadArtifact(created.run_id, file, {
      onUnauthorized: () => authState.resetIdentityState(),
    });
    await api(`/runs/${encodeURIComponent(created.run_id)}/execute`, {method: 'POST', body: {}});
    await props.onOpenRun(created.run_id);
  } catch (cause) { error.value = cause.message; }
  finally { busy.value = false; }
}

async function openRun() {
  if (!runId.value.trim()) return;
  error.value = '';
  try { await props.onOpenRun(runId.value.trim()); }
  catch (cause) { error.value = cause.message; }
}
</script>

<template>
  <details class="advanced-task-panel">
    <summary>高级 Task 调试</summary>
    <p>使用现有 Run 接口创建任务、上传输入并执行。</p>
    <button type="button" :disabled="busy" @click="loadTemplate">填入商品调查模板</button>
    <form @submit.prevent="createRun">
      <label>目标 <textarea v-model="objective" rows="4" required /></label>
      <label>验收条件 JSON <textarea v-model="checks" rows="4" required /></label>
      <label>输入 JSON <textarea v-model="inputs" rows="3" required /></label>
      <label>上传输入 <input type="file" multiple :disabled="busy" @change="captureFiles" /></label>
      <button type="submit" :disabled="busy || !objective.trim()">{{ busy ? '处理中…' : '创建并执行 Run' }}</button>
    </form>
    <form @submit.prevent="openRun">
      <label>Run ID <input v-model="runId" /></label>
      <button type="submit" :disabled="busy || !runId.trim()">打开 Run</button>
    </form>
    <p v-if="error" role="alert" class="form-error">{{ error }}</p>
  </details>
</template>
