import { useEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { api } from '../lib/api'
import { useToast } from '../context/ToastContext.jsx'
import { useAuth } from '../context/AuthContext.jsx'
import { PLATFORMS, PLATFORM_KEYS } from '../lib/constants'
import {
  CONTENT_TYPES,
  CONTENT_TYPE_ORDER,
  contentTypeStates,
  isLinkedInOnly,
} from '../lib/contentTypes'
import { localInputToISO } from '../lib/datetime'
import PlatformIcon from '../components/PlatformIcon.jsx'
import { SourceDropdown } from '../components/FormControls.jsx'
import PinterestBoardSelect from '../components/PinterestBoardSelect.jsx'
import HelpTip from '../components/HelpTip.jsx'

// Only a publicly reachable URL can be published — Pinterest and the Meta
// platforms fetch the image from it server-side. Files dropped into this
// composer are local `blob:` previews, so they never qualify.
const isPublicUrl = (url) => /^https?:\/\//i.test(url || '')

const EMOJIS = ['😀', '😂', '🙌', '🔥', '✨', '🎉', '❤️', '👍', '🚀', '💡',
  '📈', '🙏', '😎', '🤝', '📢', '🌟', '✅', '💪', '👀', '🎯']

// Platforms that surface a dedicated "first comment" field in their UI.
const FIRST_COMMENT_PLATFORMS = new Set(['instagram', 'linkedin'])

// Optional "Import Content" sources. Each populates the editor (or media)
// with existing content the user can then edit manually.
const IMPORT_SOURCES = [
  { id: 'text', label: 'Paste Text', icon: '🅣' },
  { id: 'article', label: 'Article', icon: '📰' },
  { id: 'blog', label: 'Blog URL', icon: '🔗' },
  { id: 'website', label: 'Website URL', icon: '🌐' },
  { id: 'product', label: 'Product Page', icon: '🛍' },
  { id: 'existing', label: 'Existing Post', icon: '♺' },
  { id: 'file', label: 'PDF / DOCX', icon: '📄' },
  { id: 'image', label: 'Image', icon: '🖼' },
]
const IMPORT_URL_SOURCES = ['blog', 'website', 'product']
const IMPORT_TEXT_SOURCES = ['text', 'article', 'existing']

// Optional AI edits that transform the existing editor content.
const ASSIST_ACTIONS = [
  { id: 'improve', label: 'Improve Writing' },
  { id: 'rewrite', label: 'Rewrite' },
  { id: 'shorten', label: 'Shorten' },
  { id: 'expand', label: 'Expand' },
  { id: 'grammar', label: 'Fix Grammar' },
  { id: 'tone', label: 'Change Tone', sub: 'tone' },
  { id: 'hashtags', label: 'Generate Hashtags' },
  { id: 'cta', label: 'Generate CTA' },
  { id: 'translate', label: 'Translate', sub: 'language' },
]
const TONE_OPTIONS = ['Professional', 'Casual', 'Friendly', 'Bold', 'Funny', 'Inspirational']
const LANGUAGE_OPTIONS = ['English', 'Spanish', 'French', 'German', 'Arabic', 'Hindi', 'Portuguese', 'Chinese']

// Content types + platform-capability rules live in lib/contentTypes.js,
// shared with the AI Generator.

function toUnicodeStyled(text, { bold = false, italic = false } = {}) {
  if (!text) return text
  const out = []
  for (const ch of text) {
    const cp = ch.codePointAt(0)
    let mapped = null
    if (bold && italic) {
      if (cp >= 65 && cp <= 90) mapped = 0x1d63c + (cp - 65)
      else if (cp >= 97 && cp <= 122) mapped = 0x1d656 + (cp - 97)
    } else if (bold) {
      if (cp >= 65 && cp <= 90) mapped = 0x1d400 + (cp - 65)
      else if (cp >= 97 && cp <= 122) mapped = 0x1d41a + (cp - 97)
      else if (cp >= 48 && cp <= 57) mapped = 0x1d7ce + (cp - 48)
    } else if (italic) {
      if (cp >= 65 && cp <= 90) mapped = 0x1d434 + (cp - 65)
      else if (cp >= 97 && cp <= 122) mapped = 0x1d44e + (cp - 97)
    }
    out.push(mapped != null ? String.fromCodePoint(mapped) : ch)
  }
  return out.join('')
}

function normalizeEditorText(text) {
  return (text || '').replace(/\r\n/g, '\n').replace(/\u00a0/g, ' ')
}

function countChars(text) {
  return Array.from(text || '').length
}

function serializeEditorNode(node, style = { bold: false, italic: false }) {
  if (!node) return ''
  if (node.nodeType === Node.TEXT_NODE) {
    return toUnicodeStyled(normalizeEditorText(node.nodeValue || ''), style)
  }
  if (node.nodeType !== Node.ELEMENT_NODE) return ''

  const tag = node.tagName.toLowerCase()
  if (tag === 'br') return '\n'
  const nextStyle = {
    bold: style.bold || tag === 'b' || tag === 'strong' || Number(node.style?.fontWeight) >= 600 || node.style?.fontWeight === 'bold',
    italic: style.italic || tag === 'i' || tag === 'em' || node.style?.fontStyle === 'italic',
  }

  let out = ''
  for (const child of Array.from(node.childNodes)) out += serializeEditorNode(child, nextStyle)

  if ((tag === 'div' || tag === 'p' || tag === 'li') && node.nextSibling) out += '\n'
  return out
}

function serializeCaptionFromEditor(el) {
  if (!el) return ''
  const raw = Array.from(el.childNodes).map((n) => serializeEditorNode(n)).join('')
  // Keep user-typed characters intact; toolbar no longer inserts markdown markers.
  return raw.replace(/\n{3,}/g, '\n\n').trimEnd()
}

function minLocal() {
  const d = new Date(Date.now() + 60_000)
  d.setSeconds(0, 0)
  const tz = d.getTimezoneOffset()
  return new Date(d.getTime() - tz * 60_000).toISOString().slice(0, 16)
}

export default function CreatePost() {
  const toast = useToast()
  const navigate = useNavigate()
  // `routerLocation`, not `location` — this page already has a `location`
  // state, which is the post's geotag and an entirely different thing.
  const routerLocation = useLocation()
  const { user } = useAuth()

  const [selected, setSelected] = useState(['instagram', 'facebook'])
  const [contentType, setContentType] = useState('post')
  const [articleTitle, setArticleTitle] = useState('')
  const [confirm, setConfirm] = useState(null) // {title, message, onConfirm}
  const [content, setContent] = useState('')
  const [media, setMedia] = useState([]) // {id, url, type, name}
  const [link, setLink] = useState('')

  // LinkedIn destination (personal profile or a Company Page). Never auto-select
  // a Company Page; publishing requires an explicit, identified destination.
  const [linkedinDest, setLinkedinDest] = useState({ status: 'idle', data: null, error: null, selected: 'personal' })
  const [hashtags, setHashtags] = useState([])
  const [hashtagDraft, setHashtagDraft] = useState('')
  const [location, setLocation] = useState('')
  const [firstComment, setFirstComment] = useState('')
  // Pinterest: every Pin must be saved to a board. `pinterestDefaultBoard` is
  // the one saved on the connected account, used when none is picked here.
  const [pinterestBoard, setPinterestBoard] = useState(null)
  const [pinterestDefaultBoard, setPinterestDefaultBoard] = useState(null)
  const [scheduleMode, setScheduleMode] = useState('now') // 'now' | 'later'
  const [scheduleAt, setScheduleAt] = useState(minLocal())
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState(null) // success summary
  const [activeTab, setActiveTab] = useState('instagram')

  const editorRef = useRef(null)
  const fileRef = useRef(null)
  const [emojiOpen, setEmojiOpen] = useState(false)
  const [editorEmpty, setEditorEmpty] = useState(true)
  const [activeFormats, setActiveFormats] = useState({ bold: false, italic: false })

  // ---- Seeded from AI Ads Studio ------------------------------------------
  // "Use in Post" on a campaign asset navigates here carrying that asset. The
  // seed is consumed once and then cleared out of history state: without that,
  // a refresh silently re-attaches an image the user may have just removed, and
  // the back button reads as broken.
  useEffect(() => {
    const seed = routerLocation.state?.prefill
    if (!seed) return

    if (seed.content) setEditorText(seed.content)
    if (seed.url) {
      setMedia((m) =>
        m.some((x) => x.id === seed.url)
          ? m
          : [
              ...m,
              {
                id: seed.url,
                url: seed.url,
                type: seed.type || 'image',
                name: seed.name || 'Campaign asset',
              },
            ],
      )
    }
    if (seed.schedule) setScheduleMode('later')

    navigate(routerLocation.pathname, { replace: true, state: null })
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // Import Content (optional)
  const [importOpen, setImportOpen] = useState(false)
  const [importType, setImportType] = useState('text')
  const [importText, setImportText] = useState('')
  const [importUrl, setImportUrl] = useState('')
  const [importBusy, setImportBusy] = useState(false)

  // AI Assist
  const [assistBusy, setAssistBusy] = useState(false)
  const [assistUndo, setAssistUndo] = useState(null) // previous content for one-step undo

  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone

  // Keep the preview tab on a platform that's actually selected.
  useEffect(() => {
    if (selected.length && !selected.includes(activeTab)) setActiveTab(selected[0])
  }, [selected, activeTab])

  function syncEditorState() {
    const el = editorRef.current
    if (!el) return
    const next = serializeCaptionFromEditor(el)
    setEditorEmpty(next.trim().length === 0)
    setContent(next)
    try {
      setActiveFormats({
        bold: !!document.queryCommandState('bold'),
        italic: !!document.queryCommandState('italic'),
      })
    } catch {
      // queryCommandState can throw in some environments; keep UI usable.
    }
  }

  function focusEditor() {
    const el = editorRef.current
    if (!el) return
    el.focus()
  }

  function setEditorText(text) {
    const el = editorRef.current
    const normalized = (text || '').replace(/\r\n/g, '\n')
    if (el) {
      el.textContent = normalized
      // keep caret at end after programmatic updates
      const range = document.createRange()
      range.selectNodeContents(el)
      range.collapse(false)
      const sel = window.getSelection()
      sel?.removeAllRanges()
      sel?.addRange(range)
    }
    setContent(normalized)
    setEditorEmpty(normalized.trim().length === 0)
  }

  function insertPlainTextAtCursor(text) {
    focusEditor()
    const sel = window.getSelection()
    if (!sel || sel.rangeCount === 0) {
      setEditorText((editorRef.current?.innerText || '') + text)
      return
    }
    const range = sel.getRangeAt(0)
    range.deleteContents()
    const node = document.createTextNode(text)
    range.insertNode(node)
    range.setStartAfter(node)
    range.collapse(true)
    sel.removeAllRanges()
    sel.addRange(range)
    syncEditorState()
  }

  // Revoke object URLs when media is removed / on unmount.
  useEffect(() => {
    return () => media.forEach((m) => URL.revokeObjectURL(m.url))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const ctStates = contentTypeStates(selected)

  function togglePlatform(p) {
    const adding = !selected.includes(p)
    // Adding any other platform while writing a LinkedIn Article must confirm,
    // because the article can't be cross-posted.
    if (contentType === 'article' && adding && p !== 'linkedin') {
      setConfirm({
        title: 'Content Type Not Supported',
        message:
          'LinkedIn Articles can only be published to LinkedIn. Choose how you would like to continue.',
        actions: [
          {
            label: 'Keep LinkedIn Only',
            variant: 'primary',
            onClick: () => setConfirm(null), // ignore the add; stay in Article
          },
          {
            label: 'Convert to Social Post',
            variant: 'ghost',
            onClick: () => {
              setContentType('post') // preserve the text, drop article-only fields
              setSelected((s) => [...s, p])
              setConfirm(null)
            },
          },
          { label: 'Cancel', variant: 'ghost', onClick: () => setConfirm(null) },
        ],
      })
      return
    }
    setSelected((s) => (s.includes(p) ? s.filter((x) => x !== p) : [...s, p]))
  }

  // If the active content type becomes unsupported (e.g. a platform that
  // breaks carousel/link is added), fall back to Social Post but keep the text.
  useEffect(() => {
    if (contentType !== 'post' && !ctStates[contentType]?.enabled) {
      setContentType('post')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected])

  function useLinkedInOnly() {
    setSelected(['linkedin'])
    setContentType('article')
  }

  // --- rich text editor helpers --------------------------------------------
  function runEditorCommand(command, value = null) {
    focusEditor()
    try {
      document.execCommand('styleWithCSS', false, false)
    } catch {
      // ignore; not supported everywhere
    }
    document.execCommand(command, false, value)
    syncEditorState()
  }

  function toggleBold() {
    runEditorCommand('bold')
  }

  function toggleItalic() {
    runEditorCommand('italic')
  }

  function prefixLines(makePrefix) {
    const el = editorRef.current
    if (!el) return
    const raw = serializeCaptionFromEditor(el)
    const sel = window.getSelection()
    const selectedText = sel && sel.rangeCount ? sel.toString() : ''
    const target = selectedText || raw
    const lines = (target || 'item').split('\n')
    const nextBlock = lines.map((l, i) => `${makePrefix(i)}${l}`).join('\n')
    if (selectedText) {
      insertPlainTextAtCursor(nextBlock)
    } else {
      setEditorText(nextBlock)
    }
  }

  function insertLink() {
    const url = window.prompt('Link URL', 'https://')
    if (!url) return
    insertPlainTextAtCursor(url)
  }

  // --- hashtags -------------------------------------------------------------
  function commitHashtag() {
    const tags = hashtagDraft
      .split(/[\s,]+/)
      .map((t) => t.replace(/^#/, '').trim())
      .filter(Boolean)
    if (tags.length) {
      setHashtags((h) => Array.from(new Set([...h, ...tags])))
    }
    setHashtagDraft('')
  }

  function removeHashtag(tag) {
    setHashtags((h) => h.filter((t) => t !== tag))
  }

  // --- media ----------------------------------------------------------------
  function addFiles(fileList) {
    const items = Array.from(fileList).map((file) => {
      const type = file.type.startsWith('video')
        ? 'video'
        : file.type === 'image/gif'
          ? 'gif'
          : 'image'
      // `file` is kept alongside the preview URL: the preview is a local
      // blob: URL no platform can fetch, so the bytes are uploaded at publish
      // time to get a public URL (see uploadLocalImages).
      return {
        id: `${file.name}-${file.size}-${file.lastModified}`,
        url: URL.createObjectURL(file),
        type,
        name: file.name,
        file,
      }
    })
    setMedia((m) => [...m, ...items.filter((it) => !m.some((x) => x.id === it.id))])
  }

  function onDrop(e) {
    e.preventDefault()
    if (e.dataTransfer.files?.length) addFiles(e.dataTransfer.files)
  }

  function removeMedia(id) {
    setMedia((m) => {
      const found = m.find((x) => x.id === id)
      if (found) URL.revokeObjectURL(found.url)
      return m.filter((x) => x.id !== id)
    })
  }

  function moveMedia(idx, dir) {
    setMedia((m) => {
      const next = [...m]
      const j = idx + dir
      if (j < 0 || j >= next.length) return m
      ;[next[idx], next[j]] = [next[j], next[idx]]
      return next
    })
  }

  // --- import content (optional) -------------------------------------------
  // Imported text appends to existing content so nothing is lost.
  function importToEditor(text) {
    const clean = (text || '').trim()
    if (!clean) return
    const next = content.trim() ? `${content.trim()}\n\n${clean}` : clean
    setEditorText(next)
    toast.success('Imported into the editor')
    setImportOpen(false)
  }

  async function importFromUrl() {
    const url = importUrl.trim()
    if (!url) return toast.error('Enter a URL first')
    setImportBusy(true)
    try {
      const res = await api.extractUrl(url)
      importToEditor(res.text)
    } catch (err) {
      toast.error(err.message || 'Could not import that URL')
    } finally {
      setImportBusy(false)
    }
  }

  async function importFromFile(file) {
    if (!file) return
    setImportBusy(true)
    try {
      const res = await api.extractFile(file)
      importToEditor(res.text)
    } catch (err) {
      toast.error(err.message || 'Could not read that file')
    } finally {
      setImportBusy(false)
    }
  }

  // --- AI assist (optional, transforms existing content) -------------------
  async function runAssist(action, opts = {}) {
    if (!content.trim()) return toast.error('Write or import some content first')
    if (assistBusy) return
    setAssistBusy(true)
    try {
      const { result } = await api.assist({ text: content, action, ...opts })
      if (action === 'hashtags') {
        const tags = String(result || '')
          .split(/[\s,]+/)
          .map((t) => t.replace(/^#/, '').trim())
          .filter(Boolean)
        setHashtags((h) => Array.from(new Set([...h, ...tags])))
        toast.success(`Added ${tags.length} hashtag(s)`)
      } else if (action === 'cta') {
        setAssistUndo(content)
        setEditorText(`${content.trim()}\n\n${String(result || '').trim()}`)
        toast.success('CTA added')
      } else {
        setAssistUndo(content)
        setEditorText(String(result || ''))
        toast.success('Content updated')
      }
    } catch (err) {
      toast.error(err.message || 'Xelobot could not complete that edit')
    } finally {
      setAssistBusy(false)
    }
  }

  function undoAssist() {
    if (assistUndo == null) return
    setEditorText(assistUndo)
    setAssistUndo(null)
  }

  // --- derived: per-platform warnings --------------------------------------
  const charCount = countChars(content)
  const images = useMemo(() => media.filter((m) => m.type !== 'video'), [media])
  const imageCount = images.length
  // An image is publishable if a platform can fetch it: either it already has a
  // public URL, or we still hold the file and can upload it at publish time.
  const publishableImageCount = images.filter(
    (m) => isPublicUrl(m.url) || m.file,
  ).length

  const warnings = useMemo(() => {
    const out = {}
    for (const p of selected) {
      const list = []
      const limit = PLATFORMS[p]?.limit || 0
      if (limit && charCount > limit) {
        list.push(`Exceeds ${PLATFORMS[p].label} limit by ${charCount - limit} chars`)
      }
      if (p === 'instagram' && imageCount === 0) {
        list.push('Instagram requires at least one image')
      }
      if (p === 'pinterest') {
        if (imageCount === 0) {
          list.push('Pinterest needs an image (portrait recommended)')
        } else if (publishableImageCount === 0) {
          list.push('This image can no longer be uploaded — re-add it')
        }
        if (!pinterestBoard && !pinterestDefaultBoard) {
          list.push('Choose a Pinterest board for this Pin')
        }
      }
      if (p === 'twitter' && charCount > 280) {
        list.push('X character limit exceeded')
      }
      if (!content.trim() && hashtags.length === 0) {
        list.push('Add a caption (text or hashtags) to publish')
      }
      out[p] = list
    }
    return out
  }, [
    selected,
    charCount,
    imageCount,
    publishableImageCount,
    pinterestBoard,
    pinterestDefaultBoard,
    content,
    hashtags,
  ])

  const videoCount = media.filter((m) => m.type === 'video').length

  // Content-type requirements (global, not per-platform).
  const typeWarnings = useMemo(() => {
    const list = []
    if (contentType === 'image' && imageCount === 0) list.push('Image Post needs at least one image')
    if (contentType === 'video' && videoCount === 0) list.push('Video Post needs a video')
    if (contentType === 'carousel' && imageCount < 2) list.push('Carousel needs at least 2 images')
    if (contentType === 'link' && !link.trim()) list.push('Link Post needs a link')
    if (contentType === 'article' && !articleTitle.trim()) list.push('LinkedIn Article needs a title')
    return list
  }, [contentType, imageCount, videoCount, link, articleTitle])

  const hasBlockingIssue =
    selected.some((p) => (warnings[p] || []).length > 0) || typeWarnings.length > 0

  // --- actions --------------------------------------------------------------
  function clearAll() {
    media.forEach((m) => URL.revokeObjectURL(m.url))
    setContent('')
    if (editorRef.current) editorRef.current.innerHTML = ''
    setEditorEmpty(true)
    setActiveFormats({ bold: false, italic: false })
    setMedia([])
    setLink('')
    setHashtags([])
    setHashtagDraft('')
    setLocation('')
    setFirstComment('')
    setArticleTitle('')
    setScheduleMode('now')
    setScheduleAt(minLocal())
  }

  // Turn the attached images into URLs a platform can fetch.
  //
  // A dropped file is only a local blob: preview — Pinterest, Instagram and
  // Facebook publish by fetching the URL from their own servers, so the bytes
  // are uploaded here and the returned public URL is what gets saved on the
  // post. An image that already has a public URL is passed through untouched.
  async function uploadLocalImages() {
    const out = []
    for (const item of images) {
      if (isPublicUrl(item.url)) {
        out.push(item.url)
        continue
      }
      if (!item.file) continue
      // Sequential: a burst of large uploads on a slow connection is worse
      // than a short wait, and the order of the images is meaningful.
      // eslint-disable-next-line no-await-in-loop
      const { url } = await api.uploadMedia(item.file)
      out.push(url)
    }
    return out
  }

  // Per-platform publishing choices sent with the post.
  function platformOptionsFor(platform) {
    if (platform === 'pinterest') {
      const options = {}
      if (pinterestBoard) options.board_id = pinterestBoard
      if (link.trim()) options.link = link.trim()
      return Object.keys(options).length ? { platform_options: options } : {}
    }
    if (platform === 'linkedin') {
      if (linkedinDest.selected && linkedinDest.selected !== 'personal') {
        return { platform_options: { linkedin: { destination: 'organization', organization_id: linkedinDest.selected } } }
      }
      return { platform_options: { linkedin: { destination: 'personal' } } }
    }
    return {}
  }

  async function submit(asDraft = false) {
    if (!selected.length) return toast.error('Select at least one platform')
    // Article posts lead with their title.
    const body =
      contentType === 'article' && articleTitle.trim()
        ? `${articleTitle.trim()}\n\n${content.trim()}`
        : content.trim()
    // The backend stores text posts, so a caption (text or hashtags) is required.
    const text = body || hashtags.map((t) => `#${t}`).join(' ')
    if (!text) return toast.error('Add a caption (text or hashtags) first')
    if (busy) return

    setBusy(true)
    try {
      const scheduled = !asDraft && scheduleMode === 'later'
      // Upload first: the post must carry URLs the platforms can fetch, and a
      // scheduled post publishes long after this page is closed.
      const imageUrls = await uploadLocalImages()
      const body = {
        content: text,
        hashtags,
        ...(imageUrls.length
          ? { media: imageUrls.map((url) => ({ type: 'image', url })) }
          : {}),
        ...(scheduled ? { scheduled_time: localInputToISO(scheduleAt) } : {}),
      }
      // One post per platform (mirrors the rest of the app), each carrying its
      // own platform-specific choices (Pinterest: the board and destination link).
      const created = await Promise.all(
        selected.map((p) =>
          api.createPost({ ...body, platform: p, ...platformOptionsFor(p) }),
        ),
      )
      if (!asDraft && scheduleMode === 'now') {
        await Promise.all(created.map((post) => api.publishPost(post.id)))
      }

      if (asDraft) {
        toast.success(`Saved ${created.length} draft(s)`)
      } else {
        setResult({
          scheduled,
          platforms: [...selected],
          when: scheduled ? new Date(scheduleAt).toLocaleString() : 'Now',
          mediaCount: media.length,
          charCount,
        })
      }
    } catch (err) {
      toast.error(err.message || 'Something went wrong')
    } finally {
      setBusy(false)
    }
  }

  if (result) {
    return (
      <SuccessScreen
        result={result}
        onAnother={() => {
          setResult(null)
          clearAll()
        }}
        onScheduled={() => navigate('/scheduler')}
        onDashboard={() => navigate('/dashboard')}
      />
    )
  }

  const previewData = {
    user,
    content,
    media,
    link,
    hashtags,
    location,
    firstComment,
    when: scheduleMode === 'later' ? new Date(scheduleAt).toLocaleString() : 'now',
  }

  return (
    <div className="split-shell -mt-1 gap-3 md:-mt-3 lg:h-[calc(100%+0.75rem)] lg:gap-4">
      <h1 className="flex shrink-0 items-center gap-2 text-lg font-bold">
        Create Post
      <HelpTip label="About Create Post">
        Write it yourself, or ask Xelobot to draft, rewrite or tighten it — then preview and publish.
      </HelpTip>
      </h1>

      <div className="split-grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,440px)]">
        {/* ---- Left: Composer ---- */}
        <div className="split-pane space-y-3 lg:h-full lg:pr-1">
          {/* Platforms — icon-only circular toggles */}
          <section className="card p-5">
            <h2 className="mb-3 text-sm font-semibold">Select platforms</h2>
            <div className="flex flex-wrap gap-2">
              {PLATFORM_KEYS.map((p) => {
                const on = selected.includes(p)
                return (
                  <button
                    key={p}
                    type="button"
                    onClick={() => togglePlatform(p)}
                    aria-pressed={on}
                    aria-label={PLATFORMS[p].label}
                    title={PLATFORMS[p].label}
                    className={`grid h-8 w-8 shrink-0 place-items-center rounded-full border transition ${
                      on
                        ? 'border-accent bg-accent-soft ring-1 ring-accent'
                        : 'border-line text-muted hover:bg-inset'
                    }`}
                  >
                    <PlatformIcon platform={p} size={18} />
                  </button>
                )
              })}
            </div>
          </section>

          {/* Content Type */}
          <section className="card p-5">
            <h2 className="mb-3 text-sm font-semibold">Content type</h2>
            <div className="flex flex-wrap gap-1 rounded-xl border border-line bg-inset p-1">
              {CONTENT_TYPE_ORDER.map((id) => {
                const ct = CONTENT_TYPES[id]
                const st = ctStates[id]
                const enabled = st?.enabled
                const active = contentType === id
                return (
                  <button
                    key={id}
                    type="button"
                    disabled={!enabled}
                    aria-pressed={active}
                    title={enabled ? ct.label : st?.reason}
                    onClick={() => enabled && setContentType(id)}
                    className={`flex min-w-[92px] flex-1 items-center justify-center gap-1 rounded-lg px-2 py-1.5 text-xs font-medium transition ${
                      active
                        ? 'bg-accent text-accent-contrast'
                        : enabled
                          ? 'text-muted hover:bg-surface'
                          : 'cursor-not-allowed text-muted opacity-50'
                    }`}
                  >
                    <span>{enabled ? ct.icon : '🔒'}</span>
                    {ct.label}
                  </button>
                )
              })}
            </div>

            {/* Actionable affordance for the locked LinkedIn Article type
                (the per-type "why" now lives in each segment's tooltip). */}
            {ctStates.article && !ctStates.article.enabled && !isLinkedInOnly(selected) && (
              <button
                type="button"
                onClick={useLinkedInOnly}
                className="btn btn-primary btn-sm mt-2"
              >
                🔒 LinkedIn Article — switch to LinkedIn only
              </button>
            )}

            {/* Article title (LinkedIn Article mode) — smooth reveal */}
            <div
              className={`grid overflow-hidden transition-all duration-300 ${
                contentType === 'article' ? 'mt-4 grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0'
              }`}
            >
              <div className="min-h-0">
                <label className="label" htmlFor="articleTitle">Article title</label>
                <input
                  id="articleTitle"
                  className="input"
                  value={articleTitle}
                  onChange={(e) => setArticleTitle(e.target.value)}
                  placeholder="Give your LinkedIn article a headline…"
                />
              </div>
            </div>
          </section>

          {/* Import Content (optional) */}
          <section className="card p-5">
            <button
              type="button"
              onClick={() => setImportOpen((o) => !o)}
              aria-expanded={importOpen}
              className="flex w-full items-center justify-between"
            >
              <span className="text-sm font-semibold">
                Import Content <span className="font-normal text-muted">(optional)</span>
              </span>
              <span className="text-muted">{importOpen ? '▾' : '▸'}</span>
            </button>

            {importOpen && (
              <div className="mt-3 space-y-3">
                <SourceDropdown
                  options={IMPORT_SOURCES}
                  value={importType}
                  onChange={setImportType}
                  ariaLabel="Import source"
                />

                {IMPORT_TEXT_SOURCES.includes(importType) && (
                  <div>
                    <textarea
                      className="input min-h-28 resize-y"
                      value={importText}
                      onChange={(e) => setImportText(e.target.value)}
                      placeholder={
                        importType === 'existing'
                          ? 'Paste your existing social media post…'
                          : 'Paste the text to import…'
                      }
                    />
                    <button
                      type="button"
                      onClick={() => {
                        importToEditor(importText)
                        setImportText('')
                      }}
                      className="btn btn-ghost btn-sm mt-2"
                    >
                      Import to editor
                    </button>
                  </div>
                )}

                {IMPORT_URL_SOURCES.includes(importType) && (
                  <div className="flex gap-2">
                    <input
                      className="input"
                      value={importUrl}
                      onChange={(e) => setImportUrl(e.target.value)}
                      placeholder="https://…"
                    />
                    <button
                      type="button"
                      onClick={importFromUrl}
                      disabled={importBusy}
                      className="btn btn-ghost btn-sm whitespace-nowrap"
                    >
                      {importBusy ? 'Importing…' : 'Import Content'}
                    </button>
                  </div>
                )}

                {importType === 'file' && (
                  <div>
                    <input
                      type="file"
                      accept=".pdf,.docx,.txt,.md"
                      className="block w-full text-sm text-muted file:mr-3 file:rounded-lg file:border-0 file:bg-accent-soft file:px-3 file:py-1.5 file:text-accent"
                      onChange={(e) => {
                        importFromFile(e.target.files?.[0])
                        e.target.value = ''
                      }}
                    />
                    {importBusy && <div className="mt-2 text-xs text-muted">Reading document…</div>}
                  </div>
                )}

                {importType === 'image' && (
                  <div>
                    <input
                      type="file"
                      accept="image/*"
                      className="block w-full text-sm text-muted file:mr-3 file:rounded-lg file:border-0 file:bg-accent-soft file:px-3 file:py-1.5 file:text-accent"
                      onChange={(e) => {
                        if (e.target.files?.length) {
                          addFiles(e.target.files)
                          toast.success('Image added — write your caption below')
                          setImportOpen(false)
                        }
                        e.target.value = ''
                      }}
                    />
                    <p className="mt-1 text-xs text-muted">
                      Your image is added to Media below; add your own caption in the editor.
                    </p>
                  </div>
                )}
              </div>
            )}
          </section>

          {/* Content */}
          <section className="card p-5">
            <div className="mb-2 flex items-center justify-between">
              <h2 className="text-sm font-semibold">Caption</h2>
              <div className="flex items-center gap-2">
                {assistUndo != null && (
                  <button
                    type="button"
                    onClick={undoAssist}
                    className="text-xs text-muted underline hover:text-accent"
                  >
                    Undo
                  </button>
                )}
                <AssistMenu busy={assistBusy} onRun={runAssist} />
                <CharCounter selected={selected} count={charCount} />
              </div>
            </div>

            <div className="relative mb-2 flex flex-wrap items-center gap-1">
              <ToolBtn onMouseDown={(e) => { e.preventDefault(); toggleBold() }} active={activeFormats.bold} title="Bold"><span className="font-bold">B</span></ToolBtn>
              <ToolBtn onMouseDown={(e) => { e.preventDefault(); toggleItalic() }} active={activeFormats.italic} title="Italic"><span className="italic">I</span></ToolBtn>
              <ToolBtn onMouseDown={(e) => { e.preventDefault(); prefixLines(() => '- ') }} title="Bullet list">-</ToolBtn>
              <ToolBtn onMouseDown={(e) => { e.preventDefault(); prefixLines((i) => `${i + 1}. `) }} title="Numbered list">1.</ToolBtn>
              <ToolBtn onMouseDown={(e) => { e.preventDefault(); insertPlainTextAtCursor('@') }} title="Mention">@</ToolBtn>
              <ToolBtn onMouseDown={(e) => { e.preventDefault(); insertLink() }} title="Insert link">Link</ToolBtn>
              <ToolBtn onMouseDown={(e) => { e.preventDefault(); setEmojiOpen((o) => !o) }} title="Emoji">:)</ToolBtn>
              {emojiOpen && (
                <div
                  className="card absolute left-0 top-9 z-10 grid grid-cols-10 gap-1 p-2"
                  onMouseLeave={() => setEmojiOpen(false)}
                >
                  {EMOJIS.map((e) => (
                    <button
                      key={e}
                      type="button"
                      className="rounded p-1 text-lg hover:bg-inset"
                      onMouseDown={(ev) => {
                        ev.preventDefault()
                        insertPlainTextAtCursor(e)
                        setEmojiOpen(false)
                      }}
                    >
                      {e}
                    </button>
                  ))}
                </div>
              )}
            </div>

            <div className="relative">
              {editorEmpty && (
                <div className="pointer-events-none absolute left-3 top-2.5 text-sm text-muted">
                  Write your caption, or ask Xelobot to draft it.
                </div>
              )}
              <div
                ref={editorRef}
                className="input min-h-40 whitespace-pre-wrap break-words"
                contentEditable
                suppressContentEditableWarning
                role="textbox"
                aria-multiline="true"
                aria-label="Caption editor"
                onInput={syncEditorState}
                onKeyUp={syncEditorState}
                onMouseUp={syncEditorState}
                onBlur={syncEditorState}
                onPaste={(e) => {
                  e.preventDefault()
                  const text = e.clipboardData?.getData('text/plain') ?? ''
                  insertPlainTextAtCursor(text)
                }}
              />
            </div>
          </section>

          {/* Media */}
          <section className="card p-5">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-sm font-semibold">Media</h2>
              <span className="text-[11px] text-muted">shown in preview</span>
            </div>
            <div
              onDrop={onDrop}
              onDragOver={(e) => e.preventDefault()}
              onClick={() => fileRef.current?.click()}
              className="grid cursor-pointer place-items-center rounded-xl border border-dashed border-line p-6 text-center text-sm text-muted transition hover:border-accent"
            >
              <div>
                <div className="text-2xl">⬆️</div>
                Drag & drop or click to upload — images, GIFs, videos
              </div>
              <input
                ref={fileRef}
                type="file"
                accept="image/*,video/*"
                multiple
                className="hidden"
                onChange={(e) => {
                  if (e.target.files?.length) addFiles(e.target.files)
                  e.target.value = ''
                }}
              />
            </div>

            {media.length > 0 && (
              <div className="mt-3 grid grid-cols-3 gap-2 sm:grid-cols-4">
                {media.map((m, idx) => (
                  <div key={m.id} className="group relative aspect-square overflow-hidden rounded-lg border border-line">
                    {m.type === 'video' ? (
                      <video src={m.url} className="h-full w-full object-cover" />
                    ) : (
                      <img src={m.url} alt={m.name} className="h-full w-full object-cover" />
                    )}
                    <div className="absolute inset-x-0 bottom-0 flex justify-between bg-black/50 px-1 py-0.5 text-xs text-white opacity-0 transition group-hover:opacity-100">
                      <button type="button" onClick={(e) => { e.stopPropagation(); moveMedia(idx, -1) }} title="Move left">←</button>
                      <button type="button" onClick={(e) => { e.stopPropagation(); removeMedia(m.id) }} title="Remove">🗑</button>
                      <button type="button" onClick={(e) => { e.stopPropagation(); moveMedia(idx, 1) }} title="Move right">→</button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* Link + hashtags + meta */}
          <section className="card space-y-4 p-5">
            <div>
              <label className="label" htmlFor="link">Add link (optional)</label>
              <input
                id="link"
                className="input"
                value={link}
                onChange={(e) => setLink(e.target.value)}
                placeholder="https://example.com/article"
              />
              {selected.includes('pinterest') && (
                <p className="mt-1.5 text-xs text-muted">
                  Used as the Pin's destination link.
                </p>
              )}
            </div>

            {/* Pinterest saves every Pin to a board, so one must be chosen. */}
            {selected.includes('pinterest') && (
              <PinterestBoardSelect
                value={pinterestBoard}
                onChange={setPinterestBoard}
                help="Where this Pin will be saved."
                onLoaded={(data) => {
                  setPinterestDefaultBoard(data.default_board_id || null)
                  // Start from the account's default so the common case is one click.
                  setPinterestBoard((b) => b || data.default_board_id || null)
                }}
              />
            )}

            <div>
              <label className="label">Hashtags</label>
              <div className="flex flex-wrap gap-1.5">
                {hashtags.map((t) => (
                  <span key={t} className="badge bg-accent-soft text-accent">
                    #{t}
                    <button type="button" onClick={() => removeHashtag(t)} className="ml-1 hover:text-white">×</button>
                  </span>
                ))}
              </div>
              <input
                className="input mt-2"
                value={hashtagDraft}
                onChange={(e) => setHashtagDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ',') {
                    e.preventDefault()
                    commitHashtag()
                  }
                }}
                onBlur={commitHashtag}
                placeholder="Type a tag and press Enter"
              />
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label className="label" htmlFor="loc">Location (optional)</label>
                <input
                  id="loc"
                  className="input"
                  value={location}
                  onChange={(e) => setLocation(e.target.value)}
                  placeholder="e.g. London, UK"
                />
              </div>
              <div>
                <label className="label" htmlFor="fc">First comment (optional)</label>
                <input
                  id="fc"
                  className="input"
                  value={firstComment}
                  onChange={(e) => setFirstComment(e.target.value)}
                  placeholder="Great for IG / LinkedIn"
                />
              </div>
            </div>
          </section>

          {/* Schedule */}
          <section className="card space-y-3 p-5">
            <h2 className="text-sm font-semibold">Publishing</h2>
            <div className="flex flex-wrap gap-4 text-sm">
              <label className="flex items-center gap-2">
                <input
                  type="radio"
                  name="when"
                  checked={scheduleMode === 'now'}
                  onChange={() => setScheduleMode('now')}
                />
                Publish now
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="radio"
                  name="when"
                  checked={scheduleMode === 'later'}
                  onChange={() => setScheduleMode('later')}
                />
                Schedule for later
              </label>
            </div>
            {scheduleMode === 'later' && (
              <div>
                <input
                  type="datetime-local"
                  className="input"
                  value={scheduleAt}
                  min={minLocal()}
                  onChange={(e) => setScheduleAt(e.target.value)}
                />
                <p className="mt-1 text-xs text-muted">Timezone: {tz}</p>
              </div>
            )}
          </section>

          {/* Buttons */}
          <div className="flex flex-wrap gap-2">
            <button
              onClick={() => submit(false)}
              disabled={busy || hasBlockingIssue}
              className="btn btn-primary"
            >
              {busy ? 'Working…' : scheduleMode === 'later' ? 'Schedule' : 'Publish'}
            </button>
            <button onClick={() => submit(true)} disabled={busy} className="btn btn-ghost">
              Save Draft
            </button>
            <button onClick={clearAll} disabled={busy} className="btn btn-ghost">
              Clear
            </button>
          </div>
        </div>

        {/* ---- Right: Live preview ---- */}
        <div className="split-pane space-y-3 lg:h-full lg:pr-1">
          <div className="card p-4">
            <div className="mb-3 flex flex-wrap gap-1">
              {(selected.length ? selected : PLATFORM_KEYS).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => setActiveTab(p)}
                  className={`flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                    activeTab === p
                      ? 'bg-accent-soft text-accent'
                      : 'text-muted hover:bg-inset'
                  }`}
                >
                  <PlatformIcon platform={p} size={16} />
                  {PLATFORMS[p].label}
                </button>
              ))}
            </div>

            {!selected.length ? (
              <div className="grid place-items-center p-10 text-center text-sm text-muted">
                Select a platform to preview.
              </div>
            ) : (
              <PlatformPreview platform={activeTab} data={previewData} />
            )}

            {(typeWarnings.length > 0 || (warnings[activeTab] || []).length > 0) && (
              <div className="mt-3 space-y-1">
                {[...typeWarnings, ...(warnings[activeTab] || [])].map((w) => (
                  <div key={w} className="flex items-start gap-2 rounded-lg bg-amber-500/10 px-2.5 py-1.5 text-xs text-amber-600">
                    <span>⚠️</span>
                    {w}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Publish summary */}
          <div className="card p-4 text-sm">
            <h3 className="mb-2 text-sm font-semibold">Summary</h3>
            <SummaryRow label="Content type" value={CONTENT_TYPES[contentType].label} />
            <SummaryRow label="Platforms" value={selected.length ? selected.map((p) => PLATFORMS[p].label).join(', ') : '—'} />
            <SummaryRow label="When" value={scheduleMode === 'later' ? new Date(scheduleAt).toLocaleString() : 'Now'} />
            <SummaryRow label="Media" value={`${media.length} file(s)`} />
            <SummaryRow label="Characters" value={charCount} />
            <SummaryRow
              label="Status"
              value={hasBlockingIssue ? 'Needs attention' : 'Ready'}
              warn={hasBlockingIssue}
            />
          </div>
        </div>
      </div>

      <ConfirmDialog confirm={confirm} onClose={() => setConfirm(null)} />
    </div>
  )
}

// Multi-action confirmation dialog.
function ConfirmDialog({ confirm, onClose }) {
  if (!confirm) return null
  return (
    <div
      className="fixed inset-0 z-50 grid place-items-center bg-black/50 p-4 backdrop-blur-sm"
      onClick={onClose}
    >
      <div className="card w-full max-w-md p-5" onClick={(e) => e.stopPropagation()}>
        <h3 className="mb-1 text-lg font-bold">{confirm.title}</h3>
        <p className="text-sm text-muted">{confirm.message}</p>
        <div className="mt-5 flex flex-wrap justify-end gap-2">
          {confirm.actions.map((a) => (
            <button
              key={a.label}
              onClick={a.onClick}
              className={`btn ${a.variant === 'primary' ? 'btn-primary' : a.variant === 'danger' ? 'btn-danger' : 'btn-ghost'}`}
            >
              {a.label}
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// AI Assist dropdown — optional in-place edits for the editor content.
function AssistMenu({ busy, onRun }) {
  const [open, setOpen] = useState(false)
  const [sub, setSub] = useState(null) // 'tone' | 'language'
  const close = () => {
    setOpen(false)
    setSub(null)
  }
  const itemCls =
    'block w-full rounded-lg px-3 py-2 text-left hover:bg-inset'

  return (
    <div className="relative">
      <button
        type="button"
        disabled={busy}
        onClick={() => setOpen((o) => !o)}
        className="btn btn-ghost btn-sm"
      >
        {busy ? '✨ Working…' : '✨ Ask Xelobot'}
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-10" onClick={close} />
          <div className="card absolute right-0 z-20 mt-1 w-52 p-1 text-sm">
            {!sub &&
              ASSIST_ACTIONS.map((a) => (
                <button
                  key={a.id}
                  onClick={() => {
                    if (a.sub) setSub(a.sub)
                    else {
                      close()
                      onRun(a.id)
                    }
                  }}
                  className={`flex items-center justify-between ${itemCls}`}
                >
                  {a.label}
                  {a.sub && <span className="text-muted">▸</span>}
                </button>
              ))}

            {sub && (
              <>
                <button onClick={() => setSub(null)} className={`${itemCls} text-muted`}>
                  ← Back
                </button>
                {(sub === 'tone' ? TONE_OPTIONS : LANGUAGE_OPTIONS).map((opt) => (
                  <button
                    key={opt}
                    onClick={() => {
                      close()
                      if (sub === 'tone') onRun('tone', { tone: opt })
                      else onRun('translate', { language: opt })
                    }}
                    className={itemCls}
                  >
                    {opt}
                  </button>
                ))}
              </>
            )}
          </div>
        </>
      )}
    </div>
  )
}

function ToolBtn({ onClick, onMouseDown, title, children, active = false }) {
  return (
    <button
      type="button"
      onClick={onClick}
      onMouseDown={onMouseDown}
      title={title}
      aria-pressed={active}
      className={`grid h-8 min-w-8 place-items-center rounded-lg border px-1 text-sm transition ${
        active ? 'border-accent bg-accent-soft text-accent' : 'border-line hover:bg-inset'
      }`}
    >
      {children}
    </button>
  )
}

function CharCounter({ selected, count }) {
  // Tightest limit among the selected platforms drives the colour.
  const limit = selected.reduce(
    (min, p) => Math.min(min, PLATFORMS[p]?.limit || Infinity),
    Infinity,
  )
  const over = Number.isFinite(limit) && count > limit
  return (
    <span className={`text-xs ${over ? 'text-rose-400' : 'text-muted'}`}>
      {count}
      {Number.isFinite(limit) ? ` / ${limit}` : ''}
    </span>
  )
}

function SummaryRow({ label, value, warn }) {
  return (
    <div className="flex justify-between gap-3 border-b border-line py-1.5 last:border-0">
      <span className="text-muted">{label}</span>
      <span className={`text-right font-medium ${warn ? 'text-amber-500' : ''}`}>{value}</span>
    </div>
  )
}

// --- per-platform preview ---------------------------------------------------
function PlatformPreview({ platform, data }) {
  const { user, content, media, link, hashtags, location, firstComment, when } = data
  const name = user?.full_name || user?.email?.split('@')[0] || 'Your Brand'
  const handle = '@' + (user?.email?.split('@')[0] || 'yourbrand')
  const initial = name.slice(0, 1).toUpperCase()
  const accent = PLATFORMS[platform]?.color || '#6366f1'
  const showFirstComment = FIRST_COMMENT_PLATFORMS.has(platform) && firstComment.trim()
  const tags = hashtags.map((t) => `#${t}`).join(' ')

  return (
    <div className="mx-auto max-w-sm overflow-hidden rounded-2xl border border-line bg-surface text-body shadow-sm">
      {/* header */}
      <div className="flex items-center gap-2 p-3">
        <span
          className="grid h-9 w-9 shrink-0 place-items-center rounded-full text-sm font-bold text-white"
          style={{ background: accent }}
        >
          {initial}
        </span>
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold">{name}</div>
          <div className="truncate text-xs text-muted">
            {platform === 'twitter' || platform === 'threads' ? handle : 'Sponsored'} · {when}
          </div>
        </div>
        <span className="ml-auto"><PlatformIcon platform={platform} size={18} /></span>
      </div>

      {/* text */}
      {content.trim() && (
        <p className="whitespace-pre-wrap px-3 pb-2 text-sm leading-relaxed">{content}</p>
      )}
      {tags && <p className="px-3 pb-2 text-sm text-sky-500">{tags}</p>}
      {location.trim() && (
        <p className="px-3 pb-2 text-xs text-muted">📍 {location}</p>
      )}

      {/* media */}
      {media.length > 0 && <PreviewMedia media={media} platform={platform} />}

      {/* link preview */}
      {link.trim() && media.length === 0 && <LinkPreview url={link} />}

      {/* engagement bar */}
      <div className="flex items-center gap-4 border-t border-line px-3 py-2 text-xs text-muted">
        <span>♡ Like</span>
        <span>💬 Comment</span>
        <span>↗ Share</span>
      </div>

      {showFirstComment && (
        <div className="border-t border-line px-3 py-2 text-xs">
          <span className="font-semibold">{handle}</span>{' '}
          <span className="text-muted">{firstComment}</span>
        </div>
      )}
    </div>
  )
}

function PreviewMedia({ media, platform }) {
  // Pinterest leans portrait; everything else shows a square-ish frame.
  const ratio = platform === 'pinterest' ? '2 / 3' : '1 / 1'
  if (media.length === 1) {
    const m = media[0]
    return m.type === 'video' ? (
      <video src={m.url} controls className="w-full bg-black" style={{ aspectRatio: ratio }} />
    ) : (
      <img src={m.url} alt="" className="w-full object-cover" style={{ aspectRatio: ratio }} />
    )
  }
  return (
    <div className="grid grid-cols-2 gap-0.5">
      {media.slice(0, 4).map((m, i) => (
        <div key={m.id} className="relative">
          {m.type === 'video' ? (
            <video src={m.url} className="aspect-square w-full object-cover" />
          ) : (
            <img src={m.url} alt="" className="aspect-square w-full object-cover" />
          )}
          {i === 3 && media.length > 4 && (
            <div className="absolute inset-0 grid place-items-center bg-black/50 text-lg font-bold text-white">
              +{media.length - 4}
            </div>
          )}
        </div>
      ))}
    </div>
  )
}

function LinkPreview({ url }) {
  let domain = url
  try {
    domain = new URL(url.startsWith('http') ? url : `https://${url}`).hostname
  } catch {
    /* keep raw */
  }
  return (
    <div className="m-3 overflow-hidden rounded-xl border border-line">
      <div className="grid h-28 place-items-center bg-inset text-3xl">🔗</div>
      <div className="p-2">
        <div className="text-xs uppercase text-muted">{domain}</div>
        <div className="truncate text-sm font-medium">{url}</div>
      </div>
    </div>
  )
}

// --- success screen ---------------------------------------------------------
function SuccessScreen({ result, onAnother, onScheduled, onDashboard }) {
  return (
    <div className="grid min-h-[60vh] place-items-center">
      <div className="card max-w-md p-8 text-center">
        <div className="mx-auto mb-4 grid h-20 w-20 place-items-center rounded-full bg-sky-500/15 text-4xl">
          ✅
        </div>
        <h2 className="text-xl font-bold">
          {result.scheduled ? 'Post scheduled successfully' : 'Post published successfully'}
        </h2>
        <p className="mt-1 text-sm text-muted">
          {result.scheduled ? `Going live ${result.when}` : 'Your content is on its way.'}
        </p>

        <div className="mt-5 rounded-xl border border-line p-3 text-left text-sm">
          <SummaryRow label="Platforms" value={result.platforms.map((p) => PLATFORMS[p].label).join(', ')} />
          <SummaryRow label="When" value={result.when} />
          <SummaryRow label="Media" value={`${result.mediaCount} file(s)`} />
          <SummaryRow label="Characters" value={result.charCount} />
        </div>

        <div className="mt-6 flex flex-col gap-2">
          <button onClick={onAnother} className="btn btn-primary">Create another post</button>
          <button onClick={onScheduled} className="btn btn-ghost">View scheduled posts</button>
          <button onClick={onDashboard} className="btn btn-ghost">Go to dashboard</button>
        </div>
      </div>
    </div>
  )
}
