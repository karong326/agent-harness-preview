import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile, writeFile, mkdtemp, rm} from 'node:fs/promises';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {join} from 'node:path';
import {JSDOM} from 'jsdom';
import {parse, compileScript} from '@vue/compiler-sfc';

test('closing task requirements preserves goal deliverables and uploaded text in the same conversation', async () => {
  const root = fileURLToPath(new URL('..', import.meta.url));
  const temp = await mkdtemp(join(root, 'node_modules/.harness-ui-test-'));
  const dom = new JSDOM('<div id="app"></div>');
  for (const key of ['window','document','Document','Element','SVGElement','Node']) globalThis[key] = key === 'window' ? dom.window : dom.window[key];
  let app;
  const originalFetch=globalThis.fetch;
  globalThis.fetch=async()=>new Response(JSON.stringify({id:"11111111-1111-4111-8111-111111111111",filename:"source.txt",status:"ready",input_path:"source.txt",content:"abc"}),{status:202});
  try {
    for (const name of ['TaskRequirementsForm','Composer']) {
      const source = await readFile(join(root, `src/components/${name}.vue`),'utf8');
      const {descriptor} = parse(source);
      let code = compileScript(descriptor, {id:name,inlineTemplate:true}).content;
      code = code.replace('./TaskRequirementsForm.vue','./TaskRequirementsForm.mjs')
        .replace('../task_requirements.js',pathToFileURL(join(root,'src/task_requirements.js')).href)
        .replace('../materials.js',pathToFileURL(join(root,'src/materials.js')).href);
      await writeFile(join(temp, `${name}.mjs`), code);
    }
    const {createApp,nextTick} = await import('vue');
    const {default:Composer} = await import(pathToFileURL(join(temp,'Composer.mjs')).href);
    const sent=[];
    let fail=true;
    app=createApp(Composer,{onSend:async(text,mode)=>{if(fail)throw new Error('暂时无法发送');sent.push([text,mode]);},onTask:async(body)=>{if(fail)throw new Error('暂时无法发送');sent.push(body);}});
    app.mount('#app');
    const button = text => [...document.querySelectorAll('button')].find(item=>item.textContent===text);
    button('任务要求').click(); await nextTick();
    const goal=document.querySelector('#message-input');
    goal.value='保留此目标'; goal.dispatchEvent(new dom.window.Event('input',{bubbles:true}));
    const output=document.querySelector('.deliverable-row input');
    output.value='retained.md'; output.dispatchEvent(new dom.window.Event('input',{bubbles:true}));
    const upload=document.querySelector('input[type=file]');
    Object.defineProperty(upload,'files',{value:[new File(['abc'],'source.txt',{type:'text/plain'})]});
    upload.dispatchEvent(new dom.window.Event('change',{bubbles:true}));
    for(let i=0;i<5;i++) {await Promise.resolve();await nextTick();}
    button('收起').click(); await nextTick();
    button('任务要求').click(); await nextTick();
    assert.equal(document.querySelector('#message-input').value,'保留此目标');
    assert.equal(document.querySelector('.deliverable-row input').value,'retained.md');
    assert.match(document.querySelector('.attachment-strip').textContent,/source.txt/);
    button('收起').click(); await nextTick();
    const message=document.querySelector('#message-input');
    assert.equal(message.rows,1,'the default composer is compact');
    Object.defineProperty(message,'scrollHeight',{configurable:true,value:180});
    message.value='第一行\n第二行'; message.dispatchEvent(new dom.window.Event('input',{bubbles:true})); await nextTick();
    assert.equal(message.style.height,'180px','input grows to fit multiline content');
    button('发送').click();
    for(let i=0;i<5;i++){await Promise.resolve();await nextTick();}
    assert.equal(message.value,'第一行\n第二行','failed sends retain the draft');
    fail=false;
    button('发送').click();
    for(let i=0;i<5;i++){await Promise.resolve();await nextTick();}
    assert.equal(sent[0].objective,'第一行\n第二行');
    assert.equal(sent[0].mode,'auto');
    assert.equal(sent[0].inputs['source.txt'],'abc');
    assert.equal(sent[0].outputs[0].path,'retained.md');
    assert.equal(message.value,'');
  } finally {
    globalThis.fetch=originalFetch; app?.unmount(); dom.window.close();
    await rm(temp,{recursive:true,force:true});
  }
});
