// 网盘插件的前端逻辑：文件夹树、文件列表、回收站、后台处理进度、上传。页面和样式由站点自己写。
//
// host.api 要有 get(path, params)、post(path, body)、put(path, body)、del(path, params)、uploadPlain(path, FormData)，
// 都返回数据，出错时抛错。秒传没对上时后端回一个错误，host.needUpload(错误) 认出它，不写就看 错误.data.need_upload。
// 列表自己取数，出错交给 onError；改动的函数出错照样抛给页面，由页面提示。
import { computed, ref } from 'vue'
import { definePlugin } from 'eavekit-web'

export { INSTANT_FROM, instant, uploadFile, uploadVersion } from './upload.js'
export { sha256File } from './hashfile.js'

export const drivePlugin = ({ blocks = [] } = {}) => definePlugin({ name: 'drive', protocol: '0.1', blocks })

const BASE = '/files'

// 只认最后一次：换了文件夹之后，上一个文件夹晚到的响应要丢掉
function latest() {
  let n = 0
  return () => {
    const my = ++n
    return () => my === n
  }
}

// 看得到的文件夹。一次取全，树、路径和子文件夹都从这里算
export function useFolders(host) {
  const folders = ref([])
  const byId = computed(() => new Map(folders.value.map((f) => [f.id, f])))
  const tree = computed(() => {
    const nodes = new Map(folders.value.map((f) => [f.id, { ...f, children: [] }]))
    const roots = []
    for (const n of nodes.values()) (nodes.get(n.parent_id)?.children || roots).push(n)
    return roots
  })

  async function load() { folders.value = await host.api.get(`${BASE}/folders`) }

  // 从最上层到 id 的各级文件夹，根目录是空的
  function chain(id) {
    const out = []
    for (let f = byId.value.get(id); f; f = byId.value.get(f.parent_id)) out.unshift(f)
    return out
  }
  const pathOf = (id) => chain(id).map((f) => f.name)
  // 按各级名字找编号，空的是根目录 null，找不到是 undefined
  function idOfPath(names) {
    let cur = null
    for (const name of names) {
      const f = folders.value.find((x) => x.parent_id === cur && x.name === name)
      if (!f) return undefined
      cur = f.id
    }
    return cur
  }
  const childrenOf = (id) => folders.value.filter((f) => f.parent_id === id).sort((a, b) => a.name.localeCompare(b.name, 'zh'))
  // 里面直接有几项，文件夹和文件都算
  const countOf = (f) => folders.value.filter((x) => x.parent_id === f.id).length + (f.files || 0)

  async function create(name, parentId = null) {
    const f = await host.api.post(`${BASE}/folders`, { name, parent_id: parentId })
    await load()
    return f
  }
  // body 里可以有 name、restricted，改存储级别时有 storage、replicas、server_copy
  async function update(id, body) {
    const f = await host.api.put(`${BASE}/folders/${id}`, body)
    await load()
    return f
  }
  // 连同里面的东西放进回收站
  async function remove(id) {
    await host.api.del(`${BASE}/folders/${id}`)
    await load()
  }
  // 设为公开之前看一眼会公开多少：{files, images, kept, folders, closed}
  const lookOpen = (id) => host.api.get(`${BASE}/folders/${id}/open`)
  // 设为公开或取消，要有 files:publish。设为公开之前先让人确认
  async function setOpen(id, open) {
    const f = await host.api.put(`${BASE}/folders/${id}/open`, { open })
    await load()
    return f
  }
  return { folders, byId, tree, load, chain, pathOf, idOfPath, childrenOf, countOf, create, update, remove, lookOpen, setOpen }
}

// 接口地址换成浏览器能直接打开的。站点的接口不在 /api 下面时写 host.url
export const urlOf = (host, path) => (host.url ? host.url(path) : `/api${path}`)
// 后端给的时间没写时区时是 UTC
export const timeOf = (text) => Date.parse(/(Z|[+-]\d\d:?\d\d)$/.test(text) ? text : `${text}Z`)
// 公开地址的宽度，0 是原尺寸
export const WIDTHS = [0, 1600, 800, 400]
// 文件的公开网址，不公开的返回空。width 是这么宽的 WebP，只有图片有
export function linkOf(host, f, width = 0) {
  if (!f?.open_path) return ''
  const full = f.open_url || new URL(urlOf(host, f.open_path), globalThis.location?.href).href
  return width ? full.replace(/(\.[a-z0-9]+)?$/, `-${width}.webp`) : full
}
// 选图用，例如写作插图：公开文件夹里的图片，用法和 useFiles 一样。网址用 linkOf 取
export const useOpenImages = (host, params = () => ({}), opts) => useFiles(host, () => ({ ...params(), opened: true, kind: 'image' }), opts)

