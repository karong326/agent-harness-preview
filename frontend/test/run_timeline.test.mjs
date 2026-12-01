import test from 'node:test';
import assert from 'node:assert/strict';

test('table column errors show the concrete direction without leaking raw row values',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'tool_start',data:{tool:'write_spreadsheet',call_id:'bad',args:{path:'费用.csv'}}},
  {id:2,type:'tool_end',data:{tool:'write_spreadsheet',call_id:'bad',failed:true,
    result:{content:'ValueError: rows第2行有32列，headers要求33列。private-values'}}}
 ]);
 assert.match(JSON.stringify(rows),/第2行有32列.*33列.*现有文件未修改/);
 assert.doesNotMatch(JSON.stringify(rows),/private-values/);
});

test('local replacement has a Chinese title and reports only actual receipt',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'tool_start',data:{tool:'replace_text',call_id:'edit',args:{path:'报告.md',old_text:'private-old',new_text:'private-new'}}},
  {id:2,type:'tool_end',data:{tool:'replace_text',call_id:'edit',failed:false,
    result:{content:JSON.stringify({replacements:1,bytes:1200,sha256:'hash'})}}}
 ]);
 assert.match(rows[0].title,/修改 报告.md/);
 assert.match(JSON.stringify(rows),/局部修改1处/);
 assert.doesNotMatch(JSON.stringify(rows),/private-old|private-new/);
});

test('human state sync and bound program checks have business-readable details',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'work_state_sync',data:{detail:'正在合并答复'}},
  {id:2,type:'work_contract_updated',data:{}},
  {id:3,type:'check_result',data:{check:'constraint:预算余额',passed:false,
    evidence:JSON.stringify({target:'200',references:['900','670'],unit:'元'}),feedback:'余额应修正'}}
 ]);
 assert.equal(rows.length,3);
 assert.match(rows[1].details.join(' '),/原任务/);
 assert.equal(rows[2].title,'预算余额：未通过');
 assert.match(rows[2].details.join(' '),/900.*670/);
 assert.doesNotMatch(rows[2].title,/constraint/);
});

test('source overrides expose old and effective values without claiming the source was edited',()=>{
 const rows=projectRunTimeline([{id:1,type:'source_values_updated',data:{updates:[
  {table:'报价.csv',column:'数量',where:{项目:'午餐'},base_value:'8',value:'10',revision:2,quote:'人数改成10人'}]}}]);
 assert.equal(rows.length,1);
 assert.match(rows[0].title,/生效数值/);
 assert.match(rows[0].details.join(' '),/8.*10/);
 assert.match(rows[0].details.join(' '),/原始资料保留/);
});

test('one batch archive displays all actual recovery receipts as one operation',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'tool_start',data:{tool:'archive_files',call_id:'x',args:{paths:['甲.md','乙.md']}}},
  {id:2,type:'tool_end',data:{tool:'archive_files',call_id:'x',failed:false,
   result:{content:JSON.stringify([{type:'text',text:JSON.stringify({archived:[
    {path:'甲.md',recovery_id:'first'},{path:'乙.md',recovery_id:'second'}]})}])}}},
 ]);
 assert.equal(rows.length,1);
 assert.match(rows[0].title,/批量归档.*2份/);
 assert.match(rows[0].outcome,/甲.md.*first.*乙.md.*second/);
});

test('missing write target explains the pre-write rejection without exposing tool arguments',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'tool_start',data:{tool:'write_spreadsheet',call_id:'x',args:{}}},
  {id:2,type:'tool_end',data:{tool:'write_spreadsheet',call_id:'x',failed:true,
   result:{content:"Error invoking tool with PRIVATE_ROWS and error:\n path: Field required\n Please fix"}}},
 ]);
 assert.match(rows[0].outcome,/缺少目标文件名.*写入前已拒绝/);
 assert.doesNotMatch(JSON.stringify(rows),/PRIVATE_ROWS|Field required/);
});

