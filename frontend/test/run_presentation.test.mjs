import test from 'node:test';
import assert from 'node:assert/strict';
import {presentRun} from '../src/run_presentation.js';

test('calendar checks show the actual file and business check',()=>{
 const view=presentRun({run:{checks:[{check:'日期范围核对：家人版.md',passed:true}]}});
 assert.equal(view.checks[0].title,'家人版.md · 行程日期');
});

test('program constraints display their business topic',()=>{
 const view=presentRun({run:{checks:[{check:'constraint:预算余额',passed:false}]}});
 assert.equal(view.checks[0].title,'预算余额');
});
test('document loading checks identify the actual file rather than an anonymous check number',()=>{
 const view=presentRun({run:{checks:[{check:'document:loaded:agenda.docx',passed:true}]}});
 assert.equal(view.checks[0].title,'agenda.docx · 内容加载');
});
test('self-reported completion is pending review while a task waits',()=>{
 const view=presentRun({detail:{status:'waiting'},run:{todos:[{content:'Write report',status:'completed'}]}});
 assert.equal(view.todos[0].status,'待复核');
});
test('declared delivery excludes intermediate artifacts in inspector',()=>{
 const view=presentRun({detail:{status:'succeeded',task:{checks:[{path:'final.md'}]},artifacts:[{path:'final.md'},{path:'draft.md'}]}});
 assert.deepEqual(view.artifacts,[{path:'final.md'}]);
});

test('public run presentation contains progress and outputs without engine fields', () => {
  const result = presentRun({
    detail: {status: 'succeeded', run_id: 'secret-run', artifacts: [{path: 'report.md'}]},
    run: {
      phase: 'reviewing', activeAction: {tool: 'private_tool'},
      todos: [{content: '整理结果', status: 'completed'}],
      checks: [{name: '1:sha256:private', passed: true}],
      review: {private: 'json'}, events: [{type: 'tool_end'}],
    },
  });
  assert.equal(result.status, '已完成');
  assert.equal(result.phase, '任务已完成');
  assert.deepEqual(result.todos, [{title: '整理结果', status: '已完成'}]);
  assert.deepEqual(result.checks, [{title: '复核项目 1', status: '已通过'}]);
  assert.deepEqual(result.artifacts, [{path: 'report.md'}]);
  assert.doesNotMatch(JSON.stringify(result), /secret-run|private_tool|private|tool_end|sha256/);
});

test('public run presentation uses stable labels for waiting and failed states', () => {
  assert.equal(presentRun({detail: {status: 'waiting'}}).status, '等待处理');
  assert.equal(presentRun({detail:{status:'waiting'},run:{phase:'executing'}}).phase, '等待你的处理');
  assert.equal(presentRun({detail: {status: 'failed_acceptance'}}).status, '复核未通过');
  const rejected = presentRun({
    detail: {status: 'failed', artifacts: [{path: '.harness/run-context.json'}]},
    run: {phase: 'executing'},
  });
  assert.equal(rejected.phase, '任务未完成');
  assert.deepEqual(rejected.artifacts, []);
});

test('verification titles identify deliverables without exposing check internals', () => {
  const result = presentRun({detail: {status:'succeeded', task:{checks:[{path:'result.txt',kind:'sha256'}]}},
    run:{checks:[{name:'1:sha256:result.txt',passed:true}]}});
  assert.deepEqual(result.checks, [{title:'result.txt · 精确内容',status:'已通过'}]);
});

test('input materials are not shown as delivery unless explicitly checked as outputs', () => {
  const detail={status:'succeeded',task:{inputs:{'source.csv':'data'},checks:[{path:'report.md'}]},
    artifacts:[{path:'source.csv'},{path:'report.md'}]};
  assert.deepEqual(presentRun({detail}).artifacts,[{path:'report.md'}]);
  detail.task.checks.push({path:'source.csv'});
  assert.equal(presentRun({detail}).artifacts.length,2);
});

