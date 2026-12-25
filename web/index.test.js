import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { register } from 'node:module'
import { test } from 'node:test'

// 检查时不装 vue 和 eavekit-web，给最小的替身
const fake = {
  vue: 'export const ref = value => ({ value }), computed = get => ({ get value () { return get() } })',
  'eavekit-web': 'export const definePlugin = x => x'
}
const hook = `const fake = ${JSON.stringify(fake)}
export const resolve = (name, at, next) => fake[name] ? { url: 'data:text/javascript,' + encodeURIComponent(fake[name]), shortCircuit: true } : next(name, at)`
register(`data:text/javascript,${encodeURIComponent(hook)}`)
const { INSTANT_FROM, uploadFile, useFiles, useFolders } = await import('./index.js')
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
