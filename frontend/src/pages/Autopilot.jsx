import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import AgentPanel from '../components/agent/AgentPanel.jsx'
import Logo from '../components/Logo.jsx'
import { api } from '../lib/api.js'

const button = 'rounded-lg px-3 py-2 text-xs font-semibold transition disabled:opacity-50'
const dateText = (value) => value ? new Date(value).toLocaleString() : 'Not scheduled'
const shortDate = (value) => value ? new Date(value).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : 'Not scheduled'

const SUGGESTIONS = [
  { title: 'Create a YouTube content strategy', prompt: 'Create a YouTube content strategy for my brand. Use my connected accounts and business context, and suggest a practical posting plan.', icon: 'play' },
  { title: 'Plan and schedule posts for this week', prompt: 'Plan and schedule posts for this week across my connected social accounts. Show me the plan before scheduling anything.', icon: 'calendar' },
  { title: 'Analyze my social media performance', prompt: 'Analyze my social media performance and tell me what needs attention this week, with clear next steps.', icon: 'chart' },
  { title: 'Write an engaging social media post', prompt: 'Write an engaging social media post for my business using my brand voice. Give me a draft I can review.', icon: 'pen' },
  { title: 'Manage my connected social accounts', prompt: 'Review my connected social accounts and help me manage them. Tell me what is connected, what needs attention, and what actions you can take.', icon: 'link' },
  { title: 'Create a content calendar', prompt: 'Create a content calendar for my social media channels based on my goals and brand voice. Prepare a draft plan for review.', icon: 'grid' },
]

const QUICK_EMOJIS = ['âœ¨', 'ðŸš€', 'ðŸ“…', 'ðŸ’¡', 'ðŸ”¥', 'âœ…']

function Activity({ item }) {
  const failed = item.event_type.includes('fail')
  return (
    <div className="flex gap-3 border-l-2 border-[#6C3BFF]/30 py-2 pl-3">
      <span className={`mt-1 h-2 w-2 shrink-0 rounded-full ${failed ? 'bg-red-500' : 'bg-[#2583FF]'}`} />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
          <p className="text-sm font-medium text-[#0B1024]">{item.message}</p>
          <time className="text-[11px] text-gray-400">{dateText(item.created_at)}</time>
        </div>
        {item.error && <p className="mt-1 text-xs text-red-700">{item.error}</p>}
        {item.details?.post_ids?.length > 0 && <p className="mt-1 text-[11px] text-gray-500">Post IDs: {item.details.post_ids.join(', ')}</p>}
      </div>
    </div>
  )
}

function SuggestionIcon({ name }) {
  const common = 'h-5 w-5'
  const icons = {
    play: <svg viewBox="0 0 24 24" fill="none" className={common}><path d="M8 7.5v9l8-4.5L8 7.5Z" fill="currentColor" /><rect x="3" y="4" width="18" height="16" rx="4" stroke="currentColor" strokeWidth="1.5" /></svg>,
    calendar: <svg viewBox="0 0 24 24" fill="none" className={common}><rect x="3" y="5" width="18" height="16" rx="3" stroke="currentColor" strokeWidth="1.5" /><path d="M8 3v4M16 3v4M3 10h18" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>,
    chart: <svg viewBox="0 0 24 24" fill="none" className={common}><path d="M5 19V9m7 10V5m7 14v-7" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" /><path d="M4 19h16" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>,
    pen: <svg viewBox="0 0 24 24" fill="none" className={common}><path d="m4 20 3.2-.8L19 7.4 16.6 5 4.8 16.8 4 20Z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" /><path d="m13.8 7.8 2.4 2.4" stroke="currentColor" strokeWidth="1.5" /></svg>,
    link: <svg viewBox="0 0 24 24" fill="none" className={common}><path d="M9 7H7a5 5 0 0 0 0 10h2m6-10h2a5 5 0 0 1 0 10h-2M8 12h8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>,
    grid: <svg viewBox="0 0 24 24" fill="none" className={common}><rect x="4" y="4" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="1.5" /><rect x="13" y="4" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="1.5" /><rect x="4" y="13" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="1.5" /><rect x="13" y="13" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="1.5" /></svg>,
  }
  return icons[name] || icons.pen
}

