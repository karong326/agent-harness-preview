import {createApi} from './api.js';
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function settle(row,{api,onChange=()=>{},sleep=pause}) {
  const deadline=Date.now()+35*60*1000;
  onChange(row);
  while(['queued','parsing'].includes(row.status)) {
    if(Date.now()>deadline)throw new Error('资料仍在解析，请稍后重试查询；原文件已经保存');
    await sleep(800);
    row=await api(`/api/materials/${encodeURIComponent(row.id)}`);
    onChange(row);
  }
  return row;
}
export async function uploadMaterial(file,{api=createApi(),...options}={}) {
  if(file.size>50_000_000)throw new Error('单份原文件不能超过 50 MB');
  const body=new FormData();body.append('file',file);
  const row=await api('/api/materials',{method:'POST',body});
  return settle(row,{api,...options});
}
export async function retryMaterial(id,{api=createApi(),...options}={}) {
  const row=await api(`/api/materials/${encodeURIComponent(id)}/retry`,{method:'POST'});
  return settle(row,{api,...options});
}
