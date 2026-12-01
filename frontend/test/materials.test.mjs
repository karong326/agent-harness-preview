import test from 'node:test';
import assert from 'node:assert/strict';
import {uploadMaterial, retryMaterial} from '../src/materials.js';

test('binary upload stays binary and parsed status is polled before use',async()=>{
  const calls=[],states=[];
  const api=async(path,options)=>{
    calls.push([path,options]);
    return path==='/api/materials'?{id:'doc',status:'queued'}:{id:'doc',status:'ready',content:'parsed',input_path:'doc.pdf.md'};
  };
  const file=new File([new Uint8Array([255,0,5])],'doc.pdf');
  const ready=await uploadMaterial(file,{api,onChange:row=>states.push(row.status),sleep:async()=>{}});
  assert.ok(calls[0][1].body instanceof FormData);
  assert.equal((await calls[0][1].body.get('file').arrayBuffer()).byteLength,3);
  assert.deepEqual(states,['queued','ready']);
  assert.equal(ready.content,'parsed');
});

test('failed parsing stays explicit and retries the stored source',async()=>{
  const calls=[];
  const api=async(path)=>{calls.push(path);return path.endsWith('/retry')?{id:'d',status:'queued'}:{id:'d',status:'failed',error:'Parse failed',retryable:true};};
  const result=await retryMaterial('d',{api,sleep:async()=>{}});
  assert.equal(result.status,'failed');
  assert.deepEqual(calls,['/api/materials/d/retry','/api/materials/d']);
});
