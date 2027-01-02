// 上传和秒传。大文件怎么分块、进度条长什么样由站点定，这里不管。
import { sha256File } from './hashfile.js'

// 小于这么多的文件直接传，不值得先算一遍
export const INSTANT_FROM = 1024 * 1024

// 秒传：先算哈希问服务器，网盘里已经有这份内容就直接返回结果，没有或者算不出来返回 null，接着正常上传。
// path 是 /files 或 /files/编号/versions，form 是正常上传用的表单，里面的文件不会发出去。
// onHash(已算字节)，onHashed 是算完了、正在问服务器。
export async function instant(host, path, form, file, { onHash, onHashed } = {}) {
  let sha
  try { sha = await sha256File(file, onHash) } catch { return null }
  onHashed?.()
  const fd = new FormData()
  for (const [k, v] of form.entries()) if (!(v instanceof Blob)) fd.append(k, v)
  fd.append('sha256', sha)
  fd.append('size', String(file.size))
  fd.append('filename', file.name || '未命名') // i18n: 存下来的文件名
  if (file.type) fd.append('mime', file.type)
  try {
    return await host.api.uploadPlain(path, fd)
  } catch (e) {
    if (host.needUpload ? host.needUpload(e) : e.data?.need_upload) return null
    throw e
  }
}

// onProgress(已传字节) 由站点的 uploadPlain 调，站点没做就没有
async function send(host, path, file, fields, opts) {
  const form = new FormData()
  for (const [k, v] of Object.entries(fields)) if (v != null && v !== '') form.append(k, v)
  form.append('file', file)
  const found = file.size >= INSTANT_FROM ? await instant(host, path, form, file, opts) : null
  return found || host.api.uploadPlain(path, form, { onProgress: opts?.onProgress })
}

// 传一个新文件，fields 里可以有 folder_id、tags、remark。有自己的上传进度和分块上传的站点不用它，直接用 instant
export const uploadFile = (host, file, fields = {}, opts = {}) => send(host, '/files', file, fields, opts)

// 传成 id 这个文件的新版本，fields 里可以有 note
export const uploadVersion = (host, id, file, fields = {}, opts = {}) => send(host, `/files/${id}/versions`, file, fields, opts)
