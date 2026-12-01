import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile, writeFile, mkdtemp, rm} from 'node:fs/promises';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {join} from 'node:path';
import {JSDOM} from 'jsdom';
import {parse, compileScript} from '@vue/compiler-sfc';

test('admin screen preserves draft across tabs, shows save conflict and confirms deletion scope', async () => {
  const root = fileURLToPath(new URL('..', import.meta.url));
  const temp = await mkdtemp(join(root, 'node_modules/.admin-ui-test-'));
  const dom = new JSDOM('<div id="app"></div>', {url: 'http://localhost'});
  for (const key of ['window', 'document', 'Document', 'Element', 'SVGElement', 'Node', 'sessionStorage']) globalThis[key] = key === 'window' ? dom.window : dom.window[key];
  sessionStorage.setItem('harness.jwt', 'admin');
  let app;
  const calls = [], confirmations = [];
  globalThis.__adminTestApi = async (path, options) => {
    calls.push([path, options]);
    if (options?.method === 'PUT') throw Object.assign(new Error('conflict'), {status: 409});
    if (path.includes('access-users')) return {items: [{id: 'one', email: 'visitor', enabled: true, conversation_count: 2}], total: 51, offset: 0};
    return {version: 'v1', items: [{key: 'system', label: '系统提示词', content: 'original', default_content: 'default'}]};
  };
  window.confirm = text => { confirmations.push(text); return false; };
  try {
    await writeFile(join(temp, 'auth.mjs'), 'export const api = (...args) => globalThis.__adminTestApi(...args); export const authState = {identity:{role:"admin"}};');
    await writeFile(join(temp, 'router.mjs'), 'export const useRouter = () => ({replace:async()=>{}}); export const onBeforeRouteLeave = () => {};');
    const source = await readFile(join(root, 'src/views/AdminView.vue'), 'utf8');
    const {descriptor} = parse(source);
    let code = compileScript(descriptor, {id: 'admin-test', inlineTemplate: true}).content;
    for (const module of ['api', 'admin_state']) code = code.replace(`../${module}.js`, pathToFileURL(join(root, `src/${module}.js`)).href);
    code = code.replace('../auth_state.js', './auth.mjs').replace('vue-router', './router.mjs');
    await writeFile(join(temp, 'Admin.mjs'), code);
    const {createApp, nextTick} = await import('vue');
    const {default: Admin} = await import(pathToFileURL(join(temp, 'Admin.mjs')).href);
    app = createApp(Admin); app.mount('#app');
    const flush = async () => { for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick(); } };
    const button = text => [...document.querySelectorAll('button')].find(b => b.textContent.trim() === text);
    await flush();
    const textarea = document.querySelector('textarea'); textarea.value = 'my draft'; textarea.dispatchEvent(new window.Event('input', {bubbles: true})); await nextTick();
    button('保存配置').click(); await flush();
    assert.equal(document.querySelector('textarea').value, 'my draft'); assert.match(document.body.textContent, /当前编辑已保留/);
    button('访问令牌用户').click(); await flush();
    assert.equal(document.querySelectorAll('nav button').length, 2);
    assert.match(document.body.textContent, /第 1 \/ 2 页/);
    button('删除').click(); button('清空全部访问令牌用户').click();
    assert.match(confirmations[0], /全部会话、资料和记忆/); assert.match(confirmations[1], /所有分页/);
    assert.equal(calls.filter(([, options]) => options?.method === 'DELETE').length, 0);
    [...document.querySelectorAll('nav button')][0].click(); await flush();
    assert.equal(document.querySelector('textarea').value, 'my draft');
    const event = new window.Event('beforeunload', {cancelable: true}); window.dispatchEvent(event); assert.equal(event.defaultPrevented, true);
    button('填入默认内容').click(); await flush(); assert.equal(document.querySelector('textarea').value, 'default');
    assert.equal(calls.filter(([, options]) => options?.method === 'PUT').length, 1);
  } finally { app?.unmount(); dom.window.close(); delete globalThis.__adminTestApi; await rm(temp, {recursive: true, force: true}); }
});
