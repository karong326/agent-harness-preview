// Only durable, explicit work links group turns; proximity is not a task identity.
export function taskThread(turns, selectedId) {
  const selected=turns.find(turn=>turn.id===selectedId) || turns.at(-1);
  if(!selected)return null;
  const rootId=selected.execution_summary?.task_of?.turn_id;
  const root=(rootId && turns.find(turn=>turn.id===rootId)) || selected;
  const members=turns.filter(turn=>turn.id===root.id || turn.execution_summary?.task_of?.turn_id===root.id);
  const progress=members.flatMap(turn=>turn.execution_summary?.progress || []);
  const latest=members.filter(turn=>turn.id===root.id || turn.execution_summary?.revision_of || turn.run_id).at(-1) || root;
  const effective=latest.execution_summary?.task_requirements?.objective || latest.question || root.question;
  return {...root,original_question:root.question,
    question:effective.split('当前任务更新：').at(-1).trim(),
    run_id:latest.run_id,status:latest.status,
    execution_summary:{...latest.execution_summary,progress}};
}
