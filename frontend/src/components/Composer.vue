<script setup>
import {computed, nextTick, reactive, ref} from 'vue';
import TaskRequirementsForm from './TaskRequirementsForm.vue';
import {buildRequirements} from '../task_requirements.js';
import {uploadMaterial, retryMaterial} from '../materials.js';
const props=defineProps({disabled:{type:Boolean,default:false},onSend:{type:Function,required:true},onTask:{type:Function,required:true}});
const requirementsOpen=ref(false), question=ref(''), mode=ref('auto'), busy=ref(false), reading=ref(false), error=ref(''), input=ref(null), files=ref(null);
const blank=()=>({objective:'',outputs:[{path:'',condition:'auto',expected:''}],inputs:{},quality_requirements:''});
const draft=reactive(blank());
const materials=ref([]);
const labels={uploading:'上传中',queued:'等待解析',parsing:'解析中',ready:'已就绪',failed:'解析失败'};
const blocked=computed(()=>props.disabled||busy.value||reading.value);
const modeDescription=computed(()=>({auto:'由系统判断交流或执行工作。',chat:'只进行交流，文件与要求作为参考，不执行任务。',task:'执行工作，未填写的交付条件由系统整理。'}[mode.value]));
function resizeInput(){const node=input.value;if(!node)return;const limit=window.innerHeight*.4;node.style.height='auto';node.style.height=`${Math.min(node.scrollHeight,limit)}px`;node.style.overflowY=node.scrollHeight>limit?'auto':'hidden';}
function handleEnter(event){if(event.isComposing||event.shiftKey||event.ctrlKey||event.altKey||event.metaKey)return;event.preventDefault();void submit();}
function removeMaterial(row){if(row.input_path&&!materials.value.some(item=>item!==row&&item.status==='ready'&&item.input_path===row.input_path))delete draft.inputs[row.input_path];materials.value=materials.value.filter(item=>item!==row);if(row.error===error.value)error.value=materials.value.find(item=>item.error)?.error || '';}
function applyMaterial(row,result){Object.assign(row,result);if(result.status==='ready'){if(materials.value.some(item=>item!==row&&item.status==='ready'&&item.input_path?.toLowerCase()===result.input_path.toLowerCase()))throw new Error('资料解析后的文件名重复，请重命名其中一份原文件再添加');const combined={...draft.inputs,[result.input_path]:result.content};buildRequirements({objective:'检查资料',outputs:[],inputs:combined},{allowDefaults:true});draft.inputs=combined;}}
async function attach(event){reading.value=true;error.value='';try{const selected=Array.from(event.target.files||[]);if(materials.value.length+selected.length>20)throw new Error('最多添加 20 份资料');for(const file of selected){if(materials.value.some(row=>row.filename.toLowerCase()===file.name.toLowerCase()))throw new Error('同名资料已存在，请先移除旧资料');const row=reactive({filename:file.name,status:'uploading'});materials.value.push(row);try{const result=await uploadMaterial(file,{onChange:value=>Object.assign(row,value)});applyMaterial(row,result);}catch(cause){row.status='failed';row.error=cause.message;error.value=cause.message;}}}catch(cause){error.value=cause.message;}finally{reading.value=false;event.target.value='';}}
async function retry(row){reading.value=true;error.value='';try{const result=await retryMaterial(row.id,{onChange:value=>Object.assign(row,value)});applyMaterial(row,result);}catch(cause){row.status='failed';row.error=cause.message;error.value=cause.message;}finally{reading.value=false;}}
async function submit(){if(blocked.value||!question.value.trim()||materials.value.some(row=>row.status!=='ready'))return;busy.value=true;error.value='';try{const configured=mode.value==='task'||Object.keys(draft.inputs).length||draft.quality_requirements.trim()||draft.outputs.some(item=>item.path.trim()||item.expected||item.condition!=='exists');if(configured)await props.onTask({...buildRequirements({...draft,objective:question.value.trim()},{allowDefaults:true}),mode:mode.value,material_ids:materials.value.map(row=>row.id)});else await props.onSend(question.value.trim(),mode.value);question.value='';Object.assign(draft,blank());materials.value=[];requirementsOpen.value=false;await nextTick();if(input.value){input.value.style.height='';input.value.style.overflowY='hidden';}}catch(cause){error.value=cause.message;}finally{busy.value=false;}}
</script>
<template>
  <div class="composer-area">
    <TaskRequirementsForm v-show="requirementsOpen" :draft="draft" :disabled="blocked" @close="requirementsOpen=false" />
    <form class="composer" @submit.prevent="submit">
      <div class="composer-tools">
        <div class="composer-attachments">
          <button type="button" :disabled="blocked" title="添加文档、表格或文本资料；单份原文件最多 50 MB" @click="files.click()">添加文件</button>
          <input ref="files" class="attachment-input" type="file" multiple aria-label="选择输入资料" :disabled="blocked" @change="attach" />
          <div class="attachment-strip" aria-label="已添加的资料"><span v-for="row in materials" :key="row.id||row.filename" class="attachment-chip"><span :title="row.error||row.filename">{{row.filename}} · {{labels[row.status]||'待处理'}}</span><button v-if="row.status==='failed'&&row.retryable" type="button" :disabled="blocked" @click="retry(row)">重试</button><button type="button" :aria-label="`移除资料：${row.filename}`" :disabled="blocked" @click="removeMaterial(row)">×</button></span></div>
        </div>
        <button type="button" :disabled="blocked" :aria-expanded="requirementsOpen" @click="requirementsOpen=!requirementsOpen">任务要求</button>
      </div>
      <div class="composer-entry">
        <textarea id="message-input" ref="input" v-model="question" rows="1" aria-label="发送消息" placeholder="描述你的目标，或补充工作要求…" :disabled="blocked" @input="resizeInput" @keydown.enter="handleEnter" />
        <select id="processing-mode" v-model="mode" aria-label="意图模式" :title="modeDescription" :disabled="blocked"><option value="auto">自动</option><option value="chat">仅交流</option><option value="task">执行任务</option></select>
        <button type="submit" :disabled="blocked||!question.trim()||materials.some(row=>row.status!=='ready')">{{busy?'发送中…':reading?'解析中…':'发送'}}</button>
      </div>
      <p v-if="error" role="alert">{{error}}</p>
    </form>
  </div>
</template>
