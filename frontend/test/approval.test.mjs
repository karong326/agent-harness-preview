import test from 'node:test';
import assert from 'node:assert/strict';
import {normalizeApprovalPreview, approvalKey, restorePendingApprovals, approvalPresentation} from '../src/approval.js';

test('batch archive displays exact targets and a bounded approval action',()=>{
  const view=approvalPresentation({type:'tool_approval',tool:'archive_files',approval_preview:{
    title:'批量归档文件（2份）',warning:'本次批准仅覆盖所列文件及当前内容。',
    items:[{title:'旧稿甲.md（指纹 abc）'},{title:'旧稿乙.md（指纹 def）'}]}});
  assert.equal(view.items.length,2);
  assert.match(view.notice,/仅覆盖/);
  assert.equal(view.actions[0].label,'批准本批归档');
  assert.deepEqual(view.actions.map(action=>action.decision),['approve','reject']);
});

test('approval preview preserves text and rejects script URLs', () => {
  const preview = normalizeApprovalPreview({title: '<img src=x>', items: [
    {title: '候选', url: 'javascript:alert(1)'},
    {title: '来源', url: 'https://example.test/item'},
  ]});
  assert.equal(preview.title, '<img src=x>');
  assert.equal(preview.items[0].href, null);
  assert.equal(preview.items[0].url, 'javascript:alert(1)');
  assert.equal(preview.items[1].href, 'https://example.test/item');
  assert.equal(approvalKey('turn-1', 'request-1'), 'turn-1:request-1');
});

test('generic approval metadata becomes readable instead of blank bullets', () => {
  const preview = normalizeApprovalPreview({title: '确认工具操作', items: [
    {name: 'path', type: 'string', size: 18},
    {name: 'overwrite', type: 'boolean'},
  ]});
  assert.deepEqual(preview.items.map(item => item.title), [
    'path：文本（18 字）', 'overwrite：布尔值',
  ]);
});

test('pending approval is restored only when the Run still waits', () => {
  const events = [{type: 'interrupt', data: {requests: [{id: 'ask-1', value: {type: 'question', question: '预算？'}}]}}];
  assert.deepEqual(restorePendingApprovals(events, 'turn-1', 'run-1', 'waiting').map(item => item.id), ['ask-1']);
  assert.deepEqual(restorePendingApprovals(events, 'turn-1', 'run-1', 'succeeded'), []);
});

test('uncertain execution asks for retry or skip instead of ordinary approval', () => {
  const value = approvalPresentation({type:'uncertain_execution', tool:'private_tool',message:'internal hint'});
  assert.deepEqual(value.actions.map(action => action.decision), ['retry','skip']);
  assert.match(value.notice, /重复执行/);
  assert.doesNotMatch(JSON.stringify(value), /private_tool|internal hint/);
  assert.equal(approvalPresentation({type:'question',question:'请确认'}).title, '需要你的答复');
  assert.deepEqual(approvalPresentation({type:'unknown'}).actions, []);
  assert.deepEqual(approvalPresentation({type:'tool_approval'}).actions.map(action => action.decision), ['approve','reject']);
});


test('review outage provides retry controls instead of asking for business input',()=>{
 const value=approvalPresentation({type:'review_retry'});
 assert.equal(value.title,'内容复核失败');
 assert.deepEqual(value.actions.map(a=>a.decision),['retry','stop']);
});
