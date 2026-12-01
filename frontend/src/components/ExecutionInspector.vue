<script setup>
import {computed, ref, watch} from 'vue';
import {projectRunTimeline} from '../run_timeline.js';
import {presentRun} from '../run_presentation.js';
import {publicTurnError} from '../user_facing.js';
import {chatProgress} from '../chat_progress.js';

const props = defineProps({runId: {type: String, default: ''}, run: {type: Object, default: null},
  detail: {type: Object, default: null}, error: {type: String, default: ''}, objective:{type:String,default:''}, turn:{type:Object,default:null}});
const goalOpen=ref(false);
const chatSteps=computed(()=>chatProgress(props.turn?.execution_summary?.progress || []));
watch(()=>props.turn?.id || props.runId,()=>{goalOpen.value=false;});
const objective=computed(()=>props.objective || props.detail?.task?.objective || '');
const goalSummary=computed(()=>objective.value.length>140?objective.value.slice(0,140)+'…':objective.value);

const timeline = computed(() => projectRunTimeline(props.run?.events, props.detail?.task?.work_contract));
const presentation = computed(() => presentRun({detail: props.detail || {},
  run: {...(props.run || {}),status:props.run?.status || props.turn?.status}}));
const formatTime = value => {
  const date = new Date(value);
  return value && !Number.isNaN(date.getTime()) ? date.toLocaleTimeString('zh-CN', {hour12: false}) : '';
};
</script>

<template>
  <aside class="execution-inspector" aria-label="任务进展">
    <header><h2>任务进展</h2><strong v-if="runId" class="task-state">{{ presentation.status }}</strong></header>
    <p v-if="!runId && !turn" class="inspector-empty">发送消息后，可在这里查看 本轮工作任务 或 交流 等操作的实际相关流程和进展。</p>
    <template v-else-if="!runId">
      <section class="task-context"><h3>本轮目标</h3><p class="task-goal">{{goalOpen?objective:goalSummary}}</p><button v-if="objective.length>140" type="button" @click="goalOpen=!goalOpen">{{goalOpen?'收起目标':'展开完整目标'}}</button></section>
      <section><h3>交流记录</h3><ol v-if="chatSteps.length" class="run-timeline"><li v-for="(step,index) in chatSteps" :key="index">
        <div v-if="step.research" class="work-operation">
          <div class="operation-start"><strong>{{step.title}}</strong><small>开始 · {{formatTime(step.at)}}</small><p>{{step.detail}}</p></div>
          <div class="operation-outcome" :data-status="step.status==='started'?'running':step.status">
            <strong>{{step.status==='started'?'查询中':step.status==='failed'?'未完成':'查询完成'}}</strong>
            <small v-if="step.finished_at">{{formatTime(step.finished_at)}}</small><p>{{step.outcome}}</p>
            <div v-for="(source,i) in step.sources" :key="i" class="research-source">
              <a :href="source.url" target="_blank" rel="noopener noreferrer">{{source.title || source.url}}</a>
              <small v-if="source.observed_at">读取时间 · {{formatTime(source.observed_at)}}</small>
              <details v-if="source.excerpt"><summary>查看来源原文片段</summary><p>{{source.excerpt}}</p></details>
            </div>
          </div>
        </div>
        <div v-else class="work-step"><strong>{{step.title}}</strong><p>{{step.detail}}</p><small>{{step.status==='started'?'开始':step.status==='failed'?'未完成':'完成'}} · {{formatTime(step.at)}}</small></div>
      </li></ol><p v-else>这轮历史交流没有保存详细流程，不补造记录。</p></section>
    </template>
    <template v-else>
      <section class="task-context">
        <h3>当前任务要求</h3><p class="task-goal">{{ goalOpen ? objective : goalSummary }}</p>
        <details v-if="turn?.original_question && turn.original_question!==objective"><summary>查看原始目标</summary><p>{{turn.original_question}}</p></details>
        <button v-if="objective.length>140" type="button" @click="goalOpen=!goalOpen">{{ goalOpen?'收起目标':'展开完整目标' }}</button>
        <p v-if="presentation.phase && !['succeeded','failed','failed_acceptance','cancelled','waiting'].includes(detail?.status || run?.status)">{{ presentation.phase }}</p>
      </section>
      <p v-if="error" role="alert" class="form-error">{{ publicTurnError(error) }}</p>
      <section v-if="turn?.execution_summary?.progress?.length"><h3>准备记录</h3><ol class="run-timeline"><li v-for="(step,index) in turn.execution_summary.progress" :key="index"><div class="work-step"><strong>{{step.title}}</strong><p>{{step.detail}}</p><small>{{step.status==='started'?'开始':step.status==='failed'?'未完成':'完成'}} · {{formatTime(step.at)}}</small></div></li></ol></section>
      <section><h3>工作计划</h3><ol v-if="presentation.todos.length" class="task-steps"><li v-for="(todo, i) in presentation.todos" :key="i"><span>{{ todo.title }}</span><small>{{ todo.status }}</small></li></ol><p v-else class="plan-empty">本轮尚未记录分步计划，下面展示实际发生的操作。</p></section>
      <section v-if="detail?.status === 'waiting'" class="inspector-waiting-note"><p>需要你的处理，请在对话中的操作卡答复或选择。</p></section>
      <section v-if="timeline.length" class="run-timeline-section"><h3>工作记录</h3><ol class="run-timeline"><li v-for="step in timeline" :key="step.id">
        <div v-if="step.operation" class="work-operation">
          <div class="operation-start"><div><strong>{{ step.operation }}</strong><small>{{ formatTime(step.time) }}</small></div><p>{{ step.method }}</p></div>
          <div class="operation-outcome" :data-status="step.outcome_status"><div><span>{{ ({completed:'操作完成',failed:'未完成',uncertain:'结果未确认',running:'进行中',cancelled:'已停止'})[step.outcome_status] }}</span><small v-if="step.finished_at">{{ formatTime(step.finished_at) }}</small></div><p v-if="step.outcome">{{ step.outcome }}</p></div>
        </div>
        <template v-else><div class="work-step"><span>{{ step.title }}</span><ul v-if="step.details.length"><li v-for="(detail,index) in step.details" :key="index">{{ detail }}</li></ul></div><small v-if="step.time">{{ formatTime(step.time) }}</small></template>
      </li></ol></section>
      <section v-if="presentation.checks.length"><h3>结果复核</h3><ul class="review-list"><li v-for="(check,index) in presentation.checks" :key="index"><span>{{ check.title }}<small v-if="check.detail">{{ check.detail }}</small></span><strong :data-passed="check.status === '已通过'">{{ check.status }}</strong></li></ul></section>
    </template>
  </aside>
</template>
