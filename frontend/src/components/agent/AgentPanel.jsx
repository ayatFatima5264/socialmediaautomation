import React, { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react'
import { api } from '../../lib/api'
import Logo from '../Logo.jsx'

const EXAMPLE_PROMPTS = [
  'What needs my attention this week?',
  'Plan three posts for my business this week',
  'Draft a launch post for every connected platform',
]

export const DEFAULT_AGENT_PROMPTS = EXAMPLE_PROMPTS

function Bubble({ role, children }) {
  const mine = role === 'user'
  return (
    <div className={`flex ${mine ? 'justify-end' : 'justify-start'}`}>
      <div className={`max-w-[85%] rounded-2xl px-4 py-3 text-sm whitespace-pre-wrap ${mine ? 'bg-[#6C3BFF] text-white' : 'bg-white border border-gray-200 text-[#0B1024]'}`}>
        {children}
      </div>
    </div>
  )
}

function Field({ label, value }) {
  if (value === null || value === undefined || value === '') return null
  return <div><span className="text-gray-500">{label}:</span> <span className="text-[#0B1024]">{String(value)}</span></div>
}

function ActionCard({ action, onConfirm, onCancel, busy }) {
  if (!action) return null
  const pending = action.requires_confirmation && action.status === 'pending_confirmation'
  const preview = action.preview || {}
  const result = action.result || {}
  return (
    <div className="bg-white border border-amber-200 rounded-xl p-3 text-xs text-[#0B1024] space-y-2">
      <div className="flex items-center justify-between gap-2">
        <div className="font-semibold">Action #{action.id}: {action.tool_name}</div>
        <span className="px-2 py-0.5 rounded-full bg-gray-100 text-gray-700">{action.status}</span>
      </div>
      {preview.summary && <div className="font-medium">{preview.summary}</div>}
      <Field label="Target" value={preview.target ? JSON.stringify(preview.target) : null} />
      <Field label="Content" value={preview.content_preview} />
      <Field label="Requested time" value={preview.requested_scheduled_time || preview.scheduled_time} />
      {Array.isArray(preview.warnings) && preview.warnings.length > 0 && (
        <div className="text-amber-700">{preview.warnings.map((w, i) => <div key={i}>⚠ {w}</div>)}</div>
      )}
      {Object.keys(result).length > 0 && (
        <div className="bg-[#F7F8FC] p-2 rounded space-y-1">
          <div className="text-gray-500 mb-1">Result</div>
          <Field label="status" value={result.status} />
          <Field label="post_id" value={result.post_id} />
          <Field label="plan_id" value={result.plan_id} />
          <Field label="platform" value={result.platform} />
          <Field label="changed" value={Array.isArray(result.changed) ? result.changed.join(', ') : result.changed} />
          {result.before?.content && result.after?.content && result.before.content !== result.after.content && (
            <div className="text-[11px] space-y-1">
              <div><span className="text-gray-500">Before:</span> <span className="text-red-700">{String(result.before.content).slice(0,180)}</span></div>
              <div><span className="text-gray-500">After:</span> <span className="text-green-700">{String(result.after.content).slice(0,180)}</span></div>
            </div>
          )}
          <Field label="deleted" value={result.deleted} />
          <Field label="disconnected" value={result.disconnected} />
          <Field label="external_id" value={result.external_id} />
          <Field label="message" value={result.message} />
        </div>
      )}
      {action.error && <div className="text-red-600">Error: {action.error}</div>}
      {pending && (
        <div className="flex gap-2">
          <button onClick={() => onConfirm(action)} disabled={busy} className="px-3 py-1.5 rounded-lg bg-[#6C3BFF] text-white disabled:opacity-50">Confirm & Execute</button>
          <button onClick={() => onCancel(action)} disabled={busy} className="px-3 py-1.5 rounded-lg bg-white border border-gray-300 text-[#0B1024] disabled:opacity-50">Cancel</button>
        </div>
      )}
    </div>
  )
}

const AgentPanel = forwardRef(function AgentPanel({ module = 'general', title = 'Xelobot Agent', initialPrompt = '', context = {}, onActionComplete, showQuickPrompts = true, showComposer = true, showHeader = true, placeholder = 'Tell Xelobot what you want...', className = '' }, ref) {
  const [session, setSession] = useState(null)
  const [messages, setMessages] = useState([])
  const [actions, setActions] = useState([])
  const [input, setInput] = useState(initialPrompt)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [suggested, setSuggested] = useState([])
  const listRef = useRef(null)
  const inputRef = useRef(null)

  useEffect(() => { if (listRef.current) listRef.current.scrollTop = listRef.current.scrollHeight }, [messages, busy, actions])

  async function ensureSession() {
    if (session) return session
    const s = await api.createAgentSession({ module, title, context })
    setSession(s)
    return s
  }

  function upsertAction(action) {
    if (!action) return
    setActions((prev) => {
      const idx = prev.findIndex((a) => a.id === action.id)
      if (idx === -1) return [...prev, action]
      const next = [...prev]; next[idx] = action; return next
    })
  }

  async function refreshSession(id) {
    const detail = await api.getAgentSession(id)
    setSession(detail.session)
    setMessages(detail.messages || [])
    setActions(detail.actions || [])
  }

  async function send(text) {
    const content = (text ?? input).trim()
    if (!content || busy) return
    setError(''); setBusy(true)
    const optimistic = { id: `local-${Date.now()}`, role: 'user', kind: 'message', content }
    setMessages((m) => [...m, optimistic])
    setInput('')
    try {
      const s = await ensureSession()
      const res = await api.sendAgentMessage(s.id, { content, module, context })
      setSession(res.session)
      setMessages((m) => [...m.filter((x) => x.id !== optimistic.id), ...(res.messages || [res.message])])
      upsertAction(res.action)
      setSuggested(res.suggested_prompts || [])
      if (s?.id) await refreshSession(s.id)
      if (onActionComplete) await onActionComplete(res)
    } catch (e) {
      setError(e.message || 'Agent request failed')
      setMessages((m) => m.filter((x) => x.id !== optimistic.id))
      setInput(content)
    } finally { setBusy(false) }
  }

  function prompt(text) {
    const next = String(text || '').trim()
    if (!next) return
    setInput(next)
    requestAnimationFrame(() => inputRef.current?.focus())
  }

  useImperativeHandle(ref, () => ({ send, prompt, focus: () => inputRef.current?.focus() }))

  async function confirm(action) {
    if (!session || !action?.confirmation_token || busy) return
    setBusy(true); setError('')
    try {
      const res = await api.confirmAgentAction(session.id, { confirmation_token: action.confirmation_token })
      setSession(res.session)
      setMessages((m) => [...m, ...(res.messages || [res.message])])
      upsertAction(res.action)
      await refreshSession(session.id)
      if (onActionComplete) await onActionComplete(res)
    } catch (e) { setError(e.message || 'Confirmation failed') }
    finally { setBusy(false) }
  }

  async function cancel(action) {
    if (!session || !action?.id || busy) return
    setBusy(true); setError('')
    try {
      const res = await api.cancelAgentAction(session.id, action.id, { reason: 'Cancelled by user from UI' })
      setSession(res.session)
      setMessages((m) => [...m, ...(res.messages || [res.message])])
      upsertAction(res.action)
      await refreshSession(session.id)
    } catch (e) { setError(e.message || 'Cancel failed') }
    finally { setBusy(false) }
  }

  const pendingActions = actions.filter((a) => a.requires_confirmation && a.status === 'pending_confirmation')
  const latestPending = pendingActions[pendingActions.length - 1]

  return (
    <div className={`bg-[#F7F8FC] border border-gray-200 rounded-2xl overflow-hidden flex flex-col min-h-[420px] ${className}`}>
      {showHeader && (
      <div className="px-4 py-3 border-b border-gray-200 bg-white flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <Logo size={32} className="shrink-0" />
        <div>
          <div className="text-sm font-semibold text-[#0B1024]">{title}</div>
          <div className="text-xs text-gray-500">Your AI social media employee</div>
        </div>
        </div>
        <div className="text-xs text-gray-500">{session ? `Session #${session.id}` : 'New session'}</div>
      </div>
      )}
      <div ref={listRef} className="flex-1 overflow-auto p-4 space-y-3" aria-live="polite" aria-label="Conversation">
        {messages.length === 0 && (
          <div className="text-sm text-gray-600 bg-white border border-dashed border-gray-300 rounded-xl p-4">
            <p className="font-medium text-[#0B1024]">Hi, I’m Xelobot, your AI social media employee. Tell me what you need and I’ll plan, write and design it using your connected accounts and business context.</p>
            <p className="mt-1">I’ll show you a preview and ask before I publish, schedule, delete or change account settings.</p>
            {showQuickPrompts && (
              <div className="mt-3 flex flex-wrap gap-2">
                {EXAMPLE_PROMPTS.map((p) => <button key={p} type="button" onClick={() => send(p)} disabled={busy} className="rounded-full border border-[#6C3BFF]/20 bg-[#6C3BFF]/5 px-3 py-1.5 text-xs font-medium text-[#6C3BFF] transition hover:bg-[#6C3BFF]/10 disabled:opacity-50">{p}</button>)}
              </div>
            )}
          </div>
        )}
        {messages.map((m) => <Bubble key={m.id} role={m.role}>{m.content}</Bubble>)}
        <ActionCard action={latestPending} onConfirm={confirm} onCancel={cancel} busy={busy} />
        {busy && <div className="flex items-center gap-2 text-xs text-gray-500" role="status"><span className="h-2 w-2 animate-pulse rounded-full bg-[#2583FF]" />Xelobot is working...</div>}
      </div>
      {suggested.length > 0 && (
        <div className="px-4 pb-2 flex flex-wrap gap-2">
          {suggested.slice(0, 4).map((s) => (
            <button key={s} onClick={() => send(s)} className="text-xs px-3 py-1.5 rounded-full bg-white border border-gray-200 hover:border-[#6C3BFF] text-[#0B1024]">{s}</button>
          ))}
        </div>
      )}
      {error && <div className="px-4 pb-2 text-xs text-red-600" role="alert">{error}</div>}
      {showComposer && (
        <div className="p-3 border-t border-gray-200 bg-white flex gap-2">
          <input ref={inputRef} value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send() } }} placeholder={placeholder} className="flex-1 rounded-xl border border-gray-200 px-3 py-2 text-sm outline-none focus:border-[#6C3BFF]" />
          <button onClick={() => send()} disabled={busy || !input.trim()} className="px-4 py-2 rounded-xl bg-[#6C3BFF] text-white text-sm disabled:opacity-50">Send</button>
        </div>
      )}
    </div>
  )
})

export default AgentPanel
