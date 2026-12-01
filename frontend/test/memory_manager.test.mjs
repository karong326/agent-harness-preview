import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile,writeFile,mkdtemp,rm} from 'node:fs/promises';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {join} from 'node:path';
import {JSDOM} from 'jsdom';
import {parse,compileScript} from '@vue/compiler-sfc';

test('account memory dialog saves edits with version, toggles, and deletes through authenticated API', async()=>{
  const root=fileURLToPath(new URL('..',import.meta.url));
  const temp=await mkdtemp(join(root,'node_modules/.memory-ui-test-'));
  const dom=new JSDOM('<div id="app"></div>');
  for(const key of ['window','document','Document','Element','SVGElement','Node'])globalThis[key]=key==='window'?dom.window:dom.window[key];
  let app;
  try {
    const source=await readFile(join(root,'src/components/MemoryManager.vue'),'utf8');
    const {descriptor}=parse(source);
    const code=compileScript(descriptor,{id:'memory',inlineTemplate:true}).content.replace('../api.js',pathToFileURL(join(root,'src/api.js')).href);
    await writeFile(join(temp,'MemoryManager.mjs'),code);
    const {createApp,nextTick}=await import('vue');
    const {default:Manager}=await import(pathToFileURL(join(temp,'MemoryManager.mjs')).href);
    let rows=[{id:'one',key:'manual:style',category:'preference',value:'Brief',status:'active',version:1}];
    const calls=[];
    const api=async(path,options={})=>{
      calls.push([path,options]);
      if(!options.method)return rows;
      if(options.method==='POST'){rows=[...rows,{id:'two',...options.body,key:'manual:'+options.body.key,version:1}];return rows.at(-1);}
      if(options.method==='DELETE'){rows=rows.filter(r=>r.id!=='one');return {};}
      rows=rows.map(r=>r.id==='one'?{...r,...options.body,version:r.version+1}:r);return rows[0];
    };
    app=createApp(Manager,{open:true,api});app.mount('#app');
    const flush=async()=>{for(let i=0;i<5;i++){await Promise.resolve();await nextTick();}};
    const button=text=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===text);
    await flush();
    button('编辑').click();await nextTick();
    const value=document.querySelector('textarea');value.value='Detailed';value.dispatchEvent(new dom.window.Event('input',{bubbles:true}));
    button('保存').click();await flush();
    assert.equal(calls.at(-2)[1].body.expected_version,1);
    assert.match(document.body.textContent,/Detailed/);
    button('停用').click();await flush();
    assert.equal(rows[0].status,'inactive');assert.equal(rows[0].version,3);
    button('删除').click();await flush();
    assert.match(calls.at(-2)[0],/expected_version=3/);
    assert.equal(rows.length,0);
    button('新建').click();await nextTick();
    const input=document.querySelector('input');input.value='language';input.dispatchEvent(new dom.window.Event('input',{bubbles:true}));
    const textarea=document.querySelector('textarea');textarea.value='Chinese';textarea.dispatchEvent(new dom.window.Event('input',{bubbles:true}));
    button('保存').click();await flush();assert.equal(rows[0].value,'Chinese');
  } finally {app?.unmount();dom.window.close();await rm(temp,{recursive:true,force:true});}
});
