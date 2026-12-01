export const approvalKey = (turnId, interruptId) => `${turnId}:${interruptId}`;

export function safeHttpUrl(value) {
  if (typeof value !== 'string') return null;
  try {
    const parsed = new URL(value);
    return ['http:', 'https:'].includes(parsed.protocol) ? parsed.href : null;
  } catch { return null; }
}

export function normalizeApprovalPreview(preview = {}) {
  const typeLabels = {string: '文本', boolean: '布尔值', integer: '整数', number: '数字',
    object: '对象', array: '列表', null: '空值'};
  return {
    title: String(preview.title || '确认操作'),
    warning: String(preview.warning || ''),
    items: (Array.isArray(preview.items) ? preview.items : []).map(item => ({
      title: String(item?.title || (item?.name
        ? `${item.name}：${typeLabels[item.type] || '参数'}${Number.isInteger(item.size) && item.size >= 0 ? `（${item.size} ${item.type === 'string' ? '字' : '项'}）` : ''}`
        : '待确认的操作')),
      url: String(item?.url || ''),
      href: safeHttpUrl(item?.url),
    })),
  };
}

export function approvalPresentation(value = {}) {
  const preview = normalizeApprovalPreview(value.approval_preview);
  if (value.type === 'review_retry') return {...preview, title:'内容复核失败',
    notice:'重试仅检查已有文件，不重新执行业务操作。',
    actions:[{label:'重试内容复核',decision:'retry'},{label:'停止本次处理',decision:'stop'}]};
  if (value.type === 'question') return {...preview, title:'需要你的答复', actions:[], notice:''};
  if (value.type === 'uncertain_execution') return {...preview, title:'需要确认上次操作结果',
    notice:'上一次操作的结果尚未确认。请先检查已有文件或外部结果，再决定是否重试；重试可能重复执行。',
    actions:[{label:'确认并重试',decision:'retry'},{label:'跳过此步骤',decision:'skip'}]};
  if (['tool_approval','command_approval','verification_command_approval'].includes(value.type)) return {...preview,
    notice:value.type === 'verification_command_approval' ? '执行已配置的交付结果检查，需要你的批准。' : preview.warning,
    actions:[{label:value.tool === 'archive_files' ? '批准本批归档' : '批准执行',decision:'approve'},{label:'拒绝执行',decision:'reject'}]};
  return {...preview, actions:[], notice:'当前待处理事项暂不支持网页提交，请联系服务管理员。'};
}

export function restorePendingApprovals(events, turnId, runId, status) {
  if (status !== 'waiting') return [];
  const interrupt = [...events].reverse().find(event => event.type === 'interrupt');
  return (interrupt?.data?.requests || []).filter(request => request?.id).map(request => ({
    ...request, turn_id: turnId, run_id: runId,
  }));
}
