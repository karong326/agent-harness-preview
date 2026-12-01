import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {parse} from '@vue/compiler-sfc';
import {compile} from '@vue/compiler-dom';
import * as Vue from 'vue';

test('the chat template inspect event invokes the inspector with the selected run', async () => {
  const {descriptor} = parse(await readFile(new URL('../src/views/ChatView.vue', import.meta.url), 'utf8'));
  const render = new Function('Vue', compile(descriptor.template.content).code)({...Vue, resolveComponent: name => name});
  const calls = [];
  const context = {workspace:{selectedConversation:{id:'conversation'}, conversations:[], turns:[], generation:1, submit(){},submitTask(){},stop(){},revise(){}},
    inspector:{inspect:(id)=>calls.push(id), selectedRunId:'', open:false, decide(){}}, accountLabel:'账号', inspectorOpen:false, memoryOpen:false,
    interactions:{requests:new Map(), errors:new Map(), decide(){}}, api(){}, refreshInteractions(){}, splitLayout:{reset(){}},
    researchItems:[],researchError:'',currentRun:null,selectedTurn:null,approvals:[],create(){},remove(){},logout(){},download(){},inspectTurn(){},inspectTask:(id)=>{calls.push(id);context.inspectorOpen=true;}};
  const nodes = [];
  const walk = node => {if (!node || typeof node !== 'object') return; nodes.push(node); if(Array.isArray(node.children)) node.children.forEach(walk);
    else if(node.children && typeof node.children === 'object') Object.values(node.children).filter(value=>typeof value==='function').forEach(slot=>slot().forEach(walk));};
  walk(render(context, []));
  const messages = nodes.find(node => node.type === 'MessageList');
  assert.ok(messages);
  messages.props.onInspect('selected-run');
  assert.deepEqual(calls, ['selected-run']);
  assert.equal(context.inspectorOpen,true);
});
