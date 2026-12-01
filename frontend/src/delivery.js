export function deliveryAttachments(turn) {
  const expected=new Set((turn.execution_summary?.task_requirements?.outputs || []).map(item=>item.path));
  return (turn.delivery_artifacts || turn.execution_summary?.artifacts || [])
    .filter(item=>item?.path && !item.path.startsWith('.harness/') && (!expected.size || expected.has(item.path)));
}
export function deliveryAnswer(turn) {
  const answer=String(turn.answer || '');
  if(answer.startsWith('交付文件已通过所选复核条件') && turn.execution_summary?.task_requirements?.outputs?.length)
    return answer.replace(/产物：[^\n]*/, '产物：'+deliveryAttachments(turn).map(item=>item.path).join('、'));
  return answer;
}
