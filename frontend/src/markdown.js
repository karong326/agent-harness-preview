import createDOMPurify from 'dompurify';
import {marked} from 'marked';
import {safeHttpUrl} from './approval.js';

export function renderMarkdown(source, browser = globalThis.window) {
  const purifier = createDOMPurify(browser);
  const html = purifier.sanitize(marked.parse(String(source || ''), {async: false}), {
    FORBID_TAGS: ['img', 'script', 'style'],
  });
  const container = browser.document.createElement('div');
  container.innerHTML = html;
  for (const anchor of container.querySelectorAll('a')) {
    const href = safeHttpUrl(anchor.getAttribute('href'));
    if (href) {
      anchor.href = href;
      anchor.rel = 'noopener noreferrer';
      anchor.target = '_blank';
    } else {
      anchor.removeAttribute('href');
    }
  }
  return container.innerHTML;
}
