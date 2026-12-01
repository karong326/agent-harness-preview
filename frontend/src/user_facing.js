const INTERNAL_ERROR = /(ValidationError|pydantic\.dev|RouteDecision|Traceback|Exception|Error:|Error code:\s*\d+)/i;
const GENERIC_FAILURE = '这次请求没有完成，请稍后重试。';

export function publicTurnError(value) {
  if(value && typeof value==='object' && value.category && value.message)
    return `${publicTurnError(value.message)} ${value.action || ''}`.trim();
  const text = String(value || '').trim();
  if (/Connection error\.?|APIConnectionError|RemoteProtocolError|ConnectError/i.test(text)) return '模型 API 连接失败，本轮未完成。任务记录已保留；稍后可重试，持续失败请管理员检查网络、代理和模型服务，无需修改业务要求。';
  if (/timed out|ReadTimeout|APITimeoutError|ConnectTimeout/i.test(text)) return '模型 API 响应超时，本轮未完成。稍后可重试；持续失败请管理员检查网络路径和模型负载。';
  if (/context_length_exceeded|maximum context length/i.test(text)) return '模型上下文超出可用容量，需要整理上下文后继续，重复提交相同内容不能解决。';
  if (/rate.limit|Too Many Requests/i.test(text)) return '模型 API 请求频率受限，请稍后重试，避免连续提交。';
  if (/Failed to fetch|NetworkError|Load failed/i.test(text)) return '页面与项目服务的连接中断，请确认服务已启动后刷新页面；不要连续重复提交。';
  if (/HTTP (?:502|503|504)|Error code:\s*(?:502|503|504)/i.test(text)) return '外部服务暂时不可用，本次未完成。请稍后重试；持续失败请管理员检查服务状态。';
  if (text === 'legacy_planning_failure') return '交付规划暂时失败，请重试原任务。';
  if (/insufficient_quota|free quota exhausted/i.test(text)) return '模型服务的可用额度已耗尽，本轮未完成。请联系服务管理员调整模型后重试。';
  if (/AccessDenied\.Unpurchased|Access to model denied/i.test(text)) return '当前模型拒绝访问，本次未完成，任务已保留。请联系管理员确认模型可用性后重试。';
  return text && !INTERNAL_ERROR.test(text) ? text : GENERIC_FAILURE;
}

export function publicTurnAnswer(value) {
  if(String(value||'').trim()==='本轮任务未完成，请查看任务进展。你可以调整要求后重新提交。')
    return '本轮任务未完成，请查看失败原因和处理建议。';
  if (/^需要补充[：:]\s*(?:delivery_files_and_verification_requirements|交付文件与复核要求)/.test(String(value || '').trim()))
    return '此前的补充提示未能说明具体问题。系统应结合原任务提出需要确认的业务问题。';
  return publicTurnError(value).replace(/\bask_user\b/g,'询问用户').replace(/\bwrite_todos\b/g,'更新工作计划');
}

export function shouldShowTurnError(answer, error) {
  if (!error) return false;
  if (String(error)==='legacy_planning_failure' && String(answer).includes('交付规划')) return false;
  const message = publicTurnError(error);
  const visibleAnswer = publicTurnAnswer(answer);
  if (message === GENERIC_FAILURE && visibleAnswer.startsWith('这次请求没有完成')) return false;
  return message !== visibleAnswer;
}
