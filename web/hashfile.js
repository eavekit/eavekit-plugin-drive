// 算文件的 SHA-256（秒传用）：优先放后台线程；浏览器不支持时在页面里分段算。onProgress(已算字节)
import { Sha256 } from './sha256.js'

function inWorker(file, onProgress) {
  return new Promise((resolve, reject) => {
    const w = new Worker(new URL('./sha256.worker.js', import.meta.url), { type: 'module' })
    w.onmessage = ({ data }) => {
      if (data.done != null) return onProgress?.(data.done)
      w.terminate()
      if (data.hex) resolve(data.hex)
      else reject(new Error(data.error || '计算校验值失败，请重试')) // i18n: 不会显示，sha256File 接住后改在页面里算
    }
    w.onerror = (e) => { w.terminate(); reject(new Error(e.message || '计算校验值失败，请重试')) } // i18n: 同上
    w.postMessage({ file })
  })
}

async function inPage(file, onProgress) {
  const h = new Sha256()
  const step = 2 * 1024 * 1024
  for (let off = 0; off < file.size; off += step) {
    h.update(new Uint8Array(await file.slice(off, off + step).arrayBuffer()))
    onProgress?.(Math.min(off + step, file.size))
    await new Promise((r) => setTimeout(r))
  }
  return h.hex()
}

export async function sha256File(file, onProgress) {
  if (typeof Worker !== 'undefined') {
    try { return await inWorker(file, onProgress) } catch { /* 后台线程起不来时退回页面里算 */ }
  }
  return inPage(file, onProgress)
}