// 一页文件。params 是返回筛选条件的函数，条件有 folder、recursive、q、kind、tag、sort，folder 是编号或 'root'
export function useFiles(host, params = () => ({}), { size = 60, onError = () => {} } = {}) {
  const files = ref([])
  const total = ref(0)
  const page = ref(1)
  const loading = ref(false)
  const turn = latest()

  async function load() {
    const fresh = turn()
    loading.value = true
    try {
      const r = await host.api.get(BASE, { ...params(), page: page.value, page_size: size })
      if (!fresh()) return
      files.value = r.items
      total.value = r.total
    } catch (e) { if (fresh()) onError(e) } finally { if (fresh()) loading.value = false }
  }
  // 换了条件，回到第一页
  function reload() {
    page.value = 1
    return load()
  }
  return { files, total, page, loading, load, reload }
}

// 改文件的几个动作，targetId 为 null 是根目录
export function fileActions(host) {
  const ids = (list) => list.join(',')
  return {
    // 建一个文本文件，扩展名写在 name 里
    create: (name, folderId = null, content = '') => host.api.post(`${BASE}/new`, { name, folder_id: folderId, content }),
    // 有同名文件时后端会改名，以返回的 name 为准
    rename: (id, name) => host.api.put(`${BASE}/${id}`, { name }),
    move: (fileIds, folderIds, targetId) => host.api.post(`${BASE}/move`, { file_ids: fileIds, folder_ids: folderIds, target_id: targetId }),
    copy: (fileIds, folderIds, targetId) => host.api.post(`${BASE}/copy`, { file_ids: fileIds, folder_ids: folderIds, target_id: targetId }),
    // 删除前看看站点别处有没有在用
    usage: (fileIds) => host.api.get(`${BASE}/usage`, { ids: ids(fileIds) }),
    // 改标签和备注
    update: (id, body) => host.api.put(`${BASE}/${id}`, body),
    // 放进回收站
    remove: (fileIds) => host.api.del(BASE, { ids: ids(fileIds) })
  }
}

// 回收站。folders 是 useFolders 的结果，用来算原来的位置
export function useTrash(host, folders, { size = 200, onError = () => {} } = {}) {
  const rows = ref([]) // 文件夹在前，每行有 key、isFolder、path
  const total = ref(0)
  const page = ref(1)
  const keepDays = ref(0) // 满几天自动永久删除，0 是不自动删
  const loading = ref(false)
  const turn = latest()

  async function load() {
    const fresh = turn()
    loading.value = true
    try {
      const t = await host.api.get(`${BASE}/trash`, { page: page.value, page_size: size })
      if (!fresh()) return
      total.value = t.total || 0
      keepDays.value = t.keep_days || 0
      rows.value = [
        ...t.folders.map((f) => ({ ...f, key: 'd' + f.id, isFolder: true, path: '/' + folders.pathOf(f.parent_id).join('/') })),
        ...t.files.map((f) => ({ ...f, key: 'f' + f.id, deleted_at: f.updated_at }))
      ]
    } catch (e) { if (fresh()) onError(e) } finally { if (fresh()) loading.value = false }
  }
  const param = (row) => ({ [row.isFolder ? 'folder_ids' : 'ids']: row.id })
  async function restore(row) {
    await host.api.post(`${BASE}/restore?${new URLSearchParams(param(row))}`)
    await folders.load()
    load()
  }
  // 永久删除，只有管理员能做，后端会要求重新验证身份
  async function purge(row) {
    await host.api.del(`${BASE}/purge`, param(row))
    load()
  }
  return { rows, total, page, keepDays, loading, load, restore, purge }
}

// 缩略图和文字在后台做。watch 开始盯着，做完了调一次 onIdle 让页面刷新；页面关掉时调 stop
export function useProcessing(host, { onIdle = () => {}, every = 4000 } = {}) {
  const jobs = ref({}) // {种类: {状态: 数量}}，网盘自己的种类是 derive，其余的由站点定
  const pending = (kind) => (jobs.value[kind]?.queued || 0) + (jobs.value[kind]?.running || 0)
  const queued = computed(() => pending('derive'))
  let timer = null

  async function load() { jobs.value = await host.api.get(`${BASE}/jobs`) }
  function stop() {
    clearInterval(timer)
    timer = null
  }
  function watch() {
    if (timer) return
    timer = setInterval(async () => {
      try { await load() } catch { return } // 断网时先不管，下次再看
      if (timer && !queued.value) {
        stop()
        onIdle()
      }
    }, every)
  }
  return { jobs, queued, pending, load, watch, stop }
}
