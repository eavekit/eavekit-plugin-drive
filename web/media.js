// 网盘里的音视频、网页和程序文件，和后端 eavekit_drive/media.py 一致。
// 服务器不转码：视频按原样在浏览器里放，封面由浏览器截一帧传上去。

export const VIDEO_EXTS = new Set(['mp4', 'm4v', 'mov', 'webm', 'mkv', 'avi'])
export const AUDIO_EXTS = new Set(['mp3', 'wav', 'm4a', 'aac', 'flac', 'ogg', 'opus'])
export const SANDBOX_EXTS = new Set(['html', 'htm', 'svg'])
export const PROGRAM_EXTS = new Set(['exe', 'msi', 'apk', 'bat', 'cmd', 'ps1', 'vbs', 'jar', 'dll', 'deb', 'rpm', 'dmg', 'appimage', 'iso'])

export const isVideo = (f) => !!f && VIDEO_EXTS.has(f.ext)
export const isAudio = (f) => !!f && AUDIO_EXTS.has(f.ext)
export const canPlay = (f) => isVideo(f) || isAudio(f) || (!!f && SANDBOX_EXTS.has(f.ext))

export function fmtDuration(s) {
  if (!s) return ''
  const t = Math.round(s)
  const h = Math.floor(t / 3600)
  const m = Math.floor((t % 3600) / 60)
  const ss = String(t % 60).padStart(2, '0')
  return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`
}

const POSTER_SIDE = 960

// 从视频里截一帧：第 10% 处，最多第 3 秒，躲开片头黑屏。浏览器放不了的编码返回 null
export function grabFrame(src, timeout = 20000) {
  return new Promise((resolve) => {
    const v = document.createElement('video')
    const url = typeof src === 'string' ? src : URL.createObjectURL(src)
    let done = false
    const end = (r) => {
      if (done) return
      done = true
      clearTimeout(timer)
      v.removeAttribute('src')
      v.load()
      if (typeof src !== 'string') URL.revokeObjectURL(url)
      resolve(r)
    }
    const timer = setTimeout(() => end(null), timeout)
    v.muted = true
    v.playsInline = true
    v.preload = 'auto'
    v.onerror = () => end(null)
    v.onloadedmetadata = () => {
      const d = Number.isFinite(v.duration) ? v.duration : 0
      v.currentTime = d ? Math.min(3, d * 0.1) : 0
    }
    v.onseeked = () => {
      const w = v.videoWidth
      const h = v.videoHeight
      if (!w || !h) return end(null)
      const k = Math.min(1, POSTER_SIDE / Math.max(w, h))
      const c = document.createElement('canvas')
      c.width = Math.round(w * k)
      c.height = Math.round(h * k)
      c.getContext('2d').drawImage(v, 0, 0, c.width, c.height)
      c.toBlob((blob) => end(blob ? { blob, duration: Number.isFinite(v.duration) ? v.duration : 0, width: w, height: h } : null), 'image/jpeg', 0.85)
    }
    v.src = url
  })
}

// 截一帧传成这个视频的封面，返回接口给的文件信息；截不出来返回 null。api 要有 uploadPlain(path, FormData)
export async function sendPoster(api, id, src) {
  const r = await grabFrame(src)
  if (!r) return null
  const fd = new FormData()
  fd.append('image', r.blob, 'poster.jpg')
  if (r.duration) fd.append('duration', String(r.duration))
  fd.append('width', String(r.width))
  fd.append('height', String(r.height))
  return api.uploadPlain(`/files/${id}/poster`, fd)
}