test('frozen work requirements expose user scope without internal identifiers',()=>{
 const rows=projectRunTimeline([{id:99,type:'work_contract_frozen',data:{revision:2,requirements:['保留预算汇总'],
   files:{'安排.docx':{mode:'preserve'},'费用.xlsx':{mode:'modify'}}}}]);
 assert.equal(rows.length,1);
 assert.match(rows[0].details.join(' '),/保留预算汇总/);
 assert.match(rows[0].details.join(' '),/保持不变：安排.docx/);
 assert.match(rows[0].details.join(' '),/允许修改：费用.xlsx/);
 assert.doesNotMatch(JSON.stringify(rows),/work_contract|req-/);
});

test('workbook arithmetic aggregates native worksheet evidence instead of showing zero',()=>{
 const rows=projectRunTimeline([{id:1,type:'check_result',data:{check:'table:arithmetic:费用.xlsx',passed:false,evidence:JSON.stringify({sheets:[
  {sheet:'明细',checked_rows:5,unknown_rows:[7],errors:[]},
  {sheet:'补充',checked_rows:2,errors:[{row:3,quantity:'2',unit_price:'4',subtotal:'9',expected:'8'}]}
 ]})}}]);
 assert.match(rows[0].details.join(' '),/已核算 7 行明细/);
 assert.match(rows[0].details.join(' '),/补充.*第 3 行/);
 assert.doesNotMatch(rows[0].details.join(' '),/已核算 0/);
});

test('connection failures expose direction and action without raw backend details',()=>{
 const rows=projectRunTimeline([{id:1,type:'model_call_failed',time:'failed',data:{stage:'summarization',category:'model_connection',message:'模型 API 连接失败，本轮未完成。',action:'请检查代理后重试。',cause_types:['PRIVATE_DETAIL']}}]);
 assert.equal(rows[0].title,'模型请求未完成');
 assert.match(rows[0].details.join(' '),/整理已有工作信息.*模型 API 连接失败.*代理/);
 assert.doesNotMatch(JSON.stringify(rows),/PRIVATE_DETAIL/);
});

test('calendar computation presents date and actual weekday',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'tool_start',time:'begin',data:{tool:'calendar_date',call_id:'calendar',args:{iso_date:'2026-10-17'}}},
  {id:2,type:'tool_end',time:'finish',data:{tool:'calendar_date',call_id:'calendar',result:{content:JSON.stringify({date:'2026-10-17',weekday:'星期六'})}}},
 ]);
 assert.equal(rows[0].operation,'核对日期 2026-10-17');
 assert.match(rows[0].outcome,/星期六/);
});
test('MCP file operations expose purpose and actual bounded outcomes',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'tool_start',time:'begin',data:{tool:'find_in_files',call_id:'search',args:{query:'成都'}}},
  {id:2,type:'tool_end',time:'finish',data:{tool:'find_in_files',call_id:'search',result:{content:[{type:'text',text:JSON.stringify({matches:[{path:'trip.md',line:2,text:'成都'}],truncated:true})}]}}},
  {id:3,type:'tool_start',time:'begin',data:{tool:'archive_file',call_id:'archive',args:{path:'draft.md'}}},
  {id:4,type:'tool_end',time:'finish',data:{tool:'archive_file',call_id:'archive',result:{content:JSON.stringify({path:'draft.md',recovery_id:'1234',recoverable:true})}}},
 ]);
 assert.match(rows[0].operation,/查找文件内容：成都/);
 assert.match(rows[0].method,/预算/);
 assert.match(rows[0].outcome,/1 处匹配.*结果不完整/);
 assert.equal(rows[0].finished_at,'finish');
 assert.match(rows[1].outcome,/可恢复.*1234/);
 assert.doesNotMatch(JSON.stringify(rows),/扩展操作/);
});
test('review presentation preserves filenames while hiding framework evidence fields',()=>{
 const rows=projectRunTimeline([{id:1,type:'review_result',data:{passed:true,findings:[{check:'rubric',passed:true,evidence:JSON.stringify({findings:[{check:'exists:audit_explanation.md',passed:true,evidence:'artifact_content.audit_explanation.md contains the result'}]})}]}}]);
 assert.match(JSON.stringify(rows),/audit_explanation\.md/);
 assert.doesNotMatch(JSON.stringify(rows),/artifact_content/);
});
test('cancelled completion closes pending human operation and records real stop',()=>{
  const rows=projectRunTimeline([
    {id:1,type:'tool_start',time:'start',data:{call_id:'ask',tool:'ask_user',args:{}}},
    {id:2,type:'cancel_requested',time:'requested',data:{}},
    {id:3,type:'answer_completed',time:'end',data:{status:'cancelled'}},
  ]);
  assert.equal(rows[0].outcome_status,'cancelled');
  assert.equal(rows[0].finished_at,'end');
  assert.match(rows.at(-1).title,/已停止任务/);
});

