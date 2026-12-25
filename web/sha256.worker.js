// 在后台线程里算整个文件的 SHA-256，免得大文件卡住页面。收 { file }，发 { done } 进度和最后的 { hex }
import { Sha256 } from './sha256.js'

const STEP = 4 * 1024 * 1024

self.onmessage = async ({ data: { file } }) => {
  try {
    const h = new Sha256()
    for (let off = 0; off < file.size; off += STEP) {
      h.update(new Uint8Array(await file.slice(off, off + STEP).arrayBuffer()))
      self.postMessage({ done: Math.min(off + STEP, file.size) })
    }
    self.postMessage({ hex: h.hex() })
  } catch (e) {
    self.postMessage({ error: String(e?.message || e) })
  }
}
