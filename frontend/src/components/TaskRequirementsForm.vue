<script setup>
import {ref} from 'vue';
import {buildRequirements} from '../task_requirements.js';
const props=defineProps({disabled:Boolean,draft:{type:Object,required:true}});
const emit=defineEmits(['close']);
const error=ref('');
function save(){if(props.disabled)return;error.value='';try{buildRequirements({...props.draft,objective:'检查要求'},{allowDefaults:true});emit('close');}catch(cause){error.value=cause.message;}}
</script>
<template>
<section class="task-requirements" aria-label="任务要求">
  <header><h2>任务要求（选填）</h2><button type="button" :disabled="disabled" @click="emit('close')">收起</button></header>
  <p class="task-help">在下方消息中描述目标。这里可补充交付文件、复核条件和工作约束；未填写的部分由系统整理。意图模式优先：选择“仅交流”时不会执行任务。</p>
  <form @submit.prevent="save"><fieldset :disabled="disabled">
    <div class="deliverable-heading"><h3>交付文件与复核条件</h3><button type="button" :disabled="draft.outputs.length>=20" @click="draft.outputs.push({path:'',condition:'auto',expected:''})">添加交付文件</button></div>
    <section v-for="(item,index) in draft.outputs" :key="index" class="deliverable-row" :aria-label="`交付文件 ${index+1}`">
      <div class="deliverable-fields"><label>文件名<input v-model="item.path" maxlength="240" placeholder="选填，例如 summary.md" /></label><label>复核方式<select v-model="item.condition"><option value="auto">自动</option><option value="exists">文件存在</option><option value="contains">包含指定文本</option><option value="exact">精确内容</option><option value="valid_json">有效 JSON</option></select></label><button type="button" @click="draft.outputs.splice(index,1)">移除这项交付要求</button></div>
      <label v-if="['contains','exact'].includes(item.condition)">{{item.condition==='exact'?'精确内容（保留空格与换行）':'需要包含的文本'}}<textarea v-model="item.expected" rows="2" maxlength="2000" /></label>
    </section>
    <label>补充约束<textarea v-model="draft.quality_requirements" rows="2" maxlength="4000" placeholder="选填：表达方式、资料边界、质量要求或其他约束" /></label>
    <p class="task-help">自动：按文件格式选择基础检查，并结合目标复核内容。其他选项是额外的明确条件，不会替代内容复核。输入资料可在消息框上方添加或移除。</p>
    <p v-if="error" role="alert" class="form-error">{{error}}</p><button class="task-submit" type="submit">保存要求</button>
  </fieldset></form>
</section>
</template>
