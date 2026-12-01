import test from 'node:test';
import assert from 'node:assert/strict';
import {buildRequirements, readTextFiles} from '../src/task_requirements.js';

test('task requirements preserve exact text and accept several generic outputs', () => {
  const payload = buildRequirements({objective: ' 整理数据 ', quality_requirements: '保留不确定项',
    outputs: [{path: 'summary.json', condition: 'valid_json'},
      {path: 'note.txt', condition: 'exact', expected: '完成\n'}], inputs: {'input.csv': 'x,2'}});
  assert.equal(payload.objective, '整理数据');
  assert.equal(payload.outputs[1].expected, '完成\n');
  assert.deepEqual(payload.inputs, {'input.csv': 'x,2'});
  assert.throws(() => buildRequirements({objective: '', outputs: []}), /目标/);
  assert.throws(() => buildRequirements({objective: '目标', outputs: [{path:'../out.txt'}]}), /文件/);
  assert.throws(() => buildRequirements({objective: '目标', outputs: [{path:'a'}, {path:'A'}]}), /重复/);
  assert.throws(() => buildRequirements({objective:'目标',outputs:[{path:'out.txt'}],inputs:{'a/b.txt':'first','a\\b.txt':'second'}}),/重复/);
});

test('text attachments reject binary invalid UTF-8 duplicates and excessive size', async () => {
  const file = (name, content) => ({name, size: content.length, arrayBuffer: async () => Uint8Array.from(content).buffer});
  assert.deepEqual(await readTextFiles([file('in.txt', [65,10,66])]), {'in.txt': 'A\nB'});
  await assert.rejects(readTextFiles([file('a.txt',[255])]), /UTF-8/);
  await assert.rejects(readTextFiles([file('a.txt',[0])]), /文本/);
  await assert.rejects(readTextFiles([file('a.txt',[65]),file('A.txt',[66])]), /重复/);
  await assert.rejects(readTextFiles([{name:'a',size:8_000_001}]), /8 MB/);
});