test('web queries show actual source outcomes instead of a generic completion label',()=>{
  const rows=projectRunTimeline([
    {id:1,type:'tool_start',time:'start',data:{call_id:'web',tool:'web_open',args:{url:'https://www.smzdm.com/p/123/?token=private'}}},
    {id:2,type:'tool_end',time:'end',data:{call_id:'web',tool:'web_open',result:{content:JSON.stringify({status:'ok',title:'页面标题',url:'https://www.smzdm.com/p/123/?token=private',text:'来源内容',links:[{}]})}}},
    {id:3,type:'tool_start',data:{call_id:'blocked',tool:'web_search',args:{query:'手机 性价比',source:'smzdm'}}},
    {id:4,type:'tool_end',data:{call_id:'blocked',tool:'web_search',result:{content:JSON.stringify({status:'blocked',url:'https://search.smzdm.com/'})}}},
  ]);
  assert.match(rows[0].operation,/smzdm.com\/p\/123/);
  assert.match(rows[0].outcome,/页面标题.*4 个字符.*1 条链接/);
  assert.doesNotMatch(JSON.stringify(rows),/private/);
  assert.match(rows[1].operation,/手机 性价比.*smzdm/);
  assert.match(rows[1].outcome,/访问受限.*不能作为/);
});
import {projectRunTimeline} from '../src/run_timeline.js';

test('plan history records actual changes without repeating unchanged snapshots', () => {
  const plan = (id, todos) => ({id,type:'plan_update',data:{todos}});
  const entries=projectRunTimeline([
    plan(1,[{content:'核对数据',status:'in_progress'},{content:'编写报告',status:'pending'}]),
    plan(2,[{content:'核对数据',status:'in_progress'},{content:'编写报告',status:'pending'}]),
    plan(3,[{content:'核对数据',status:'completed'},{content:'编写报告',status:'in_progress'}]),
    plan(4,[{content:'核对数据',status:'completed'},{content:'交付报告',status:'pending'}]),
  ]);
  assert.equal(entries.length,2);
  assert.deepEqual(entries[0].details,['已完成：核对数据','进行中：编写报告']);
  assert.deepEqual(entries[1].details,['新增步骤：交付报告（待处理）','移除步骤：编写报告']);
});

test('duplicate plan titles preserve each occurrence and clearing a plan is recorded', () => {
  const entries=projectRunTimeline([
    {id:1,type:'plan_update',data:{todos:[{content:'核对',status:'completed'},{content:'核对',status:'pending'}]}},
    {id:2,type:'plan_update',data:{todos:[{content:'核对',status:'completed'},{content:'核对',status:'completed'}]}},
    {id:3,type:'plan_update',data:{todos:[]}},
  ]);
  assert.deepEqual(entries[0].details,['已完成：核对']);
  assert.deepEqual(entries[1].details,['移除步骤：核对','移除步骤：核对']);
});

test('public findings and human decisions retain their real plan references without internal tool labels',()=>{
  const entries=projectRunTimeline([
    {id:1,type:'tool_start',data:{tool:'publish_work',call_id:'a'}},
    {id:2,type:'work_update',data:{step:{title:'核对数据',number:1},summary:'两条完成记录，合计 13。',artifacts:['report.md']}},
    {id:3,type:'tool_end',data:{tool:'publish_work',call_id:'a'}},
    {id:4,type:'interrupt',data:{requests:[{id:'q',value:{type:'question',question:'采用哪个标题？',steps:[{title:'编写报告'}]}}]}},
    {id:5,type:'human_response',data:{request_id:'q',request_type:'question',decision:'工作报告',steps:[{title:'编写报告'}]}},
  ]);
  assert.equal(entries.length,3);
  assert.equal(entries[0].title,'核对数据');
  assert.match(entries[0].details.join(' '),/两条完成记录，合计 13/);
  assert.match(entries[1].details.join(' '),/当时进行中的步骤：编写报告/);
  assert.match(entries[2].details.join(' '),/工作报告.*当时进行中的步骤：编写报告/);
  assert.doesNotMatch(JSON.stringify(entries),/publish_work/);
});

