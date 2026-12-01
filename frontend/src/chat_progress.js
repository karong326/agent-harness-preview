export function chatProgress(records=[]){
  const rows=[];
  const operations=new Map();
  for(const step of records){
    if(step.stage==='research' && step.operation_id){
      if(step.status==='started'){
        const row={...step,research:true};
        operations.set(step.operation_id,row);
        rows.push(row);
      }else{
        const row=operations.get(step.operation_id);
        if(row){Object.assign(row,{status:step.status,outcome:step.detail,finished_at:step.at,sources:step.sources||[]});}
        else rows.push({...step,research:true,outcome:step.detail,finished_at:step.at});
      }
    }else rows.push({...step});
  }
  return rows;
}
