import test from 'node:test';
import assert from 'node:assert/strict';
import {JSDOM} from 'jsdom';
import {renderMarkdown} from '../src/markdown.js';

test('markdown removes scripts and non-http links while retaining safe links', () => {
  const window = new JSDOM('').window;
  const html = renderMarkdown('[unsafe](javascript:alert(1)) [safe](https://example.test/x) <script>alert(1)</script>', window);
  const element = window.document.createElement('div');
  element.innerHTML = html;
  assert.equal(element.querySelector('script'), null);
  assert.equal(element.querySelector('a[href^="javascript:"]'), null);
  assert.equal(element.querySelector('a[href="https://example.test/x"]')?.getAttribute('rel'), 'noopener noreferrer');
});