test('run timeline shows user-readable phases without internal names or raw content', () => {
  const entries = projectRunTimeline([
    {id: 1, type: 'phase', time: '2026-10-08T01:00:00Z', data: {phase: 'executing'}},
    {id: 2, type: 'model_end', data: {content: 'private prompt'}},
    {id: 3, type: 'tool_end', data: {tool: 'read_text', failed: false, args: 'secret'}},
    {id: 4, type: 'phase', data: {phase: 'reviewing'}},
    {id: 5, type: 'check_result', data: {check: '1:exists:result.txt', passed: true, evidence: 'private data'}},
    {id: 6, type: 'phase', data: {phase: 'succeeded'}},
  ]);
  assert.deepEqual(entries.map(item => item.title), [
    '开始执行', '读取资料 · 已完成', '开始验收', '文件存在检查 result.txt：通过', '任务完成',
  ]);
  assert.equal(entries[0].time, '2026-10-08T01:00:00Z');
  assert.doesNotMatch(JSON.stringify(entries), /private prompt|secret|private data/);
});

test('run timeline retains meaningful work history instead of dropping earlier human interventions', () => {
  const events = Array.from({length: 25}, (_, index) => ({
    id: index + 1, type: 'tool_end', data: {tool: `tool-${index + 1}`, failed: false},
  }));
  const entries = projectRunTimeline(events);
  assert.equal(entries.length, 25);
  assert.equal(entries[0].title, '扩展操作 · 已完成');
  assert.equal(entries.at(-1).title, '扩展操作 · 已完成');
});

test('timeline describes actual files, plans and the human response without exposing raw tool results', () => {
  const entries=projectRunTimeline([
    {id:1,type:'plan_update',data:{todos:[{content:'计算完成项总额',status:'in_progress'}]}},
    {id:2,type:'tool_start',data:{agent:'main',call_id:'read',tool:'read_text',args:{path:'source.csv'}}},
    {id:3,type:'tool_end',data:{agent:'main',call_id:'read',tool:'read_text',result:{content:'private full file'}}},
    {id:4,type:'interrupt',data:{requests:[{id:'question',value:{type:'question',question:'请选择输出名称'}}]}},
    {id:5,type:'human_response',data:{request_id:'question',request_type:'question',decision:'chosen.md'}},
    {id:6,type:'tool_start',data:{call_id:'write',tool:'write_text',args:{path:'chosen.md',content:'private document'}}},
    {id:7,type:'tool_end',data:{call_id:'write',tool:'write_text',result:{content:'{"bytes":16}'}}},
  ]);
  assert.match(JSON.stringify(entries),/source.csv|请选择输出名称|chosen.md/);
  assert.equal(entries.find(item=>item.id===2).title,'读取 source.csv · 已完成');
  assert.equal(entries.find(item=>item.id===6).title,'生成 chosen.md · 已完成');
  assert.equal(entries.find(item=>item.id===5).title,'你补充了信息');
  assert.doesNotMatch(JSON.stringify(entries),/private full file|private document|read_text|write_text/);
});

test('file operations preserve separate intention start and factual outcome end',()=>{
  const entries=projectRunTimeline([
    {id:1,type:'tool_start',time:'2026-10-09T01:00:00Z',data:{agent:'main',call_id:'a',tool:'write_text',args:{path:'out.md'}}},
    {id:2,type:'tool_end',time:'2026-10-09T01:00:02Z',data:{agent:'main',call_id:'a',tool:'write_text',failed:false,result:{content:'{"path":"out.md","bytes":123}'}}},
  ]);
  assert.equal(entries[0].operation,'生成 out.md');
  assert.equal(entries[0].method,'将内容写入工作区文件');
  assert.equal(entries[0].outcome,'文件已写入，共 123 字节；内容复核单独记录。');
  assert.equal(entries[0].outcome_status,'completed');
  assert.equal(entries[0].time,'2026-10-09T01:00:00Z');
  assert.equal(entries[0].finished_at,'2026-10-09T01:00:02Z');
});

