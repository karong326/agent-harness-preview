<script setup>
import {ref,watch} from 'vue';
import {createApi} from '../api.js';
const props=defineProps({open:Boolean,api:Function});
const emit=defineEmits(['close']);
const api=props.api || createApi();
const rows=ref([]),loading=ref(false),busy=ref(false),error=ref(''),editing=ref(null);
const draft=ref({key:'',category:'preference',value:'',status:'active'});
let generation=0;
async function load(){
  const current=++generation;loading.value=true;error.value='';
  try {const items=await api('/api/account/memories');if(current===generation)rows.value=items;}
  catch(e){if(current===generation)error.value=e.message;}
  finally {if(current===generation)loading.value=false;}
}
watch(()=>props.open,open=>{if(open){editing.value=null;load();}else{generation++;rows.value=[];editing.value=null;}},{immediate:true});
function edit(item){
  editing.value=item || {};
  draft.value=item?{key:item.key.replace(/^manual:/,''),category:item.category,value:item.value,status:item.status}:{key:'',category:'preference',value:'',status:'active'};
  error.value='';
}
async function mutate(operation){
  if(busy.value)return;
  busy.value=true;error.value='';
  try{await operation();editing.value=null;await load();}
  catch(e){error.value=e.message;}
  finally{busy.value=false;}
}
function save(){
  if(!draft.value.key.trim()||!draft.value.value.trim()){error.value='请填写名称和内容';return;}
  return mutate(()=>editing.value.id
    ?api(`/api/account/memories/${editing.value.id}`,{method:'PATCH',body:{expected_version:editing.value.version,category:draft.value.category,value:draft.value.value,status:draft.value.status}})
    :api('/api/account/memories',{method:'POST',body:{...draft.value}}));
}
function toggle(item){return mutate(()=>api(`/api/account/memories/${item.id}`,{method:'PATCH',body:{expected_version:item.version,status:item.status==='active'?'inactive':'active'}}));}
function remove(item){return mutate(()=>api(`/api/account/memories/${item.id}?expected_version=${item.version}`,{method:'DELETE'}));}
function close(){if(!busy.value)emit('close');}
</script>

<template>
  <div v-if="open" class="memory-overlay" @click.self="close" @keydown.esc="close">
    <section class="memory-dialog" role="dialog" aria-modal="true" aria-labelledby="memory-title" tabindex="-1">
      <header><div><h2 id="memory-title">偏好与长期记忆</h2><p>在这里保存的设置仅属于当前账号，启用后会用于后续对话。修改由你确认保存。</p></div><button type="button" :disabled="busy" aria-label="关闭偏好与长期记忆" @click="close">关闭</button></header>
      <p v-if="error" class="memory-error" role="alert">{{error}}</p>
      <p v-if="loading" role="status">正在读取…</p>
      <form v-if="editing" @submit.prevent="save">
        <label>名称<input v-model="draft.key" maxlength="113" :disabled="!!editing.id || busy" required placeholder="例如：回答语言"></label>
        <label>类型<select v-model="draft.category" :disabled="busy"><option value="preference">用户偏好</option><option value="long_term">长期记忆</option></select></label>
        <label>内容<textarea v-model="draft.value" maxlength="4000" :disabled="busy" rows="5" required placeholder="填写希望在后续对话中使用的信息"></textarea></label>
        <label class="memory-enabled"><input type="checkbox" :checked="draft.status==='active'" :disabled="busy" @change="draft.status=$event.target.checked?'active':'inactive'">启用</label>
        <footer><button type="button" :disabled="busy" @click="editing=null">取消</button><button type="submit" :disabled="busy">{{busy?'保存中…':'保存'}}</button></footer>
      </form>
      <template v-else>
        <div class="memory-toolbar"><button :disabled="busy || loading" @click="edit(null)">新建</button><button :disabled="busy || loading" @click="load">刷新</button></div>
        <p v-if="!loading && !rows.length" class="memory-empty">尚未保存偏好或长期记忆。</p>
        <ul class="memory-list"><li v-for="item in rows" :key="item.id"><div class="memory-item-title"><strong>{{item.key.replace(/^manual:/,'')}}</strong><span>{{item.category==='preference'?'用户偏好':'长期记忆'}} · {{item.status==='active'?'已启用':'已停用'}}</span></div><p>{{item.value}}</p><div class="memory-actions"><button :disabled="busy" @click="edit(item)">编辑</button><button :disabled="busy" @click="toggle(item)">{{item.status==='active'?'停用':'启用'}}</button><button :disabled="busy" @click="remove(item)">删除</button></div></li></ul>
      </template>
    </section>
  </div>
</template>

<style scoped>
.memory-overlay{position:fixed;inset:0;z-index:1000;display:grid;place-items:center;background:rgba(8,15,30,.55);padding:24px}.memory-dialog{width:min(680px,100%);max-height:85vh;overflow:auto;background:var(--panel,#fff);color:var(--text,#182237);border:1px solid var(--border,#dce1ea);border-radius:18px;padding:24px;box-shadow:0 20px 80px #0003}.memory-dialog header{display:flex;gap:20px;align-items:flex-start;justify-content:space-between}.memory-dialog h2{margin:0;font-size:21px}.memory-dialog header p{font-size:13px;line-height:1.65;color:var(--muted,#667085)}.memory-dialog button{border:1px solid var(--border,#dce1ea);border-radius:8px;padding:7px 12px;background:var(--panel,#fff);color:inherit;cursor:pointer;white-space:nowrap}.memory-dialog button:disabled{opacity:.5;cursor:wait}.memory-toolbar,.memory-actions,footer{display:flex;gap:8px}.memory-toolbar{margin:12px 0}.memory-list{list-style:none;padding:0;margin:0}.memory-list li{padding:16px 0;border-top:1px solid var(--border,#dce1ea)}.memory-item-title{display:flex;flex-wrap:wrap;gap:10px;align-items:center}.memory-item-title span,.memory-empty{font-size:13px;color:var(--muted,#667085)}.memory-list p{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.65}.memory-dialog label{display:grid;gap:7px;margin:14px 0;font-size:14px}.memory-dialog input,.memory-dialog select,.memory-dialog textarea{width:100%;box-sizing:border-box;background:var(--panel,#fff);color:inherit;border:1px solid var(--border,#dce1ea);border-radius:8px;padding:10px;font:inherit}.memory-dialog textarea{resize:vertical}.memory-dialog .memory-enabled{display:flex;align-items:center}.memory-enabled input{width:auto}footer{justify-content:flex-end}.memory-error{color:#b42318;background:#fee4e2;padding:10px;border-radius:8px}@media(max-width:600px){.memory-overlay{padding:12px}.memory-dialog{padding:18px}.memory-dialog header{gap:10px}}
</style>
