const TOKEN_KEY = 'harness.jwt';
import {SSEParser} from './stream.mjs';

export const getToken = (storage = globalThis.sessionStorage) => storage?.getItem(TOKEN_KEY) || null;
export const setToken = (token, storage = globalThis.sessionStorage) => storage?.setItem(TOKEN_KEY, token);
export const clearToken = (storage = globalThis.sessionStorage) => storage?.removeItem(TOKEN_KEY);
export function getTokenEmail(storage = globalThis.sessionStorage) {
  const token = getToken(storage);
  if (!token) return '账号';
  try {
    const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    const email = JSON.parse(atob(payload.padEnd(Math.ceil(payload.length / 4) * 4, '='))).email;
    return typeof email === 'string' && email ? email : '账号';
  } catch { return '账号'; }
}

function resetIfCurrent(storage, requestToken, onUnauthorized) {
  if (getToken(storage) !== requestToken) return;
  clearToken(storage);
  onUnauthorized();
}

export function createApi({storage = globalThis.sessionStorage, fetchImpl = globalThis.fetch, onUnauthorized = () => {}} = {}) {
  return async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    const token = getToken(storage);
    if (token) headers.set('Authorization', `Bearer ${token}`);
    const body = options.body && typeof options.body === 'object' && !(options.body instanceof FormData)
      ? JSON.stringify(options.body) : options.body;
    if (body && !(body instanceof FormData)) headers.set('Content-Type', 'application/json');
    const response = await fetchImpl(path, {...options, body, headers});
    if (response.status === 401) {
      resetIfCurrent(storage, token, onUnauthorized);
    }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const detail = data.detail;
      const message = typeof detail === 'string' ? detail : detail?.message;
      const error = new Error(typeof message === 'string' ? message : `请求失败 (${response.status})`);
      error.status = response.status;
      if (typeof detail?.code === 'string') error.code = detail.code;
      throw error;
    }
    if (response.status === 204) return null;
    return response.json();
  };
}

export async function downloadArtifact(runId, path, {
  storage = globalThis.sessionStorage, fetchImpl = globalThis.fetch, onUnauthorized = () => {},
} = {}) {
  const encodedPath = path.split('/').map(encodeURIComponent).join('/');
  const token = getToken(storage);
  const response = await fetchImpl(`/runs/${encodeURIComponent(runId)}/artifacts/${encodedPath}`, {
    headers: {Authorization: `Bearer ${token || ''}`},
  });
  if (response.status === 401) {
    resetIfCurrent(storage, token, onUnauthorized);
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === 'string' ? data.detail : `下载失败 (${response.status})`);
  }
  return {blob: await response.blob(), filename: path.split('/').at(-1) || 'artifact'};
}

export async function getRunEvents(runId, {
  storage = globalThis.sessionStorage, fetchImpl = globalThis.fetch, onUnauthorized = () => {},
} = {}) {
  const token = getToken(storage);
  const response = await fetchImpl(`/runs/${encodeURIComponent(runId)}/events?after=0`, {
    headers: {Authorization: `Bearer ${token || ''}`},
  });
  if (response.status === 401) {
    resetIfCurrent(storage, token, onUnauthorized);
  }
  if (!response.ok) throw new Error(`Run 事件读取失败 (${response.status})`);
  const events = [];
  new SSEParser(item => events.push(item)).push(await response.text());
  return events;
}

export async function uploadArtifact(runId, file, {
  storage = globalThis.sessionStorage, fetchImpl = globalThis.fetch, onUnauthorized = () => {},
} = {}) {
  const token = getToken(storage);
  const response = await fetchImpl(`/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(file.name)}`, {
    method: 'PUT', body: file, headers: {Authorization: `Bearer ${token || ''}`},
  });
  if (response.status === 401) {
    resetIfCurrent(storage, token, onUnauthorized);
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === 'string' ? data.detail : `上传失败 (${response.status})`);
  }
  return response.json();
}
