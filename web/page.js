// 现成的网盘页，在后台安装时由插件管理加载。站点也可以不用它，照 index.js 自己写
import { h, reactive } from 'vue'
import { createDetail } from './detail.js'
import { drivePlugin, fileActions, timeOf, uploadFile, urlOf, useFiles, useFolders, useProcessing, useTrash } from './index.js'
import { AUDIO_EXTS, isVideo, sendPoster } from './media.js'
import { ago, hint, inZone, page, size, t } from './parts.js'
import { words } from './words.js'

const SIZE = 60, ROOT = 'root'
const KINDS = ['image', 'pdf', 'office', 'text', 'video', 'archive'], SORTS = ['-created', 'created', 'name', '-size', 'size']
const FOLDER = 'M3 5h7l2 3h9v11H3z'
const kept = (key, value) => { try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value) } catch { return null } } // 有的浏览器不让存

export const createPage = (host) => {
  inZone(host)
  const can = (...perms) => !host.can || perms.every((p) => host.can(p))
  const at = reactive({ here: null, q: '', kind: '', sort: '-created' })
  let k
  const wrong = (e) => { k.s.wrong = e.message }
  const dir = useFolders(host), act = fileActions(host), trash = useTrash(host, dir, { onError: wrong })
  const files = useFiles(host, () => ({ ...(at.q.trim() ? { q: at.q.trim() } : { folder: at.here ?? ROOT, sort: at.sort }), ...(at.kind && { kind: at.kind }) }), { size: SIZE, onError: wrong })
  const work = useProcessing(host, { onIdle: () => files.load(), every: 2000 })
  const folderNow = () => dir.byId.value.get(at.here)
  const allOpen = () => !at.q && !!folderNow()?.opened // 整页都是公开的，上面已经写了，不用每个再标
  const isOpen = (id) => !!dir.byId.value.get(id)?.opened

  const space = async () => { if (can('files:upload')) k.s.space = await host.api.get('/files/space') }
  const refresh = async () => { await Promise.all([dir.load(), files.load(), space()]); if (at.here && !folderNow()) go(null) }
  const clear = () => Object.assign(k.s, { picked: [], dirs: [], moving: null, open: null, adding: false, editing: false, file: null })
  const go = (id) => { clear(); k.say(''); Object.assign(at, { here: id, q: '' }); k.soon(files.reload) }
  const done = async (text) => { clear(); await refresh(); k.say(text) }

  // ---------------- 上传 ----------------
  const upload = (list) => k.run(async () => {
    const all = [...list], to = at.here, failed = [], got = []
    for (const [i, file] of all.entries()) {
      const show = (n) => { k.s.sending = t('sending', { i: i + 1, all: all.length, name: file.name, part: file.size ? Math.floor(n / file.size * 100) : 100 }) }
      show(0)
      try {
        const f = await uploadFile(host, file, { folder_id: to }, { onProgress: show })
        got.push(f)
        if (isVideo(f)) await sendPoster(host.api, f.id, file).catch(() => {}) // 截不出封面不算上传失败
      } catch (e) { failed.push(`${file.name}：${e.message}`) }
    }
    k.s.sending = ''
    await refresh()
    if (got.length) { k.say(t('sent', { n: got.length })); await work.load(); work.watch() }
    if (got.length === 1 && all.length === 1) await detail.show(k, got[0].id)
    if (failed.length) throw new Error(t('send.failed', { n: failed.length, why: failed.slice(0, 3).join('\n') }))
  })
  const may = () => can('files:upload') && k.s.tab === 'files' && !k.s.busy
  const drop = { onDragover: (e) => { if (may() && e.dataTransfer?.types.includes('Files')) { e.preventDefault(); k.s.over = true } }, onDragleave: (e) => { if (!e.currentTarget.contains(e.relatedTarget)) k.s.over = false },
    onDrop: (e) => { k.s.over = false; if (may() && e.dataTransfer.files.length) { e.preventDefault(); upload(e.dataTransfer.files) } } }
  const paste = (e) => { if (may() && e.clipboardData?.files.length && !e.target.closest?.('input, textarea')) { e.preventDefault(); upload(e.clipboardData.files) } }
  const chooser = () => h('label', { class: { pick: true, main: true, off: k.s.busy } }, [t('upload'), h('input', { type: 'file', multiple: true, disabled: k.s.busy, onChange: (e) => { const list = [...e.target.files]; e.target.value = ''; upload(list) } })])

  // ---------------- 移动、复制、删除 ----------------
  /** 选中的里面有几个是公开的。整个文件夹按它自己算 */
  const opened = (list, dirs) => list.filter((f) => f.opened).length + dirs.filter(isOpen).length
  const mover = () => {
    const { how, files: list, dirs } = k.s.moving, inside = (f) => dir.chain(f.id).some((x) => dirs.includes(x.id)), target = k.s.moving.to
    const into = isOpen(target) && (list.some((f) => !f.opened) || dirs.some((id) => !isOpen(id))), leave = how === 'move' && !isOpen(target) && opened(list, dirs)
    const rows = [], walk = (nodes, deep) => nodes.forEach((n) => { rows.push([n, deep]); walk(n.children, deep + 1) })
    walk(dir.tree.value, 1)
    const option = (id, name, deep, note, off) => h('button', { type: 'button', key: id ?? 0, disabled: off || k.s.busy, 'aria-pressed': target === id, style: { '--deep': deep }, onClick: () => { k.s.moving.to = id } }, [name, note && h('small', note)])
    return h('div', { class: 'note', role: 'group', 'aria-label': how === 'move' ? t('move.to') : t('copy.to') }, [
      h('b', how === 'move' ? t('move.to') : t('copy.to')),
      h('div', { class: 'places' }, [option(null, t('root'), 0), ...rows.map(([n, deep]) => option(n.id, n.name, deep, mark(n), inside(n)))]),
      into && h('p', { class: 'bad' }, t('move.into.open')),
      leave > 0 && h('p', { class: 'bad' }, t('move.out.open')),
      h('div', { class: 'acts' }, [
        k.main(how === 'move' ? t('move') : t('copy'), async () => { await act[how](list.map((f) => f.id), dirs, target); await done(how === 'move' ? t('moved') : t('copied')) }, { disabled: target === undefined }),
        k.button(t('cancel'), () => { k.s.moving = null })])
    ])
  }
  const move = (how, list, dirs = []) => () => { k.say(''); Object.assign(k.s, { moving: { how, files: list, dirs, to: undefined }, open: null }) }
  const remove = async (list, dirs) => { if (list.length) await act.remove(list.map((f) => f.id)); for (const id of dirs) await host.api.del(`/files/folders/${id}`); await done(t('trashed')) }
  const why = (list, dirs) => opened(list, dirs) ? t('trash.open') : t('trash.why')
  const fetchUrl = (list) => urlOf(host, `/files/download?ids=${list.map((f) => f.id).join(',')}`)
  const save = (list) => host.download ? k.act(t('download'), () => host.download(`/files/download?ids=${list.map((f) => f.id).join(',')}`)) : h('a', { class: 'button', href: fetchUrl(list), download: '' }, t('download'))

  const detail = createDetail(host, { act, can, dir, files, move, save, remove, why, refresh, work })

  // ---------------- 文件夹 ----------------
  const mark = (f) => f.open ? t('open') : f.opened ? t('open.by') : f.restricted ? t('restricted') : ''
  const askOpen = async (f) => { k.s.open = { ...await dir.lookOpen(f.id), id: f.id } }
  const openBox = () => {
    const o = k.s.open
    return h('div', { class: 'note', role: 'group', 'aria-label': t('open.ask') }, [
      h('b', t('open.ask')),
      h('p', o.closed ? t('open.closed') : t('open.what', { files: o.files, images: o.images, folders: o.folders })),
      !o.closed && h('ul', { class: 'points' }, [t('open.who'), t('open.later'), t('open.clean'), o.kept > 0 && t('open.kept', { n: o.kept })].filter(Boolean).map((x) => h('li', x))),
      h('div', { class: 'acts' }, [!o.closed && k.main(t('open.set'), async () => { await dir.setOpen(o.id, true); await done(t('open.done')) }), k.button(t('cancel'), () => { k.s.open = null })])
    ])
  }
  const submit = (go) => (e) => { e.preventDefault(); k.run(go) }
  const nameForm = (label, yes, go, more) => h('form', { class: 'note', onSubmit: submit(go) }, [
    k.field(label, { maxlength: 255, value: k.s.name, onInput: (e) => { k.s.name = e.target.value }, onVnodeMounted: ({ el }) => el.querySelector('input')?.focus() }), more,
    h('div', { class: 'acts' }, [h('button', { class: 'main', disabled: k.s.busy || !k.s.name.trim() }, yes), k.button(t('cancel'), () => Object.assign(k.s, { adding: false, editing: false }))])])
  const check = (key, name) => h('label', { class: 'check' }, [h('input', { type: 'checkbox', checked: k.s[key], onChange: (e) => { k.s[key] = e.target.checked } }), name])
  const folderTools = (f) => [
    can('files:edit') && k.button(t('edit'), () => Object.assign(k.s, { editing: true, adding: false, open: null, name: f.name, lock: f.restricted })),
    can('files:edit') && k.button(t('move'), move('move', [], [f.id])),
    can('files:publish') && (f.open
      ? k.sure('shut', t('open.stop'), t('open.stop.why'), t('open.stop'), async () => { await dir.setOpen(f.id, false); await done(t('open.stopped')) })
      : !f.opened && !f.restricted && k.act(t('open.set'), () => askOpen(f))),
    can('files:delete') && k.sure('dir', t('delete'), f.opened ? t('trash.open') : t('trash.folder'), t('delete'), async () => { const up = f.parent_id; await dir.remove(f.id); at.here = up; await done(t('trashed')) })
  ]

  // ---------------- 列表 ----------------
  const flip = (key, id) => { const now = k.s[key]; k.s[key] = now.includes(id) ? now.filter((x) => x !== id) : [...now, id] }
  const tick = (key, id, name) => h('input', { type: 'checkbox', checked: k.s[key].includes(id), 'aria-label': t('pick', { name }), onChange: () => flip(key, id) })
  const face = (f) => {
    const src = f.preview_key && f.derive_state === 'done' && (f.lqip || f.poster || f.ext === 'pdf') && !k.s.broken.includes(f.id) && urlOf(host, `/files/${f.id}/thumb?k=${f.preview_key}`)
    return h('span', { class: 'face' }, src ? h('img', { src, alt: '', loading: 'lazy', onError: () => { k.s.broken.push(f.id) } }) : h('b', { class: { sound: AUDIO_EXTS.has(f.ext) } }, f.ext.toUpperCase() || '—'))
  }
  const fileItem = (f) => h('li', { key: `f${f.id}`, class: { item: true, on: k.s.picked.includes(f.id) || k.s.file?.id === f.id } }, [
    tick('picked', f.id, f.name),
    h('button', { type: 'button', class: 'name', title: f.name, onClick: () => k.run(() => detail.show(k, f.id)) }, [face(f), h('span', { class: 'told' }, [h('b', f.name), h('small', [size(f.size), ' · ', ago(timeOf(f.created_at)), at.q && f.path !== '/' && ` · ${f.path}`]), f.snippet && h('small', f.snippet), f.opened && !allOpen() && h('small', { class: 'tag' }, t('open'))])])
  ])
  const folderItem = (f) => h('li', { key: `d${f.id}`, class: { item: true, dir: true, on: k.s.dirs.includes(f.id) } }, [
    tick('dirs', f.id, f.name),
    h('button', { type: 'button', class: 'name', title: f.name, onClick: () => go(f.id) }, [h('span', { class: 'face' }, h('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true' }, h('path', { d: FOLDER }))), h('span', { class: 'told' }, [h('b', f.name), h('small', t('count', { n: dir.countOf(f) })), mark(f) && !(f.opened && allOpen()) && h('small', { class: { tag: true, lock: !f.opened } }, mark(f))])])
  ])
  const list = () => {
    const dirs = at.q || at.kind ? [] : dir.childrenOf(at.here), rows = files.files.value, pages = Math.ceil(files.total.value / SIZE)
    const turn = (n) => () => { files.page.value += n; k.soon(files.load) }
    return [
      dirs.length || rows.length ? h('ul', { class: { items: true, grid: k.s.grid } }, [...dirs.map(folderItem), ...rows.map(fileItem)])
        : !files.loading.value && h('div', { class: 'empty' }, [h('p', at.q || at.kind ? t('none.match') : t('none')), !at.q && !at.kind && can('files:upload') && h('p', h('small', t('none.how')))]),
      pages > 1 && h('div', { class: 'acts pages' }, [k.button(t('back'), turn(-1), { disabled: files.page.value < 2 }), h('span', t('page', { n: files.page.value, all: pages })), k.button(t('next'), turn(1), { disabled: files.page.value >= pages })])
    ]
  }
  const chosen = () => {
    const list = files.files.value.filter((f) => k.s.picked.includes(f.id)), { dirs } = k.s
    return h('div', { class: 'acts bar' }, [
      h('span', t('picked', { n: list.length + dirs.length })),
      can('files:download') && list.length > 0 && !dirs.length && save(list),
      can('files:edit') && k.button(t('move'), move('move', list, dirs)), can('files:upload') && k.button(t('copy'), move('copy', list, dirs)),
      can('files:delete') && k.sure('picked', t('delete'), why(list, dirs), t('delete'), () => remove(list, dirs)),
      k.button(t('unpick'), () => Object.assign(k.s, { picked: [], dirs: [] }))])
  }
  const crumbs = () => h('nav', { class: 'crumbs', 'aria-label': t('where') }, [
    h('button', { type: 'button', 'aria-current': at.here === null ? 'page' : undefined, onClick: () => go(null) }, t('root')),
    ...dir.chain(at.here).flatMap((f) => [h('i', { 'aria-hidden': 'true' }, '/'), h('button', { type: 'button', key: f.id, 'aria-current': f.id === at.here ? 'page' : undefined, onClick: () => go(f.id) }, f.name)])])
  const select = (key, names, label) => h('select', { value: at[key], 'aria-label': label, onChange: (e) => { at[key] = e.target.value; k.soon(files.reload) } }, names.map(([v, name]) => h('option', { value: v }, name)))
  let timer
  const tools = () => h('div', { class: 'acts tools' }, [
    h('input', { type: 'search', placeholder: t('find'), 'aria-label': t('find'), maxlength: 100, value: at.q, onInput: (e) => { at.q = e.target.value; clearTimeout(timer); timer = setTimeout(() => k.soon(files.reload), 300) } }),
    select('kind', [['', t('kind.all')], ...KINDS.map((x) => [x, t(`kind.${x}`)])], t('kind')),
    !at.q && select('sort', SORTS.map((x) => [x, t(`sort.${x.replace('-', 'down_')}`)]), t('sort')),
    k.button(k.s.grid ? t('list') : t('grid'), () => { k.s.grid = !k.s.grid; kept('drive-grid', k.s.grid ? '1' : '0') })])
  const room = () => {
    const s = k.s.space
    if (!s) return null
    const low = s.free !== null && s.free < s.keep * 2, full = s.quota && s.used >= s.quota * 0.9
    return h('footer', [
      s.quota && h('meter', { min: 0, max: s.quota, high: s.quota * 0.9, optimum: 0, value: s.used, 'aria-label': t('space') }),
      h('small', { class: { bad: low || full } }, [s.quota ? t('space.of', { used: size(s.used), all: size(s.quota) }) : t('space.used', { used: size(s.used) }), s.free !== null && ` · ${t('space.free', { free: size(s.free) })}`, (low || full) && ` · ${t('space.low')}`])])
  }

  // ---------------- 回收站 ----------------
  const bin = () => [
    hint(trash.keepDays.value ? t('bin.days', { n: trash.keepDays.value }) : t('bin.keep')),
    trash.rows.value.length ? h('ul', trash.rows.value.map((r) => k.row(r.key, r.name + (r.isFolder ? '/' : ''), [r.path, r.isFolder ? '' : size(r.size)], [
      k.act(t('restore'), async () => { await trash.restore(r); k.say(t('restored')) }),
      can('files:purge') && k.sure(r.key, t('purge'), t('purge.why'), t('purge'), async () => { await trash.purge(r); k.say(t('purged')) })])))
      : !trash.loading.value && k.none(t('bin.none'))
  ]

  return page('drive', () => t('page.title'), {
    state: { tab: 'files', grid: kept('drive-grid') !== '0', picked: [], dirs: [], broken: [], file: null, moving: null, open: null, adding: false, editing: false, name: '', lock: false, over: false, sending: '', space: null, ...detail.state },
    enter: (me) => { k = me; document.addEventListener('paste', paste) },
    leave: () => { work.stop(); clearTimeout(timer); document.removeEventListener('paste', paste) },
    load: async () => {
      if (k.s.ready) return refresh()
      const asked = new URLSearchParams(globalThis.location?.search)
      await refresh()
      await work.load()
      if (work.queued.value) work.watch()
      if (asked.get('view') === 'trash') { k.s.tab = 'bin'; await trash.load() }
      if (/^\d+$/.test(asked.get('file') || '')) { await detail.show(k, Number(asked.get('file'))); at.here = k.s.file.folder_id; await files.reload() }
    },
    view: () => {
      const { s } = k, f = folderNow()
      const tabs = k.tabs(s.tab, [['files', t('tab.files')], ['bin', t('tab.bin')]], (tab) => { clear(); k.say(''); s.tab = tab; k.soon(tab === 'bin' ? trash.load : refresh) })
      if (s.tab === 'bin') return [tabs, ...bin()]
      return [
        tabs, tools(),
        h('div', { class: 'head' }, [at.q ? h('b', t('found', { n: files.total.value })) : crumbs(), h('div', { class: 'acts' }, [
          !at.q && f && folderTools(f),
          !at.q && can('files:upload') && [k.button(t('mkdir'), () => Object.assign(s, { adding: true, editing: false, open: null, name: '', lock: false })), chooser()]])]),
        !at.q && f?.opened && h('p', { class: 'open' }, [h('b', { class: 'tag' }, f.open ? t('open') : t('open.by')), ' ', t('open.here')]),
        s.adding && nameForm(t('mkdir.name'), t('create'), async () => { await host.api.post('/files/folders', { name: s.name.trim(), parent_id: at.here, restricted: s.lock }); await done(t('created')) }, can('files:restricted') && check('lock', t('restricted.set'))),
        s.editing && f && nameForm(t('mkdir.name'), t('save'), async () => { await dir.update(f.id, { name: s.name.trim(), ...(s.lock !== f.restricted && { restricted: s.lock }) }); await done(t('saved')) },
          can('files:restricted') && [check('lock', t('restricted.set')), s.lock && f.opened && h('p', { class: 'bad' }, t('restricted.open'))]),
        s.open && openBox(), s.moving && mover(),
        s.sending && h('p', { role: 'status', class: 'sending' }, s.sending),
        (s.picked.length > 0 || s.dirs.length > 0) && !s.moving && chosen(),
        h('div', { class: { board: true, split: !!s.file, over: s.over }, ...drop }, [h('div', { class: 'left' }, [list(), s.over && h('p', { class: 'drop' }, t('drop'))]), s.file && detail.view(k)]),
        work.queued.value > 0 && hint(t('working', { n: work.queued.value })),
        room()
      ]
    }
  })
}

export default (host) => drivePlugin({
  blocks: [{ id: 'all', path: '/drive', title: '网盘', label: () => words(host)('page.title'), component: createPage(host), fits: ['page'], perm: 'files:view' }] // i18n: 旧版框架只认 title
})
