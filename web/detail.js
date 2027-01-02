// 网盘页右边的文件详情：预览、公开地址、标签和备注、历史版本。只给 page.js 用
import { h } from 'vue'
import { linkOf, timeOf, uploadVersion, urlOf, WIDTHS } from './index.js'
import { isAudio, isVideo } from './media.js'
import { size, stamp, t } from './parts.js'

const PICTURES = new Set(['jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp'])

export const createDetail = (host, { act, can, move, save, remove, why, refresh, work }) => {
  const show = async (k, id) => {
    const file = await host.api.get(`/files/${id}`)
    Object.assign(k.s, { file, form: null, past: null, width: 0, moving: null })
  }
  const copy = (k, text) => async () => {
    try { await navigator.clipboard.writeText(text) } catch { throw new Error(t('copy.failed')) }
    k.say(t('copy.done'))
  }
  const preview = (f) => {
    const raw = (what) => urlOf(host, `/files/${f.id}/${what}?k=${f.raw_key}`), thumb = urlOf(host, `/files/${f.id}/thumb?k=${f.preview_key}`)
    if (f.raw_key && isVideo(f)) return h('video', { key: f.sha256, src: raw('raw'), controls: true, preload: 'metadata', poster: f.poster ? thumb : undefined })
    if (f.raw_key && isAudio(f)) return h('audio', { key: f.sha256, src: raw('raw'), controls: true, preload: 'metadata' })
    if (PICTURES.has(f.ext) && f.raw_key) return h('a', { href: raw('raw'), target: '_blank', rel: 'noopener' }, h('img', { key: f.sha256, src: raw('view'), alt: f.name, style: f.lqip ? { backgroundImage: `url(${f.lqip})` } : {} }))
    if (f.derive_state === 'done' && (f.lqip || f.ext === 'pdf')) return h(f.raw_key ? 'a' : 'span', f.raw_key ? { href: raw('raw'), target: '_blank', rel: 'noopener' } : {}, h('img', { key: f.sha256, src: thumb, alt: f.name }))
    return null
  }
  const address = (k, f) => {
    if (!f.opened) return can('files:publish') && h('p', h('small', t('link.none')))
    if (!f.open_path) return h('p', h('small', { class: 'bad' }, t('link.kept')))
    const pic = PICTURES.has(f.ext), link = linkOf(host, f, pic ? k.s.width : 0), name = f.name.replace(/\.[^.]*$/, '').replace(/[[\]\\]/g, '\\$&')
    return h('section', { class: 'link' }, [
      h('h3', t('link')),
      h('code', link),
      pic && h('label', { class: 'width' }, [h('span', t('link.width')), h('select', { value: k.s.width, onChange: (e) => { k.s.width = Number(e.target.value) } }, WIDTHS.map((w) => h('option', { value: w }, w ? t('link.webp', { w }) : t('link.full'))))]),
      h('div', { class: 'acts' }, [k.main(t('link.copy'), copy(k, link)), pic && k.act(t('link.markdown'), copy(k, `![${name}](${link})`))]),
      h('small', pic ? t('link.stay') : t('link.raw'))
    ])
  }
  const form = (k, f) => {
    const x = k.s.form, set = (key) => (e) => { x[key] = e.target.value }
    return h('form', { onSubmit: (e) => { e.preventDefault(); k.run(async () => {
      const tags = x.tags.split(/[,，]/).map((s) => s.trim()).filter(Boolean)
      await act.update(f.id, { ...(x.name.trim() !== f.name && { name: x.name.trim() }), tags, remark: x.remark.trim() || null })
      await refresh(); await show(k, f.id); k.say(t('saved'))
    }) } }, [
      k.field(t('name'), { maxlength: 255, value: x.name, onInput: set('name') }),
      k.field(t('tags'), { value: x.tags, placeholder: t('tags.how'), onInput: set('tags') }),
      k.field(t('remark'), { rows: 2, value: x.remark, onInput: set('remark') }, 'textarea'),
      h('div', { class: 'acts' }, [h('button', { class: 'main', disabled: k.s.busy || !x.name.trim() }, t('save')), k.button(t('cancel'), () => { k.s.form = null })])
    ])
  }
  const facts = (f) => h('dl', [
    [t('size'), size(f.size) + (f.width ? ` · ${f.width} × ${f.height}` : '') + (f.page_count ? ` · ${t('pages', { n: f.page_count })}` : '')],
    [t('place'), f.path], [t('by'), f.created_by], [t('created.at'), stamp(timeOf(f.created_at))],
    f.taken_at && [t('taken.at'), stamp(timeOf(f.taken_at))], f.tags?.length && [t('tags'), f.tags.join(t('comma'))], f.remark && [t('remark'), f.remark],
    f.used_by?.length && [t('used'), f.used_by.map((u) => u.title || u.name).filter(Boolean).join(t('comma'))]
  ].filter(Boolean).map(([a, b]) => h('div', { key: a }, [h('dt', a), h('dd', b)])))
  const past = (k, f) => h('section', [h('h3', t('versions')), k.s.past.length ? h('ul', k.s.past.map((v) => k.row(v.id, t('version', { n: v.version }), `${stamp(timeOf(v.created_at))} · ${size(v.size)} · ${v.created_by}`, [
    can('files:edit') && k.sure(`v${v.id}`, t('restore'), f.opened ? t('version.open') : t('version.why'), t('restore'), async () => { await host.api.post(`/files/${f.id}/versions/${v.id}/restore`); await refresh(); await show(k, f.id); work.watch(); k.say(t('version.done', { n: v.version })) })])))
    : k.none(t('versions.none'))])
  const replace = (k, f) => h('label', { class: { pick: true, off: k.s.busy } }, [t('version.new'), h('input', { type: 'file', disabled: k.s.busy, onChange: (e) => {
    const [file] = e.target.files
    e.target.value = ''
    if (file) k.run(async () => { await uploadVersion(host, f.id, file); await refresh(); await show(k, f.id); work.watch(); k.say(t('version.added')) })
  } })])
  return {
    show, state: { form: null, past: null, width: 0 },
    view: (k) => {
      const f = k.s.file
      return h('aside', { class: 'detail', 'aria-label': f.name }, [
        h('div', { class: 'top' }, [h('h3', f.name), k.button(t('close'), () => { k.s.file = null })]),
        h('div', { class: 'preview' }, preview(f)),
        f.jobs?.map((j) => h('p', { class: 'bad' }, [j.error, ' ', can('files:edit') && k.act(t('retry'), async () => { await host.api.post(`/files/${f.id}/retry`); work.watch(); await show(k, f.id) })])),
        address(k, f),
        k.s.form ? form(k, f) : facts(f),
        h('div', { class: 'acts' }, [
          can('files:download') && save([f]),
          can('files:edit') && !k.s.form && k.button(t('edit'), () => { k.s.form = { name: f.name, tags: (f.tags || []).join(t('comma.sep')), remark: f.remark || '' } }),
          can('files:edit') && k.button(t('move'), move('move', [f])),
          can('files:edit') && replace(k, f),
          k.s.past ? null : k.act(t('versions'), async () => { k.s.past = await host.api.get(`/files/${f.id}/versions`) }),
          can('files:delete') && k.sure('file', t('delete'), f.used_by?.length ? t('trash.used', { n: f.used_by.length }) : why([f], []), t('delete'), () => remove([f], []))]),
        k.s.past && past(k, f)
      ])
    }
  }
}