test('skipped uncertain execution is recorded as skipped, never left in progress after completion', () => {
  const entries=projectRunTimeline([
    {id:1,type:'tool_start',data:{agent:'main',call_id:'call',tool:'write_text',args:{path:'out.md'}}},
    {id:2,type:'interrupt',data:{requests:[{id:'req',value:{type:'uncertain_execution',tool:'write_text',call_id:'call'}}]}},
    {id:3,type:'human_response',data:{request_id:'req',request_type:'uncertain_execution',decision:'skip'}},
    {id:4,type:'phase',data:{phase:'succeeded'}},
  ]);
  assert.match(entries[0].title,/结果未确认，已跳过/);
  assert.doesNotMatch(entries[0].title,/进行中|未执行/);
});

test('file read count describes the returned excerpt rather than original file size',()=>{
  const rows=projectRunTimeline([
    {id:1,type:'tool_start',data:{call_id:'read',tool:'read_file',args:{path:'result.txt'}}},
    {id:2,type:'tool_end',data:{call_id:'read',tool:'read_file',result:{content:'     1\tRISK_FIRST|LOCAL_ONLY'}}},
  ]);
  assert.match(rows[0].outcome,/返回文本片段/);
  assert.doesNotMatch(rows[0].outcome,/已读取 \d+ 个字符/);
});


test('full table queries disclose actual source counts and exported evidence',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'tool_start',time:'start',data:{call_id:'calc',tool:'query_data',args:{tables:{orders:'orders.csv'},output_path:'details.csv'}}},
  {id:2,type:'tool_end',time:'end',data:{call_id:'calc',tool:'query_data',result:{content:JSON.stringify({sources:{orders:{records:5100}},row_count:3693,preview_truncated:true,artifact:{path:'details.csv'}})}}}
 ]);
 assert.match(rows[0].operation,/核算完整表格.*orders.csv/);
 assert.match(rows[0].outcome,/5100.*3693.*details.csv/);
 assert.equal(rows[0].finished_at,'end');
});


test('content review exposes actionable feedback without raw internal fields',()=>{
  const rows=projectRunTimeline([{id:1,type:'review_result',data:{passed:false,findings:[
    {check:'rubric',passed:false,feedback:JSON.stringify({passed:false,findings:[
      {check:'金额核对',passed:false,evidence:'报告120，来源12',feedback:'请将总额更正为12'},
    ]})},
  ]}}]);
  assert.match(rows[0].title,/内容复核.*未通过/);
  assert.match(rows[0].details.join(' '),/金额核对.*请将总额更正为12/);
  assert.doesNotMatch(JSON.stringify(rows),/rubric|\"findings\"|\"passed\"/);
});

test('technical review errors and automatic retries are readable without provider internals',()=>{
  const rows=projectRunTimeline([
    {id:1,type:'review_retry',data:{error_type:'LengthFinishReasonError',detail:'internal'}},
    {id:2,type:'review_result',data:{passed:false,findings:[{check:'rubric',passed:false,feedback:'reviewer error: private response'}]}},
  ]);
  assert.match(rows[0].title,/自动重试/);
  assert.match(rows[1].details.join(' '),/未返回有效结果/);
  assert.doesNotMatch(JSON.stringify(rows),/LengthFinishReasonError|private|rubric/);
});

test('classified review failure displays direction and recovery action',()=>{
  const rows=projectRunTimeline([{id:1,type:'review_result',data:{passed:false,findings:[{
    check:'rubric',passed:false,feedback:'reviewer error: sanitized',evidence:JSON.stringify({
      category:'review_protocol',message:'内容复核返回的格式或证据不符合检查要求。',
      action:'已有文件保留，请检查复核协议后仅重试复核。'})}]}}]);
  assert.match(rows[0].details.join(' '),/格式或证据/);
  assert.match(rows[0].details.join(' '),/仅重试复核/);
  assert.doesNotMatch(JSON.stringify(rows),/review_protocol|sanitized|rubric/);
});


test('execution recovery and numeric mismatches expose useful evidence without SQL internals',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'execution_incomplete',data:{missing:['costs.csv'],attempt:1}},
  {id:2,type:'delegate_summary_required',data:{reads:24}},
  {id:3,type:'check_result',data:{check:'numeric:1:costs.csv',passed:false,evidence:JSON.stringify({purpose:'核对供应商总费用',source:{rows:[{vendor:'合序',total:'109480'}],query:'private sql'},artifact:{rows:[{vendor:'合序',total:'109980'}]}})}},
 ]);
 assert.equal(rows.length,3);
 assert.match(rows[0].details.join(' '),/costs.csv/);
 assert.match(rows[1].title,/汇总/);
 assert.match(rows[2].details.join(' '),/109480.*109980/);
 assert.doesNotMatch(JSON.stringify(rows),/numeric:|private sql|artifact_sql/);
});