function RobotMascot() {
  return (
    <div className="relative mx-auto h-[118px] w-[118px]">
      <div className="absolute inset-0 rounded-full bg-[radial-gradient(circle_at_50%_45%,rgba(124,92,255,0.45),rgba(37,131,255,0.18)_45%,transparent_72%)] blur-md" />
      <div className="absolute -inset-3 rounded-full bg-gradient-to-br from-[#6C3BFF]/20 to-[#2583FF]/20 blur-xl" />
      <svg viewBox="0 0 120 120" className="relative h-full w-full drop-shadow-[0_12px_24px_rgba(91,61,255,0.28)]" aria-hidden="true">
        <defs>
          <linearGradient id="botBody" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#F4F2FF" />
            <stop offset="55%" stopColor="#D9D7FF" />
            <stop offset="100%" stopColor="#A9C6FF" />
          </linearGradient>
          <linearGradient id="botAccent" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#7C5CFF" />
            <stop offset="100%" stopColor="#2583FF" />
          </linearGradient>
        </defs>
        <ellipse cx="60" cy="104" rx="28" ry="6" fill="#6C3BFF" fillOpacity="0.18" />
        <path d="M60 18v-8" stroke="url(#botAccent)" strokeWidth="3" strokeLinecap="round" />
        <circle cx="60" cy="8" r="4" fill="#7C5CFF" />
        <circle cx="60" cy="8" r="7" fill="#7C5CFF" fillOpacity="0.18" />
        <rect x="28" y="26" width="64" height="50" rx="22" fill="url(#botBody)" stroke="#B9B5FF" strokeWidth="1.5" />
        <rect x="36" y="36" width="48" height="28" rx="14" fill="#0F1635" />
        <circle cx="49" cy="50" r="4.5" fill="#7DD3FF" />
        <circle cx="71" cy="50" r="4.5" fill="#7DD3FF" />
        <circle cx="50.5" cy="48.5" r="1.5" fill="white" />
        <circle cx="72.5" cy="48.5" r="1.5" fill="white" />
        <path d="M53 58c4 3 10 3 14 0" stroke="#8EA7FF" strokeWidth="1.8" strokeLinecap="round" />
        <rect x="19" y="43" width="7" height="16" rx="3.5" fill="url(#botBody)" stroke="#B9B5FF" />
        <rect x="94" y="43" width="7" height="16" rx="3.5" fill="url(#botBody)" stroke="#B9B5FF" />
        <path d="M43 78h34l-4 18a8 8 0 0 1-7.8 6H54.8A8 8 0 0 1 47 96l-4-18Z" fill="url(#botBody)" stroke="#B9B5FF" strokeWidth="1.5" />
        <rect x="50" y="84" width="20" height="8" rx="4" fill="url(#botAccent)" fillOpacity="0.18" />
        <circle cx="55" cy="88" r="1.6" fill="#6C3BFF" />
        <circle cx="60" cy="88" r="1.6" fill="#5A7CFF" />
        <circle cx="65" cy="88" r="1.6" fill="#2583FF" />
      </svg>
    </div>
  )
}

