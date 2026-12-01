export const canStopTask=turn=>Boolean(turn?.id && ['routing','clarifying','queued','running','waiting'].includes(turn.status));
export const canReviseTask=turn=>Boolean(turn?.run_id);
export function revisionDraft(turn){
  const value=turn.execution_summary?.task_requirements || {};
  return {objective:value.objective || turn.question || '',
    outputs:(value.outputs || []).map(item=>({...item})), inputs:{},
    quality_requirements:value.quality_requirements || ''};
}
