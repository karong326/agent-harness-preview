import test from 'node:test';
import assert from 'node:assert/strict';
test('quota provider diagnostics become useful user copy',()=>{
  const text=publicTurnError("Error code: 403 - {'error': {'message': 'Free quota exhausted', 'id': 'internal-id', 'type': 'insufficient_quota'}}");
  assert.match(text,/模型服务.*额度/);
  assert.doesNotMatch(text,/403|internal-id|insufficient_quota/);
});
import {publicTurnAnswer, publicTurnError, shouldShowTurnError} from '../src/user_facing.js';

test('legacy connection and timeout errors explain action instead of raw English',()=>{
  assert.match(publicTurnError('Connection error.'),/模型 API 连接失败/);
  assert.match(publicTurnError('Request timed out.'),/超时/);
  assert.doesNotMatch(publicTurnError('Connection error.'),/Connection error/);
});

test('structured public diagnostics do not render private raw messages',()=>{
  const error={category:'model_connection',message:'模型 API 连接失败，本轮未完成。',action:'稍后重试；无需重新上传资料。',raw:'PRIVATE_KEY'};
  assert.match(publicTurnError(error),/无需重新上传/);
  assert.doesNotMatch(publicTurnError(error),/PRIVATE_KEY|object Object/);
});

test('historical generic failure does not tell users to change correct business requirements',()=>{
 assert.doesNotMatch(publicTurnAnswer('本轮任务未完成，请查看任务进展。你可以调整要求后重新提交。'),/调整要求/);
});

test('model access denial explains the blocker without exposing provider internals',()=>{
  const message=publicTurnError("Error code: 403 - {'code':'AccessDenied.Unpurchased','id':'private-id'}");
  assert.match(message,/模型.*拒绝访问/);
  assert.doesNotMatch(message,/private-id|403|Unpurchased|额度已耗尽/);
});

test('legacy internal errors are replaced by a stable user message', () => {
  const message = publicTurnError(
    'ValidationError 1 validation error for RouteDecision https://errors.pydantic.dev/2.13/v/model_type',
  );
  assert.equal(message, '这次请求没有完成，请稍后重试。');
  assert.doesNotMatch(message, /ValidationError|pydantic|RouteDecision/);
});

test('ordinary user-facing errors remain readable', () => {
  assert.equal(publicTurnError('请补充验收条件'), '请补充验收条件');
});

test('legacy internal error answers are sanitized before markdown rendering', () => {
  assert.equal(publicTurnAnswer('Harness 任务处理失败：ValidationError 详细内部信息'), '这次请求没有完成，请稍后重试。');
});

test('duplicate legacy answer and error copy is shown only once', () => {
  assert.equal(shouldShowTurnError('Harness 任务处理失败：ValidationError 详细内部信息', 'ValidationError 详细内部信息'), false);
  assert.equal(shouldShowTurnError('已完成结果', '请补充验收条件'), true);
});

test('a specific failed-turn answer suppresses a redundant generic error', () => {
  assert.equal(shouldShowTurnError(
    '这次请求没有完成。系统在整理任务要求时遇到问题，请稍后重试。',
    'ValidationError: RouteDecision reason too long',
  ), false);
});

test('legacy clarification keys are not exposed as user questions',()=>{
 assert.doesNotMatch(publicTurnAnswer('需要补充：delivery_files_and_verification_requirements'),/delivery_files/);
 assert.doesNotMatch(publicTurnAnswer('需要补充：交付文件与复核要求（请打开“任务要求”填写后提交）'),/任务要求/);
 assert.equal(publicTurnAnswer('需要补充：预算范围'),'需要补充：预算范围');
});

test('legacy planning recovery diagnostics stay out of the user reply',()=>{
  assert.equal(shouldShowTurnError('此前交付规划失败被错误显示为补充询问。','legacy_planning_failure'),false);
  assert.equal(publicTurnError('legacy_planning_failure'),'交付规划暂时失败，请重试原任务。');
});