test('current verification shows the latest result per check while history stays intact',()=>{
  const checks=[{check:'1:exists:decision.md',passed:false},{check:'1:exists:decision.md',passed:true}];
  const result=presentRun({detail:{task:{checks:[{path:'decision.md',kind:'exists'}]}},run:{checks}});
  assert.deepEqual(result.checks,[{title:'decision.md · 文件存在',status:'已通过'}]);
  assert.equal(checks.length,2);
});
test('verification title resolves the contract index rather than arrival order',()=>{
  const result=presentRun({detail:{task:{checks:[{path:'first.txt',kind:'exists'},{path:'second.txt',kind:'sha256'}]}},
    run:{checks:[{check:'2:sha256:second.txt',passed:true}]}});
  assert.equal(result.checks[0].title,'second.txt · 精确内容');
});


test('numeric reconciliation identifies the actual deliverable rather than a generic index',()=>{
 const result=presentRun({run:{checks:[{check:'numeric:1:costs.csv',passed:false}]}});
 assert.deepEqual(result.checks,[{title:'costs.csv · 数值对账',status:'未通过'}]);
});


test('table structure labels name the deliverable and validation scope',()=>{
 const result=presentRun({run:{checks:[{check:'table:structure:costs.csv',passed:false}]}});
 assert.deepEqual(result.checks,[{title:'costs.csv · 表格格式',status:'未通过'}]);
});


test('reviewer outage is distinct from an observed content defect',()=>{
 const result=presentRun({detail:{status:'failed_acceptance',review_retryable:true}});
 assert.equal(result.status,'复核未完成');
 assert.match(result.phase,/保留/);
 assert.equal(presentRun({detail:{status:'failed_acceptance',review_retryable:false}}).status,'复核未通过');
});

test('source units use a readable check label',()=>{
 const result=presentRun({run:{checks:[{check:'table:source_units:费用.csv',passed:false}]}});
 assert.equal(result.checks[0].title,'费用.csv · 来源单位');
});

test('final review replaces obsolete coverage failures and names independent numeric checks',()=>{
 const history=[{check:'numeric:coverage:cost.csv',passed:false}];
 const findings=[{check:'numeric:1:cost.csv',passed:true,evidence:JSON.stringify({purpose:'逐项单价与数量'})},
   {check:'numeric:2:cost.csv',passed:true,evidence:JSON.stringify({purpose:'基础费用合计'})},
   {check:'rubric',passed:true}];
 const view=presentRun({run:{checks:history,review:{findings}}});
 assert.equal(view.checks.length,3);
 assert.ok(view.checks.every(c=>c.status==='已通过'));
 assert.match(view.checks[0].title,/逐项单价与数量/);
 assert.match(view.checks[1].title,/基础费用合计/);
 assert.equal(view.checks[2].title,'内容复核');
 assert.equal(history.length,1);
});

test('preserved originals are not relabeled as existence of new outputs',()=>{
 const view=presentRun({detail:{task:{checks:[{kind:'exists',path:'new.docx'},{kind:'exists',path:'new.xlsx'}]}},
  run:{checks:[{check:'保持文件不变：old.txt',passed:true},{check:'保持文件不变：old.csv',passed:true},
    {check:'1:exists:new.docx',passed:true},{check:'2:exists:new.xlsx',passed:true}]}});
 assert.deepEqual(view.checks.map(c=>c.title),['old.txt · 保持不变','old.csv · 保持不变','new.docx · 文件存在','new.xlsx · 文件存在']);
});

test('successful basic checks cannot conceal unavailable content review',()=>{
 const view=presentRun({run:{checks:[{check:'1:exists:report.md',passed:true}],review:{findings:[
  {check:'1:exists:report.md',passed:true},{check:'rubric',passed:false,feedback:'reviewer error: internal schema error',
    evidence:JSON.stringify({category:'review_protocol',message:'内容复核未返回有效结果。',action:'已有文件保留，可仅重试复核。'})}]}}});
 assert.equal(view.checks.at(-1).title,'内容复核');
 assert.equal(view.checks.at(-1).status,'未完成');
 assert.match(view.checks.at(-1).detail,/已有文件保留/);
 assert.doesNotMatch(JSON.stringify(view.checks),/schema|rubric|reviewer error/);
});
