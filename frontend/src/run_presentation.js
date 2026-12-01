import {publicWorkText} from './run_timeline.js';
import {publicTurnError} from './user_facing.js';
const STATUS_LABELS = {
  succeeded: '已完成', failed: '未完成', failed_acceptance: '复核未通过',
  waiting: '等待处理', running: '执行中', queued: '准备执行',
  routing: '理解需求', clarifying: '待补充', pending: '待开始', cancelled: '已停止',
};

const PHASE_LABELS = {
  planning: '正在制定方案', executing: '正在执行', reviewing: '正在复核结果',
  revising: '正在调整结果', waiting: '等待你的处理', succeeded: '任务已完成',
  failed: '任务未完成', failed_acceptance: '结果未通过复核',
};

const TODO_LABELS = {completed: '已完成', done: '已完成', in_progress: '进行中', running: '进行中', pending: '待处理'};

const statusLabel = value => STATUS_LABELS[value] || '处理中';
const phaseLabel = value => PHASE_LABELS[value] || '';
const todoStatus = value => TODO_LABELS[value] || '待处理';

export function presentRun({detail = {}, run = {}} = {}) {
  const todoItems = Array.isArray(run.todos) ? run.todos : [];
  const latestChecks = new Map();
  const finalFindings=run.review?.findings;
  (Array.isArray(finalFindings) ? finalFindings : Array.isArray(run.checks) ? run.checks : []).forEach((item,index)=>{
    const key=item?.check || item?.name || `unidentified-${index}`;
    latestChecks.set(key,item);
  });
  const checkItems = [...latestChecks.values()];
  const rawArtifacts = Array.isArray(detail.artifacts) ? detail.artifacts : run.artifacts;
  const inputs = detail.task?.inputs || {};
  const outputs = new Set((detail.task?.checks || []).map(item => item.path).filter(Boolean));
  const artifacts = (Array.isArray(rawArtifacts) ? rawArtifacts : []).map(item => ({
    path: typeof item === 'string' ? item : String(item?.path || ''),
  })).filter(item => item.path && !item.path.startsWith('.harness/') &&
    (outputs.size ? outputs.has(item.path) : !Object.hasOwn(inputs, item.path)));
  const status = detail.status || run.status;
  const reviewUnavailable=detail.review_retryable === true && status==='failed_acceptance';
  return {
    status: reviewUnavailable ? '复核未完成' : statusLabel(status),
    phase: reviewUnavailable ? '已有文件保留，可稍后重试复核' : phaseLabel(['succeeded', 'failed', 'failed_acceptance', 'cancelled', 'waiting'].includes(status)
      ? status : run.phase),
    todos: todoItems.map(todo => ({title: publicWorkText(todo?.content || '工作步骤'),
      status: ['completed','done'].includes(todo?.status) && status!=='succeeded' ? '待复核' : todoStatus(todo?.status)})),
    checks: checkItems.map((check, position) => {
      const match=/^(\d+):/.exec(check?.check || check?.name || '');
      const index=match ? Number(match[1])-1 : -1;
      const numeric=/^numeric:[^:]+:(.+)$/.exec(check?.check||'');
      const table=/^table:(?:structure|arithmetic|source_units):(.+)$/.exec(check?.check||'');
      const document=/^document:loaded:(.+)$/.exec(check?.check||'');
      const preserved=/^保持文件不变：(.+)$/.exec(check?.check||'');
      const constraint=/^constraint:(.+)$/.exec(check?.check||'');
      const calendar=/^日期范围核对：(.+)$/.exec(check?.check||'');
      if(check?.check==='rubric') {
        const unavailable=String(check.feedback||'').startsWith('reviewer error:');
        let diagnosis;
        try { diagnosis=JSON.parse(check.evidence||'{}'); } catch {}
        const row={title:'内容复核',status:unavailable?'未完成':check.passed===true?'已通过':'未通过'};
        if(unavailable)row.detail=diagnosis?.message
          ? publicTurnError({category:diagnosis.category||'review',message:diagnosis.message,action:diagnosis.action})
          : '尚未取得有效内容复核结论，已有文件保留，可仅重试复核。';
        return row;
      }
      let purpose='';
      try { purpose=publicWorkText(JSON.parse(check.evidence||'{}').purpose); } catch {}
      return ({
      title: calendar ? `${publicWorkText(calendar[1])} · 行程日期` : constraint ? publicWorkText(constraint[1]) : preserved ? `${publicWorkText(preserved[1])} · 保持不变` : document ? `${publicWorkText(document[1])} · 内容加载` : table ? `${publicWorkText(table[1])} · ${String(check.check).startsWith("table:arithmetic:")?"金额计算":String(check.check).startsWith("table:source_units:")?"来源单位":"表格格式"}` : numeric ? `${publicWorkText(numeric[1])} · ${String(check.check).startsWith('numeric:coverage:')?'对账覆盖':purpose?`数值对账：${purpose}`:'数值对账'}` : detail.task?.checks?.[index]?.path
        ? `${detail.task.checks[index].path} · ${{exists:'文件存在', contains:'包含指定文本',
            sha256:'精确内容', json_schema:'JSON 格式', recorded_artifact:'资料支持'}[detail.task.checks[index].kind] || '结果复核'}`
        : `复核项目 ${index>=0?index + 1:position + 1}`,
      status: check?.passed === true ? '已通过' : check?.passed === false ? '未通过' : '已记录',
    });}),
    artifacts,
  };
}