test('table structure checks explain column mismatch without internal identifiers',()=>{
 const rows=projectRunTimeline([{id:1,type:'check_result',data:{check:'table:structure:costs.csv',passed:false,feedback:'private parser'}}]);
 assert.match(rows[0].title,/表格结构.*costs.csv/);
 assert.match(rows[0].details.join(' '),/列|表格/);
 assert.doesNotMatch(JSON.stringify(rows),/table:structure|private parser/);
});

test('delegated work uses the current public plan without exposing the internal instruction',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'plan_update',data:{todos:[{content:'核对采购金额与预算',status:'in_progress'}]}},
  {id:2,type:'tool_start',data:{tool:'task',call_id:'delegate',args:{description:'Verify private instructions and internal contract'}}},
  {id:3,type:'tool_end',data:{tool:'task',call_id:'delegate',result:{content:'private worker result'}}},
 ]);
 assert.match(rows[0].operation,/核对采购金额与预算/);
 assert.match(rows[0].method,/专项/);
 assert.doesNotMatch(JSON.stringify(rows),/private|internal|Verify/);
});

test('plan and repeated-query safeguards explain how the work will continue',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'plan_required',data:{attempted_tool:'private_tool'}},
  {id:2,type:'repeated_read_limit',data:{tools:['query_data']}},
 ]);
 assert.equal(rows.length,2);
 assert.match(rows[0].title,/计划/);
 assert.match(rows[1].details.join(' '),/已有.*证据|已取得.*证据/);
 assert.doesNotMatch(JSON.stringify(rows),/private_tool|query_data/);
});

test('aggregate arithmetic errors show the actual summary amounts',()=>{
 const rows=projectRunTimeline([{id:1,type:'check_result',data:{check:'table:arithmetic:cost.csv',passed:false,evidence:JSON.stringify({checked_rows:2,errors:[
  {kind:'category_subtotal',row:5,label:'食材小计',actual:'80',expected:'60'},
  {kind:'grand_total',row:6,label:'合计',actual:'100',expected:'90'},
 ]})}}]);
 assert.match(rows[0].details.join(' '),/食材小计.*60.*80/);
 assert.match(rows[0].details.join(' '),/合计.*90.*100/);
 assert.doesNotMatch(JSON.stringify(rows),/undefined/);
});

test('skill guidance reads avoid exposing the internal directory layout',()=>{
 const rows=projectRunTimeline([{id:1,type:'tool_start',data:{tool:'read_file',call_id:'s',args:{file_path:'/skills/meeting-review-helper/SKILL.md'}}}]);
 assert.match(rows[0].operation,/技能说明.*meeting-review-helper/);
 assert.doesNotMatch(rows[0].operation,/\/skills\/|SKILL\.md/);
});

test('extension operations expose actual counts and distinguish configuration from connection',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'tool_end',data:{tool:'list_skills',result:{content:JSON.stringify({personal:[{}],current_run:[{},{}]})}}},
  {id:2,type:'tool_end',data:{tool:'mcp_status',result:{content:JSON.stringify({current_run:{read:{tools:['a','b']}}})}}},
  {id:3,type:'tool_end',data:{tool:'prepare_skill',result:{content:JSON.stringify({name:'meeting-helper',candidate_id:'a'.repeat(64)})}}},
 ]);
 assert.match(rows[0].outcome,/1.*2/);
 assert.match(rows[1].outcome,/1.*2.*配置/);
 assert.match(rows[2].outcome,/meeting-helper.*尚未启用/);
});

