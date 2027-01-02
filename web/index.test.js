import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { test } from 'node:test'
import './testing.js'

const { INSTANT_FROM, uploadFile, useFiles, useFolders, drivePlugin } = await import('./index.js')
const { Sha256 } = await import('./sha256.js')

test('分段算的哈希和一次算的一样', () => {
  for (const size of [0, 1, 55, 56, 64, 65, 1000, 100_003]) {
    const data = Uint8Array.from({ length: size }, (_, i) => i * 7 % 251), h = new Sha256()
    for (let i = 0; i < size; i += 777) h.update(data.subarray(i, i + 777))
    assert.equal(h.hex(), createHash('sha256').update(data).digest('hex'))
  }
})

test('换了文件夹，旧的结果来晚了不要', async () => {
  let folder = 1, done
  const late = new Promise((ok) => { done = ok })
  const it = useFiles({ api: { get: (path, p) => p.folder === 1 ? late : Promise.resolve({ items: ['新'], total: 1 }) } }, () => ({ folder }))
  const old = it.load()
  folder = 2
  await it.reload()
  done({ items: ['旧'], total: 9 })
  await old
  assert.deepEqual([it.files.value, it.total.value, it.loading.value], [['新'], 1, false])
})

test('文件夹的路径和编号互相找得到', async () => {
  const it = useFolders({ api: { get: async () => [{ id: 1, parent_id: null, name: '甲' }, { id: 2, parent_id: 1, name: '乙', files: 3 }] } })
  await it.load()
  assert.deepEqual([it.pathOf(2), it.idOfPath(['甲', '乙']), it.idOfPath(['没有']), it.countOf(it.byId.value.get(2))], [['甲', '乙'], 2, undefined, 3])
})

test('小文件直接传，大文件先问有没有', async () => {
  const sent = []
  const host = { api: { uploadPlain: async (path, form) => {
    sent.push([path, form.has('file'), form.get('sha256')])
    if (!form.has('file')) throw Object.assign(new Error('没有'), { data: { need_upload: true } })
    return { id: 1 }
  } } }
  await uploadFile(host, new File(['小'], 'a.txt'))
  const big = new Uint8Array(INSTANT_FROM)
  await uploadFile(host, new File([big], 'b.bin'))
  assert.deepEqual(sent, [['/files', true, null], ['/files', false, createHash('sha256').update(big).digest('hex')], ['/files', true, null]])
})

test('真的框架收得下，页面的地址没变', async () => {
  const { createKit } = await import('eavekit-web')
  const page = { id: 'page', path: '/here', title: '这一页', component: {}, fits: ['page'] }
  const [block] = createKit({ host: {}, plugins: [drivePlugin({ blocks: [page] })], strict: true }).blocks
  assert.deepEqual([block.key, block.at], ['drive:/here', ['page']])
  assert.deepEqual(createKit({ host: {}, plugins: [drivePlugin()], strict: true }).blocks, [])
})

test('公开地址按宽度拼，不公开的没有', async () => {
  const { linkOf, timeOf } = await import('./index.js')
  const host = {}, f = { open_path: '/drive/open/abc.jpg', open_url: 'https://example.com/api/drive/open/abc.jpg' }
  assert.deepEqual([linkOf(host, f), linkOf(host, f, 800), linkOf(host, { open_path: null })], [f.open_url, 'https://example.com/api/drive/open/abc-800.webp', ''])
  globalThis.location = { href: 'https://a.test/admin' }
  assert.equal(linkOf({ url: (p) => `/x${p}` }, { open_path: '/drive/open/abc' }, 400), 'https://a.test/x/drive/open/abc-400.webp')
  delete globalThis.location
  assert.equal(timeOf('2027-01-02T03:04:05'), timeOf('2027-01-02T11:04:05+08:00')) // 没写时区的是 UTC
})

test('设为公开以后重新取文件夹', async () => {
  const asked = []
  const it = useFolders({ api: { get: async (p) => { asked.push(p); return [] }, put: async (p, b) => { asked.push([p, b]) } } })
  await it.setOpen(3, true)
  assert.deepEqual(asked, [['/files/folders/3/open', { open: true }], '/files/folders'])
})

test('现成的页面放在 /drive，中英文都有标题', async () => {
  const { default: make } = await import('./page.js')
  const [block] = make({ lang: 'en', api: {} }).blocks
  assert.deepEqual([block.path, block.perm, block.label(), make({ api: {} }).blocks[0].label()], ['/drive', 'files:view', 'Drive', '网盘'])
})

test('照旧写 drivePlugin() 的站点不多出页面', async () => {
  assert.deepEqual(drivePlugin(), { ...drivePlugin(), blocks: [] })
})
