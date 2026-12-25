// 能在线编辑的文本类文件，和后端 eavekit_drive/api/edit.py 的 EDITABLE、MAX_EDIT 一致
export const TEXT_EXTS = new Set(['txt', 'md', 'csv', 'json', 'yaml', 'yml', 'toml', 'ini', 'log', 'py', 'js', 'ts', 'sh',
  'c', 'cpp', 'h', 'java', 'tex', 'css', 'sql', 'r', 'm'])
export const MAX_EDIT = 2 * 1024 * 1024
export const isText = (f) => !!f && TEXT_EXTS.has(f.ext) && (f.size || 0) <= MAX_EDIT