test('content defects defer numeric checks without claiming model outage',()=>{
 const rows=projectRunTimeline([{id:1,type:'review_deferred',data:{reason:'content_defects_found'}}]);
 assert.match(JSON.stringify(rows),/已保留内容复核发现/);
 assert.doesNotMatch(JSON.stringify(rows),/基本检查尚未通过|服务不可用/);
});

test('source unit gaps show concrete business details',()=>{
 const rows=projectRunTimeline([{id:1,type:'check_result',data:{check:'table:source_units:费用.csv',passed:false,evidence:JSON.stringify([{item:'打印材料',expected_unit:'份',artifact_line:6,source:'来源.csv',source_line:6}])}}]);
 assert.match(rows[0].title,/来源单位核对/);
 assert.match(JSON.stringify(rows[0]),/打印材料.*份/);
});

test('preservation and unavailable review have explicit timeline outcomes',()=>{
 const rows=projectRunTimeline([
  {id:1,type:'check_result',data:{check:'保持文件不变：旧稿.csv',passed:true,feedback:'文件指纹一致。'}},
  {id:2,type:'review_result',data:{passed:false,findings:[{check:'rubric',passed:false,feedback:'reviewer error: hidden'}]}}
 ]);
 assert.match(rows[0].title,/旧稿.csv.*保持不变.*通过/);
 assert.match(rows[1].title,/内容复核.*未完成/);
 assert.doesNotMatch(rows[0].title,/文件存在|交付结果/);
});


test('frozen requirement display uses distinct topics and deduplicates legacy quotes',()=>{
 const event={id:1,type:'work_contract_frozen',data:{revision:3,requirements:['先按这些调整，','先按这些调整，']}};
 assert.deepEqual(projectRunTimeline([event])[0].details,['先按这些调整，']);
 const contract={revision:3,active:[{topic:'使用新资源',quote:'先按这些调整，'},
   {topic:'保留旧方案',quote:'先按这些调整，'},{topic:'使用新资源',quote:'先按这些调整，'}]};
 assert.deepEqual(projectRunTimeline([event],contract)[0].details,['使用新资源；保留旧方案（原话：先按这些调整，）']);
 assert.deepEqual(projectRunTimeline([event],{...contract,revision:4})[0].details,['先按这些调整，']);
 event.data.requirement_details=[{topic:'归档旧稿',quote:'旧稿归档'}];
 assert.deepEqual(projectRunTimeline([event])[0].details,['归档旧稿（原话：旧稿归档）']);
 assert.doesNotMatch(projectRunTimeline([event])[0].title,/已确认/);
});


test('different values under the same requirement topic remain visible',()=>{
 const rows=projectRunTimeline([{id:1,type:'work_contract_frozen',data:{revision:1,requirement_details:[
   {topic:'预算',quote:'预算1200元'},{topic:'预算',quote:'预算改900元'}]}}]);
 assert.deepEqual(rows[0].details,['预算（原话：预算1200元）','预算（原话：预算改900元）']);
});

test('resolved requirement display does not repeat identical quotes',()=>{
 const rows=projectRunTimeline([{id:1,type:'requirements_resolved',data:{active:[
  {quote:'预算900元'},{quote:'预算900元'},{quote:'人数10人'}]}}]);
 assert.equal(rows[0].details[0],'预算900元；人数10人');
});

test('MCP error content blocks explain missing file without leaking raw service text',()=>{
 const rows=projectRunTimeline([{id:1,type:'tool_start',data:{tool:'move_file',call_id:'m',args:{source:'old',destination:'archive/old'}}},
   {id:2,type:'tool_end',data:{tool:'move_file',call_id:'m',failed:true,result:{content:[{type:'text',text:'Error executing tool move_file: 文件不存在 PRIVATE_DETAIL'}]}}}]);
 assert.match(rows[0].outcome,/未找到.*文件/);
 assert.doesNotMatch(JSON.stringify(rows),/PRIVATE_DETAIL|Error executing/);
});
