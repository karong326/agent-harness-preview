const LIMIT = 8_000_000;
const CONDITIONS = new Set(['auto', 'exists', 'contains', 'exact', 'valid_json']);

function path(value) {
  const name = String(value || '').replaceAll('\\', '/');
  const parts = name.split('/');
  if (!name || name.length > 240 || name.startsWith('/') || /[:\x00-\x1f]/.test(name) ||
      parts.some(part => ['', '.', '..'].includes(part)) || parts[0].toLowerCase() === '.harness') {
    throw new Error('请使用工作区内的文件名，不能使用越界路径或保留目录');
  }
  return name;
}

export function buildRequirements(draft, {allowDefaults=false}={}) {
  const objective = String(draft.objective || '').trim();
  if (!objective) throw new Error('请填写任务目标');
  const rows=allowDefaults ? (draft.outputs||[]).filter(item=>String(item.path||'').trim()||item.expected||(item.condition&&!['auto','exists'].includes(item.condition))) : (draft.outputs||[]);
  const outputs = rows.map(item => {
    const condition = item.condition || 'auto';
    if (!CONDITIONS.has(condition)) throw new Error('请选择复核方式');
    const expected = ['contains', 'exact'].includes(condition) ? String(item.expected || '') : '';
    if (['contains', 'exact'].includes(condition) && !expected) throw new Error('请填写要匹配的内容');
    return {path: path(item.path), condition, expected};
  });
  if ((!allowDefaults && !outputs.length) || outputs.length > 20) throw new Error('请添加至多 20 个交付文件');
  if (new Set(outputs.map(item => item.path.toLowerCase())).size !== outputs.length) throw new Error('交付文件名不能重复');
  const inputs = {};
  const inputNames = new Set();
  for (const [name, content] of Object.entries(draft.inputs || {})) {
    const normalized = path(name);
    if (inputNames.has(normalized.toLowerCase())) throw new Error('资料文件名不能重复');
    inputNames.add(normalized.toLowerCase());
    inputs[normalized] = String(content);
  }
  if (Object.keys(inputs).length > 20 || Object.values(inputs).reduce((n, text) => n + new TextEncoder().encode(text).length, 0) > LIMIT) {
    throw new Error('文本资料最多 20 份，总大小不能超过 8 MB');
  }
  return {objective, outputs, inputs, quality_requirements: String(draft.quality_requirements || '')};
}

export async function readTextFiles(files) {
  if (files.length > 20 || files.reduce((sum, file) => sum + file.size, 0) > LIMIT) throw new Error('文本资料最多 20 份，总大小不能超过 8 MB');
  const result = {};
  const names = new Set();
  for (const file of files) {
    const name = path(file.name);
    if (names.has(name.toLowerCase())) throw new Error('资料文件名不能重复');
    names.add(name.toLowerCase());
    let text;
    try { text = new TextDecoder('utf-8', {fatal: true}).decode(await file.arrayBuffer()); }
    catch { throw new Error(`${name} 不是有效的 UTF-8 文本，请转换后添加`); }
    if (text.includes('\0')) throw new Error(`${name} 含有二进制内容，请添加文本资料`);
    result[name] = text;
  }
  return result;
}