function AutomationCard({ automation, plan, onRefresh, busy, runAction, onActivate }) {
  const [autoPublish, setAutoPublish] = useState(automation.auto_publish)
  const [confirmActivation, setConfirmActivation] = useState(false)
  const [showActivity, setShowActivity] = useState(true)
  const runs = automation.runs || []
  const pendingRuns = runs.filter((run) => run.status === 'awaiting_approval')
  return (
    <section className="overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-sm">
      <div className="border-b border-gray-100 p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-lg font-semibold text-[#0B1024]">{automation.name}</h2>
              <span className={`rounded-full px-2.5 py-1 text-[11px] font-semibold ${automation.status === 'active' ? 'bg-green-50 text-green-700' : automation.status === 'paused' ? 'bg-amber-50 text-amber-800' : 'bg-gray-100 text-gray-600'}`}>{automation.status}</span>
            </div>
            <p className="mt-1 text-xs text-gray-500">{automation.platforms.join(' Â· ')} Â· {automation.posts_per_week} posts/week Â· {automation.duration_days}-day content cycles Â· {automation.timezone}</p>
            <p className="mt-2 max-w-3xl text-sm text-gray-700">{automation.instructions}</p>
            {(automation.status === 'active' || automation.status === 'paused') && <p className="mt-2 text-xs text-gray-500">Pausing stops new runs; posts already scheduled will still publish. Stopping cancels pending approvals and future scheduled posts. A post already being sent is allowed to finish.</p>}
          </div>
          {automation.status === 'active' && <button className={`${button} border border-amber-200 bg-amber-50 text-amber-800`} onClick={() => runAction(automation, 'pause')} disabled={busy}>Pause</button>}
          {automation.status === 'paused' && <div className="flex gap-2"><button className={`${button} bg-[#6C3BFF] text-white`} onClick={() => runAction(automation, 'resume')} disabled={busy}>Resume</button><button className={`${button} border border-red-200 text-red-700`} onClick={() => runAction(automation, 'stop')} disabled={busy}>Stop</button></div>}
          {automation.status === 'draft' && <button className={`${button} border border-red-200 text-red-700`} onClick={() => runAction(automation, 'stop')} disabled={busy}>Discard</button>}
        </div>

        {automation.status === 'draft' && (
          <div className="mt-4 rounded-xl border border-[#6C3BFF]/20 bg-[#F7F8FC] p-3 sm:p-4">
            <p className="text-sm font-semibold text-[#0B1024]">Review the automation rules</p>
            {plan && <div className="mt-2 text-sm"><p className="font-medium text-[#6C3BFF]">{plan.theme || 'Content strategy'}</p><p className="mt-1 text-gray-600">{plan.summary}</p><div className="mt-2 grid gap-1 text-xs text-gray-600 sm:grid-cols-2"><p>Platforms: {automation.platforms.join(', ')}</p><p>Cadence: {automation.posts_per_week} posts per week</p><p>Goals: {automation.goals.join(', ') || 'Engagement and consistent content'}</p><p>Content mix: {automation.content_mix.join(', ') || 'Recommended by Xelobot'}</p></div>{plan.topics?.length > 0 && <p className="mt-2 text-xs text-gray-500">Upcoming themes: {plan.topics.slice(0, 5).map((topic) => topic.topic).join(' Â· ')}</p>}</div>}
            {!plan && <p className="mt-2 text-xs text-gray-600">The strategy preview was invalidated by a rule change. Xelobot will prepare a fresh strategy from these approved settings on the first cycle; generated posts will wait for approval unless auto-publishing is enabled.</p>}
            <label className="mt-4 flex cursor-pointer items-start gap-2 rounded-lg border border-amber-200 bg-white p-3 text-xs text-[#0B1024]">
              <input type="checkbox" checked={autoPublish} onChange={(event) => setAutoPublish(event.target.checked)} className="mt-0.5 accent-[#6C3BFF]" />
              <span><strong>Enable auto-publishing without per-post approval.</strong><br /><span className="text-gray-500">This lets Xelobot schedule and publish posts under the connected accountsâ€™ permissions. Leave off to review each batch first.</span></span>
            </label>
            {!confirmActivation ? (
              <button className={`${button} mt-3 bg-[#6C3BFF] text-white`} onClick={() => setConfirmActivation(true)}>Review & activate</button>
            ) : (
              <div className="mt-3 rounded-lg border border-[#6C3BFF]/30 bg-white p-3">
                <p className="text-sm font-semibold text-[#0B1024]">Confirm activation</p>
                <p className="mt-1 text-xs text-gray-600">{autoPublish ? 'Auto-publishing is ON. Posts generated under this approved rule can be published automatically.' : 'Auto-publishing is OFF. Every generated batch will wait for your approval.'} The first content cycle may run as soon as you activate.</p>
                <div className="mt-3 flex gap-2"><button className={`${button} bg-[#6C3BFF] text-white`} onClick={() => onActivate(automation, autoPublish)} disabled={busy}>Confirm activation</button><button className={`${button} border border-gray-200 text-gray-600`} onClick={() => setConfirmActivation(false)} disabled={busy}>Cancel</button></div>
              </div>
            )}
          </div>
        )}

        {(automation.status === 'active' || automation.status === 'paused') && <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-gray-500"><span>Next run: {automation.status === 'paused' ? 'Paused' : dateText(automation.next_run_at)}</span><span>Last run: {dateText(automation.last_run_at)}</span><span>Auto-publishing: <strong className={automation.auto_publish ? 'text-amber-700' : 'text-green-700'}>{automation.auto_publish ? 'On' : 'Off'}</strong></span>{automation.status === 'active' && <button className="text-[#6C3BFF] underline" onClick={() => runAction(automation, 'stop')} disabled={busy}>Stop automation</button>}</div>}
      </div>

      {pendingRuns.length > 0 && <div className="border-b border-gray-100 bg-amber-50/60 p-4"><h3 className="text-sm font-semibold text-[#0B1024]">Review generated posts</h3>{pendingRuns.map((run) => <div className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200 bg-white p-3" key={run.id}><p className="text-xs text-gray-700">Run #{run.id} Â· {run.generated_count} posts Â· plan #{run.plan_id}</p><div className="flex gap-2"><Link to={`/planner?plan=${run.plan_id}`} className={`${button} border border-gray-200 text-[#0B1024]`}>Review plan</Link><button className={`${button} bg-[#6C3BFF] text-white`} disabled={busy} onClick={() => runAction(automation, 'approve', run.id)}>Approve & schedule</button><button className={`${button} border border-red-200 text-red-700`} disabled={busy} onClick={() => runAction(automation, 'reject', run.id)}>Reject batch</button></div></div>)}</div>}

      {runs.length > 0 && <div className="border-b border-gray-100 p-4"><h3 className="text-sm font-semibold text-[#0B1024]">Recent executions</h3><div className="mt-2 space-y-2">{runs.map((run) => <div key={run.id} className="flex flex-wrap justify-between gap-x-4 gap-y-1 rounded-lg bg-[#F7F8FC] px-3 py-2 text-xs"><span className="text-[#0B1024]">Run #{run.id} Â· {run.status} Â· {run.generated_count} posts Â· attempt {run.attempts}</span><span className="text-gray-500">Started {dateText(run.started_at)}</span>{run.error && <span className="w-full text-red-700">{run.error}</span>}</div>)}</div></div>}

      <div className="p-4">
        <button className="text-sm font-semibold text-[#6C3BFF]" onClick={() => setShowActivity((value) => !value)}>{showActivity ? 'Hide' : 'Show'} activity history ({(automation.activities || []).length})</button>
        {showActivity && <div className="mt-2">{automation.activities?.length ? automation.activities.map((item) => <Activity key={item.id} item={item} />) : <p className="mt-2 text-xs text-gray-500">No automation activity yet.</p>}</div>}
      </div>
    </section>
  )
}

export default function Autopilot() {
  const [automations, setAutomations] = useState([])
  const [plans, setPlans] = useState({})
  const [error, setError] = useState('')
  const [busyKey, setBusyKey] = useState('')
  const [loading, setLoading] = useState(true)
  const [composer, setComposer] = useState('')
  const [showEmoji, setShowEmoji] = useState(false)
  const agentRef = useRef(null)
  const composerRef = useRef(null)

  const refresh = useCallback(async () => {
    try {
      const result = await api.listAutopilotAutomations()
      const rows = result.automations || []
      setAutomations(rows)
      const planPairs = await Promise.all(rows.filter((row) => row.preview_plan_id).map(async (row) => {
        try { return [row.preview_plan_id, await api.getPlan(row.preview_plan_id)] } catch { return [row.preview_plan_id, null] }
      }))
      setPlans(Object.fromEntries(planPairs.filter(([, plan]) => plan)))
      setError('')
    } catch (err) { setError(err.message || 'Could not load Autopilot status.') }
    finally { setLoading(false) }
  }, [])
  useEffect(() => { refresh(); const timer = window.setInterval(refresh, 15000); return () => window.clearInterval(timer) }, [refresh])

  const context = useMemo(() => ({ capability: 'persistent_autopilot', approval_required: true, automations: automations.map(({ id, status, platforms, posts_per_week, auto_publish }) => ({ id, status, platforms, posts_per_week, auto_publish })) }), [automations])
  const active = useMemo(() => automations.filter((a) => a.status === 'active'), [automations])
  const paused = useMemo(() => automations.filter((a) => a.status === 'paused'), [automations])
  const drafts = useMemo(() => automations.filter((a) => a.status === 'draft'), [automations])
  const nextRuns = useMemo(() => active.filter((a) => a.next_run_at).sort((a, b) => new Date(a.next_run_at) - new Date(b.next_run_at)).slice(0, 3), [active])
  const quickStats = useMemo(() => {
    const stats = []
    if (automations.length) stats.push({ label: 'Automations', value: String(automations.length) })
    if (active.length) stats.push({ label: 'Active now', value: String(active.length) })
    const due = active.filter((a) => a.next_run_at).length
    if (due) stats.push({ label: 'Scheduled next', value: String(due) })
    const pending = automations.reduce((n, a) => n + (a.runs || []).filter((r) => r.status === 'awaiting_approval').length, 0)
    if (pending) stats.push({ label: 'Needs review', value: String(pending) })
    return stats
  }, [automations, active])

  function handleSuggestion(prompt) {
    setComposer('')
    setShowEmoji(false)
    agentRef.current?.send(prompt)
  }

  function sendComposer() {
    const text = composer.trim()
    if (!text) return
    agentRef.current?.send(text)
    setComposer('')
    setShowEmoji(false)
  }

  function promptNewAutomation() {
    handleSuggestion('Create a new automation for my social media. Ask me only for the missing details, then prepare a draft strategy for review.')
  }

  async function runAction(automation, action, runId) {
    const key = `${automation.id}:${action}:${runId || ''}`
    setBusyKey(key); setError('')
    try {
      if (action === 'pause') await api.pauseAutopilotAutomation(automation.id)
      if (action === 'resume') await api.resumeAutopilotAutomation(automation.id)
      if (action === 'stop') await api.stopAutopilotAutomation(automation.id)
      if (action === 'approve' || action === 'reject') await api.reviewAutopilotRun(automation.id, runId, action === 'approve')
      await refresh()
    } catch (err) { setError(err.message || `Could not ${action} Autopilot.`) }
    finally { setBusyKey('') }
  }

  async function activate(automation, autoPublish) {
    setBusyKey(`${automation.id}:activate`); setError('')
    try { await api.activateAutopilotAutomation(automation.id, { auto_publish: autoPublish }); await refresh() }
    catch (err) { setError(err.message || 'Could not activate Autopilot.') }
    finally { setBusyKey('') }
  }

  return (
    <div className="relative mx-auto max-w-[1480px] pb-6">
      <div className="pointer-events-none absolute inset-x-0 top-0 -z-10 h-72 bg-[radial-gradient(ellipse_at_top,rgba(124,92,255,0.16),transparent_55%),radial-gradient(ellipse_at_80%_10%,rgba(37,131,255,0.12),transparent_45%)]" />
      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.45fr)_minmax(320px,.72fr)]">
        <div className="space-y-4">
          <section className="overflow-hidden rounded-3xl border border-[#6C3BFF]/12 bg-white/90 shadow-[0_10px_40px_-20px_rgba(47,39,104,0.35)] backdrop-blur">
            <div className="px-5 pb-5 pt-5 sm:px-7 sm:pt-6">
              <div className="mx-auto max-w-3xl text-center">
                <RobotMascot />
                <p className="mt-3 text-xs font-semibold uppercase tracking-[0.22em] text-[#6C3BFF]">Xelobot Autopilot</p>
                <h1 className="mt-2 text-2xl font-bold tracking-tight text-[#0B1024] sm:text-4xl">
                  I&apos;m Your AI Assistant, <span className="bg-gradient-to-r from-[#6C3BFF] to-[#2583FF] bg-clip-text text-transparent">How Can I Assist You Today?</span>
                </h1>
                <p className="mx-auto mt-3 max-w-2xl text-sm text-gray-600 sm:text-base">Plan, create and manage your social media with the power of AI.</p>
              </div>

              <div className="mt-6 grid gap-3 sm:grid-cols-2">
                {SUGGESTIONS.map((item) => (
                  <button key={item.title} type="button" onClick={() => handleSuggestion(item.prompt)} className="group flex items-start gap-3 rounded-2xl border border-gray-200 bg-[#FBFAFF] p-4 text-left shadow-sm transition hover:-translate-y-0.5 hover:border-[#6C3BFF]/35 hover:bg-white hover:shadow-md">
                    <span className="mt-0.5 grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-gradient-to-br from-[#6C3BFF]/12 to-[#2583FF]/12 text-[#6C3BFF] ring-1 ring-[#6C3BFF]/10 transition group-hover:from-[#6C3BFF]/18 group-hover:to-[#2583FF]/18">
                      <SuggestionIcon name={item.icon} />
                    </span>
                    <span className="min-w-0">
                      <span className="block text-sm font-semibold text-[#0B1024]">{item.title}</span>
                      <span className="mt-1 block text-xs text-gray-500">Use this prompt in Autopilot chat</span>
                    </span>
                  </button>
                ))}
              </div>

              <div className="relative mt-5 rounded-2xl border border-[#6C3BFF]/15 bg-white p-2 shadow-[0_8px_24px_-18px_rgba(91,61,255,0.55)]">
                <div className="flex items-end gap-2">
                  <button type="button" title="Add attachment (coming soon)" onClick={() => setError('Attachments are not available in Autopilot chat yet. Describe what you need and Xelobot will help.')} className="grid h-11 w-11 shrink-0 place-items-center rounded-xl border border-gray-200 text-gray-500 transition hover:border-[#6C3BFF]/30 hover:bg-[#F7F8FC] hover:text-[#6C3BFF]" aria-label="Add attachment">
                    <svg viewBox="0 0 24 24" fill="none" className="h-5 w-5"><path d="m15 8-6.5 6.5a2.1 2.1 0 1 0 3 3L18 11a3.5 3.5 0 1 0-5-5L6.2 12.9a5 5 0 0 0 7 7L19 14" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" /></svg>
                  </button>
                  <textarea ref={composerRef} value={composer} onChange={(e) => setComposer(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendComposer() } }} rows={2} placeholder="Tell Xelobot what you want..." className="min-h-[52px] flex-1 resize-none rounded-xl border-0 bg-transparent px-2 py-2 text-sm text-[#0B1024] outline-none placeholder:text-gray-400" aria-label="Autopilot message" />
                  <div className="relative">
                    <button type="button" title="Insert emoji" onClick={() => setShowEmoji((v) => !v)} className="grid h-11 w-11 shrink-0 place-items-center rounded-xl border border-gray-200 text-gray-500 transition hover:border-[#6C3BFF]/30 hover:bg-[#F7F8FC]" aria-label="Insert emoji" aria-expanded={showEmoji}>
                      <svg viewBox="0 0 24 24" fill="none" className="h-5 w-5"><circle cx="12" cy="12" r="8" stroke="currentColor" strokeWidth="1.6" /><path d="M9 10h.01M15 10h.01M9 14c1.8 1.8 4.2 1.8 6 0" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
                    </button>
                    {showEmoji && (
                      <div className="absolute bottom-12 right-0 z-10 flex gap-1 rounded-xl border border-gray-200 bg-white p-2 shadow-lg">
                        {QUICK_EMOJIS.map((e) => <button key={e} type="button" onClick={() => { setComposer((v) => v + e); setShowEmoji(false); composerRef.current?.focus() }} className="grid h-8 w-8 place-items-center rounded-lg hover:bg-[#F7F8FC]">{e}</button>)}
                      </div>
                    )}
                  </div>
                  <button type="button" onClick={sendComposer} disabled={!composer.trim()} className="inline-flex h-11 shrink-0 items-center gap-2 rounded-xl bg-gradient-to-r from-[#6C3BFF] to-[#2583FF] px-4 text-sm font-semibold text-white shadow-[0_8px_18px_-10px_rgba(91,61,255,0.9)] transition hover:brightness-105 disabled:cursor-not-allowed disabled:opacity-50">
                    <span>Send</span>
                    <svg viewBox="0 0 24 24" fill="none" className="h-4 w-4"><path d="M5 12h12m-5-4 4 4-4 4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>
                  </button>
                </div>
                <p className="px-2 pb-1 pt-2 text-[11px] text-gray-500">Xelobot uses your connected accounts and asks before sensitive actions.</p>
              </div>
            </div>
          </section>

          <AgentPanel ref={agentRef} module="autopilot" title="Autopilot Chat" context={context} onActionComplete={refresh} showQuickPrompts={false} showComposer={false} showHeader={false} className="min-h-[320px] bg-white/90 shadow-[0_10px_40px_-24px_rgba(47,39,104,0.35)]" />
        </div>

        <aside className="space-y-4 xl:sticky xl:top-4 xl:self-start">
          <section className="rounded-3xl border border-gray-200 bg-white/90 p-5 shadow-[0_10px_40px_-24px_rgba(47,39,104,0.35)]">
            <div className="flex items-start justify-between gap-3">
              <div>
                <p className="text-xs font-semibold uppercase tracking-[0.16em] text-[#6C3BFF]">Workspace</p>
                <h2 className="mt-1 text-lg font-semibold text-[#0B1024]">Your Automations</h2>
                <p className="mt-1 text-xs text-gray-500">Real automation status from your Autopilot workspace.</p>
              </div>
              <a href="#automation-details" className="rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-semibold text-[#0B1024] transition hover:border-[#6C3BFF]/30 hover:text-[#6C3BFF]">View All</a>
            </div>

            <div className="mt-4 grid grid-cols-3 gap-2">
              <div className="rounded-2xl bg-[#F7F8FC] p-3"><div className="text-[11px] text-gray-500">Active</div><div className="mt-1 text-xl font-bold text-[#0B1024]">{loading ? '—' : active.length}</div></div>
              <div className="rounded-2xl bg-[#F7F8FC] p-3"><div className="text-[11px] text-gray-500">Paused</div><div className="mt-1 text-xl font-bold text-[#0B1024]">{loading ? '—' : paused.length}</div></div>
              <div className="rounded-2xl bg-[#F7F8FC] p-3"><div className="text-[11px] text-gray-500">Drafts</div><div className="mt-1 text-xl font-bold text-[#0B1024]">{loading ? '—' : drafts.length}</div></div>
            </div>

            <div className="mt-4">
              <div className="flex items-center justify-between"><h3 className="text-sm font-semibold text-[#0B1024]">Next scheduled runs</h3>{loading && <span className="text-[11px] text-gray-400">Loading...</span>}</div>
              <div className="mt-2 space-y-2">
                {!loading && nextRuns.length === 0 && <div className="rounded-xl border border-dashed border-gray-200 bg-[#FAFAFD] p-3 text-xs text-gray-500">No upcoming runs scheduled. Active automations will appear here.</div>}
                {nextRuns.map((a) => (
                  <div key={a.id} className="flex items-start justify-between gap-3 rounded-xl border border-gray-100 bg-[#FAFAFD] px-3 py-2.5">
                    <div className="min-w-0"><p className="truncate text-sm font-medium text-[#0B1024]">{a.name}</p><p className="mt-0.5 text-[11px] text-gray-500">{a.platforms.join(' · ') || 'No platforms set'}</p></div>
                    <span className="shrink-0 rounded-full bg-[#6C3BFF]/10 px-2 py-1 text-[10px] font-semibold text-[#6C3BFF]">{shortDate(a.next_run_at)}</span>
                  </div>
                ))}
              </div>
            </div>

            <button type="button" onClick={promptNewAutomation} className="mt-4 inline-flex w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-[#6C3BFF] to-[#2583FF] px-4 py-2.5 text-sm font-semibold text-white shadow-[0_10px_20px_-14px_rgba(91,61,255,0.95)] transition hover:brightness-105">
              <span className="text-base leading-none">+</span><span>Create New Automation</span>
            </button>
          </section>

          {quickStats.length > 0 && (
            <section className="rounded-3xl border border-gray-200 bg-white/90 p-5 shadow-[0_10px_40px_-24px_rgba(47,39,104,0.35)]">
              <h3 className="text-sm font-semibold text-[#0B1024]">Quick Stats</h3>
              <p className="mt-1 text-xs text-gray-500">Based on your current Autopilot data.</p>
              <div className="mt-3 grid grid-cols-2 gap-2">
                {quickStats.map((s) => (
                  <div key={s.label} className="rounded-2xl border border-gray-100 bg-[#FAFAFD] p-3">
                    <div className="text-lg font-bold text-[#0B1024]">{s.value}</div>
                    <div className="mt-0.5 text-[11px] text-gray-500">{s.label}</div>
                  </div>
                ))}
              </div>
            </section>
          )}

          <section className="rounded-3xl border border-[#6C3BFF]/10 bg-gradient-to-br from-[#F7F5FF] to-[#F3F8FF] p-5">
            <div className="flex items-center gap-3">
              <div className="grid h-10 w-10 place-items-center rounded-xl bg-white text-[#6C3BFF] shadow-sm"><Logo size={24} /></div>
              <div>
                <p className="text-sm font-semibold text-[#0B1024]">Xelobot works with your rules</p>
                <p className="text-xs text-gray-600">Review drafts, approvals, and schedules before anything sensitive happens.</p>
              </div>
            </div>
          </section>
        </aside>
      </div>

      <div id="automation-details" className="mt-6 space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-2">
          <div>
            <h2 className="text-lg font-semibold text-[#0B1024]">Automation details</h2>
            <p className="text-sm text-gray-500">Manage drafts, approvals, runs, and activity history.</p>
          </div>
        </div>
        {error && <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-3 text-sm text-red-700">{error}</div>}
        {loading && <p className="text-sm text-gray-500">Loading automation status...</p>}
        {!loading && automations.length === 0 && <div className="rounded-2xl border border-dashed border-gray-300 bg-white p-5 text-sm text-gray-600">No automation drafts yet. Use a suggestion above or tell Xelobot what you want to manage.</div>}
        {automations.map((automation) => <AutomationCard key={automation.id} automation={automation} plan={plans[automation.preview_plan_id]} onRefresh={refresh} busy={!!busyKey} runAction={runAction} onActivate={activate} />)}
      </div>
    </div>
  )
}
