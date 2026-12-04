import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile, writeFile, mkdtemp, rm} from 'node:fs/promises';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {join} from 'node:path';
import {JSDOM} from 'jsdom';
import {parse, compileScript} from '@vue/compiler-sfc';

test('conversation messages and inline actions operate independently of the task pane; splitter responds to drag and keyboard', async () => {
  const root = fileURLToPath(new URL('..', import.meta.url));
  const temp = await mkdtemp(join(root, 'node_modules/.harness-conversation-test-'));
  const dom = new JSDOM('<div id="app"></div>');
  for (const key of ['window','document','Element','SVGElement','Node']) globalThis[key] = key === 'window' ? dom.window : dom.window[key];
  let app;
  try {
    for (const name of ['ApprovalCard','TaskRequirementsForm','TaskControls','MessageList','SplitWorkspace']) {
      const {descriptor} = parse(await readFile(join(root, `src/components/${name}.vue`),'utf8'));
      let code = compileScript(descriptor, {id:name,inlineTemplate:true}).content;
      code = code.replace(/\.\/([A-Za-z]+)\.vue/g,'./$1.mjs')
        .replace(/\.\.\/([A-Za-z_]+\.js)/g,(_,file)=>pathToFileURL(join(root,'src',file)).href);
      await writeFile(join(temp, `${name}.mjs`), code);
    }
    const {createApp,nextTick,h,reactive} = await import('vue');
    const {default:MessageList} = await import(pathToFileURL(join(temp,'MessageList.mjs')).href);
    const {default:SplitWorkspace} = await import(pathToFileURL(join(temp,'SplitWorkspace.mjs')).href);
    const calls = [], inspected = [], downloads = [], stopped=[], revised=[];
    const request = {id:'q',turn_id:'t',run_id:'r',value:{type:'question',question:'请输入确认词'}};
    const props = reactive({turns:[{id:'t',run_id:'r',question:'完成工作',answer:'等待你的答复',status:'waiting'}],
      interactions:new Map([['t',[request]]]),onStop:async id=>stopped.push(id),onRevise:async(...args)=>revised.push(args),onDecide:async (...args)=>calls.push(args),onInspect:id=>inspected.push(id),onDownload:value=>downloads.push(value)});
    app = createApp({render:()=>h(MessageList,props)}); app.mount('#app');
    assert.equal(document.querySelectorAll('.user-message').length,1);
    assert.equal(document.querySelectorAll('.assistant-message').length,1);
    assert.equal(document.querySelectorAll('.message-turn').length,0);
    const input=document.querySelector('.approval-card input');
    input.value='USER_SELECTED'; input.dispatchEvent(new dom.window.Event('input',{bubbles:true})); await nextTick();
    [...document.querySelectorAll('button')].find(button=>button.textContent==='提交答复').click(); await nextTick();
    assert.equal(calls[0][0].id,request.id); assert.equal(calls[0][1],'USER_SELECTED');
    [...document.querySelectorAll('button')].find(button=>button.textContent==='查看任务进展').click();
    assert.deepEqual(inspected,['r']);
    props.turns[0].status='running'; await nextTick();
    assert.equal(document.querySelector('.approval-card'),null);
    [...document.querySelectorAll('button')].find(button=>button.textContent==='停止后续工作').click();await nextTick();await nextTick();
    assert.deepEqual(stopped,['t']);
    props.turns[0].status='succeeded'; props.turns[0].execution_summary={artifacts:[{path:'report.md'}]};
    props.turns[0].human_responses=[{id:5,request_type:'question',question:'请选择',decision:'USER_SELECTED'}]; await nextTick();
    props.turns[0].execution_summary.task_requirements={objective:'完成工作',outputs:[{path:'report.md',condition:'contains',expected:'资料边界'}],inputs:['source.csv']};await nextTick();
    assert.equal(document.querySelector('.question').textContent,'完成工作');
    assert.match(document.querySelector('.message-requirements').textContent,/report.md.*资料边界.*source.csv/s);
    assert.match(document.querySelector('.human-response').textContent,/USER_SELECTED/);
    document.querySelector('.delivery-attachments button').click();
    assert.deepEqual(downloads,[{runId:'r',path:'report.md'}]);
    [...document.querySelectorAll('button')].find(button=>button.textContent==='补充或调整要求').click();await nextTick();
    const goal=document.querySelector('.task-revision textarea');
    goal.value='新的完整目标';goal.dispatchEvent(new dom.window.Event('input',{bubbles:true}));await nextTick();
    [...document.querySelectorAll('button')].find(button=>button.textContent==='提交调整并重新执行').click();await nextTick();await nextTick();
    assert.equal(revised[0][0],'t');assert.equal(revised[0][1].objective,'新的完整目标');
    assert.equal(revised[0][1].outputs[0].path,'report.md');assert.equal(revised[0][2],true);
    props.turns = [
      {id:'old',run_id:'old-run',status:'succeeded',execution_summary:{artifacts:[{path:'原排期.md'}]}},
      {id:'new',run_id:'new-run',status:'succeeded',delivery_artifacts:[{path:'修订计划.md'}],
        execution_summary:{task_requirements:{outputs:[{path:'原排期.md'}]}}},
      {id:'cancelled',run_id:'cancelled-run',status:'cancelled',delivery_artifacts:[{path:'未验收.md'}]},
    ];
    await nextTick();
    const deliveryButtons = [...document.querySelectorAll('.delivery-attachments button')];
    assert.deepEqual(deliveryButtons.map(button => button.textContent.trim()), ['↓ 原排期.md','↓ 修订计划.md']);
    deliveryButtons.forEach(button => button.click());
    assert.deepEqual(downloads.slice(1), [
      {runId:'old-run',path:'原排期.md'}, {runId:'new-run',path:'修订计划.md'},
    ]);
    app.unmount();
    const splitProps=reactive({inspectorOpen:true});
    app=createApp({render:()=>h(SplitWorkspace,splitProps,{default:()=>h('section','对话'),inspector:()=>h('aside','任务')})}); app.mount('#app');
    const content=document.querySelector('.workspace-content'), divider=document.querySelector('[role=separator]');
    content.getBoundingClientRect=()=>({left:0,width:808}); Object.defineProperty(content,'clientWidth',{value:808});
    assert.equal(divider.getAttribute('aria-valuenow'),'50');
    divider.dispatchEvent(new dom.window.MouseEvent('pointerdown',{button:0,bubbles:true,clientX:400}));
    divider.dispatchEvent(new dom.window.MouseEvent('pointermove',{bubbles:true,clientX:560}));
    divider.dispatchEvent(new dom.window.MouseEvent('pointerup',{bubbles:true})); await nextTick();
    assert.equal(divider.getAttribute('aria-valuenow'),'70');
    splitProps.inspectorOpen=false; await nextTick();
    assert.equal(divider.style.display,'none');
    assert.equal(document.querySelector('.workspace-inspector').style.display,'none');
    assert.equal(content.style.gridTemplateColumns,'minmax(0,1fr)');
    splitProps.inspectorOpen=true; await nextTick();
    assert.equal(divider.getAttribute('aria-valuenow'),'70','reopening keeps resized width');
    divider.dispatchEvent(new dom.window.KeyboardEvent('keydown',{key:'Home',bubbles:true})); await nextTick();
    assert.equal(divider.getAttribute('aria-valuenow'),'50');
    app.unmount();
    await writeFile(join(temp,'states.mjs'), `import {reactive} from 'vue';
      export const calls=[];
      export const workspace=reactive({selectedConversation:{id:'retained',title:'保留会话'}, turns:[{id:'t',run_id:'r',question:'任务',status:'waiting'}],
        conversations:[],projection:{runs:new Map()},cursor:0,generation:1,refreshList:async()=>[],submit(){},submitTask(){},stop(){},revise(){}});
      export const authState={identity:true,resetIdentityState(){}};
      export const api=async url=>{calls.push(url); return url.startsWith('/runs/') ? {status:'waiting'} : {items:[]};};
      export const getRunEvents=async()=>[{id:1,type:'interrupt',data:{requests:[{id:'q',value:{type:'question',question:'请补充'}}]}}];
      export const getTokenEmail=()=> '账号'; export const downloadArtifact=async()=>{};`);
    await writeFile(join(temp,'Stub.mjs'), `import {h} from 'vue'; export default {render:()=>h('div')};`);
    const {descriptor:chat} = parse(await readFile(join(root,'src/views/ChatView.vue'),'utf8'));
    let chatCode=compileScript(chat,{id:'ChatView',inlineTemplate:true}).content
      .replace(/\.\.\/(auth_state|workspace_state|api)\.js/g,'./states.mjs')
      .replace(/\.\.\/components\/([A-Za-z]+)\.vue/g,(_,name)=>`./${['MessageList','SplitWorkspace'].includes(name)?name:'Stub'}.mjs`)
      .replace(/\.\.\/([A-Za-z_]+\.js)/g,(_,file)=>pathToFileURL(join(root,'src',file)).href);
    await writeFile(join(temp,'ChatView.mjs'),chatCode);
    const {default:ChatView}=await import(pathToFileURL(join(temp,'ChatView.mjs')).href);
    const state=await import(pathToFileURL(join(temp,'states.mjs')).href);
    app=createApp(ChatView); app.mount('#app');
    for(let i=0;i<8;i++){await Promise.resolve();await nextTick();}
    assert.ok(state.calls.includes('/runs/r'),'retained waiting turns load on mount without a new stream event');
    assert.match(document.querySelector('.approval-card').textContent,/请补充/);
  } finally {app?.unmount();dom.window.close();await rm(temp,{recursive:true,force:true});}
});
