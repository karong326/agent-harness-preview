<script setup>
import {computed,reactive,ref,watch} from 'vue';
import {canStopTask,canReviseTask,revisionDraft} from '../task_control.js';
import {buildRequirements} from '../task_requirements.js';
import TaskRequirementsForm from './TaskRequirementsForm.vue';
const props=defineProps({turn:{type:Object,required:true},onStop:{type:Function,required:true},onRevise:{type:Function,required:true}});
const open=ref(false),requirementsOpen=ref(false),busy=ref(false),error=ref(''),notice=ref(''),inheritInputs=ref(true);
const draft=reactive(revisionDraft(props.turn));
const sourceInputs=computed(()=>props.turn.execution_summary?.task_requirements?.inputs || []);
watch(()=>props.turn.id,()=>{open.value=false;notice.value='';error.value='';Object.assign(draft,revisionDraft(props.turn));});
watch(()=>props.turn.status,status=>{if(status==='cancelled' && notice.value)notice.value='已停止后续工作。';if(status==='succeeded' && notice.value)notice.value='任务已完成，已同步交付结果。';});
async function stop(){if(busy.value)return;busy.value=true;error.value='';try{const result=await props.onStop(props.turn.id);notice.value=result?.status==='cancelled' || props.turn.status==='cancelled'?'已停止后续工作。':'已提交停止请求，正在等待已开始的操作结束。';}catch(cause){error.value=cause.message;}finally{busy.value=false;}}
async function retryReview(){if(busy.value)return;busy.value=true;error.value='';try{await props.onRevise(props.turn.id,{objective:'重试内容复核',mode:'task',inputs:{},outputs:[]},true);notice.value='已开始复核已有文件；不重新执行业务操作。';}catch(cause){error.value=cause.message;}finally{busy.value=false;}}
function revise(){Object.assign(draft,revisionDraft(props.turn));open.value=true;error.value='';}
async function submit(){if(busy.value)return;busy.value=true;error.value='';try{const requirements=buildRequirements(draft,{allowDefaults:true});await props.onRevise(props.turn.id,requirements,inheritInputs.value);open.value=false;notice.value='已提交调整要求，继续原任务的修订执行和复核。';}catch(cause){error.value=cause.message;}finally{busy.value=false;}}
</script>
<template>
<section v-if="canReviseTask(turn) || canStopTask(turn)" class="task-controls" aria-label="任务操作">
  <div class="task-control-buttons"><button v-if="canStopTask(turn)" type="button" :disabled="busy || Boolean(notice)" @click="stop">停止后续工作</button><button v-if="turn.status==='failed' && turn.execution_summary?.review_retryable" type="button" :disabled="busy" @click="retryReview">仅重试内容复核</button><button v-if="canReviseTask(turn)" type="button" :disabled="busy" @click="revise">补充或调整要求</button></div>
  <p v-if="notice" class="task-help" role="status">{{notice}}</p>
  <section v-if="open" class="task-revision" aria-label="补充或调整要求">
    <header><h3>调整工作要求</h3><button type="button" :disabled="busy" @click="open=false">收起</button></header>
    <p class="task-help">描述本次需要补充或调整的内容，服务会保留原目标及已确认的答复。运行中的原执行会先停止后续步骤，已发生的操作不会撤销；修订后的执行与复核继续记录在同一任务进展中。</p>
    <label>本次调整<textarea v-model="draft.objective" rows="4" maxlength="10000" :disabled="busy" /></label>
    <label v-if="sourceInputs.length"><input v-model="inheritInputs" type="checkbox" :disabled="busy" />沿用原输入资料：{{sourceInputs.join('、')}}</label>
    <button type="button" :disabled="busy" :aria-expanded="requirementsOpen" @click="requirementsOpen=!requirementsOpen">修改交付条件与约束</button>
    <TaskRequirementsForm v-if="requirementsOpen" :draft="draft" :disabled="busy" @close="requirementsOpen=false" />
    <button type="button" :disabled="busy || !draft.objective.trim()" @click="submit">{{busy?'提交中…':'提交调整并重新执行'}}</button>
  </section>
  <p v-if="error" class="form-error" role="alert">{{error}}</p>
</section>
</template>
