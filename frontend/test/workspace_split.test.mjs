import test from 'node:test';
import assert from 'node:assert/strict';
import {clampSplit, splitAtPointer} from '../src/workspace_split.js';

test('workspace starts equally split and keeps both panes usable while dragging or resizing', () => {
  assert.equal(clampSplit(0.5, 800), 0.5);
  assert.equal(splitAtPointer(400, 0, 800), 0.5);
  assert.equal(splitAtPointer(200, 0, 800), 0.275);
  assert.equal(splitAtPointer(900, 0, 800), 0.725);
  assert.equal(clampSplit(0.7, 400), 0.5);
  assert.equal(clampSplit(Number.NaN, 800), 0.5);
});
