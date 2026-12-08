import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import AgentPanel from '../components/agent/AgentPanel.jsx'
import { api } from '../lib/api.js'

const button = 'rounded-lg px-3 py-2 text-xs font-semibold transition disabled:opacity-50'
const dateText = (value) => value ? new Date(value).toLocaleString() : 'Not scheduled'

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
            <p className="mt-1 text-xs text-gray-500">{automation.platforms.join(' · ')} · {automation.posts_per_week} posts/week · {automation.duration_days}-day content cycles · {automation.timezone}</p>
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
            {plan && <div className="mt-2 text-sm"><p className="font-medium text-[#6C3BFF]">{plan.theme || 'Content strategy'}</p><p className="mt-1 text-gray-600">{plan.summary}</p><div className="mt-2 grid gap-1 text-xs text-gray-600 sm:grid-cols-2"><p>Platforms: {automation.platforms.join(', ')}</p><p>Cadence: {automation.posts_per_week} posts per week</p><p>Goals: {automation.goals.join(', ') || 'Engagement and consistent content'}</p><p>Content mix: {automation.content_mix.join(', ') || 'Recommended by Xelobot'}</p></div>{plan.topics?.length > 0 && <p className="mt-2 text-xs text-gray-500">Upcoming themes: {plan.topics.slice(0, 5).map((topic) => topic.topic).join(' · ')}</p>}</div>}
            {!plan && <p className="mt-2 text-xs text-gray-600">The strategy preview was invalidated by a rule change. Xelobot will prepare a fresh strategy from these approved settings on the first cycle; generated posts will wait for approval unless auto-publishing is enabled.</p>}
            <label className="mt-4 flex cursor-pointer items-start gap-2 rounded-lg border border-amber-200 bg-white p-3 text-xs text-[#0B1024]">
              <input type="checkbox" checked={autoPublish} onChange={(event) => setAutoPublish(event.target.checked)} className="mt-0.5 accent-[#6C3BFF]" />
              <span><strong>Enable auto-publishing without per-post approval.</strong><br /><span className="text-gray-500">This lets Xelobot schedule and publish posts under the connected accounts’ permissions. Leave off to review each batch first.</span></span>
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

      {pendingRuns.length > 0 && <div className="border-b border-gray-100 bg-amber-50/60 p-4"><h3 className="text-sm font-semibold text-[#0B1024]">Review generated posts</h3>{pendingRuns.map((run) => <div className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200 bg-white p-3" key={run.id}><p className="text-xs text-gray-700">Run #{run.id} · {run.generated_count} posts · plan #{run.plan_id}</p><div className="flex gap-2"><Link to={`/planner?plan=${run.plan_id}`} className={`${button} border border-gray-200 text-[#0B1024]`}>Review plan</Link><button className={`${button} bg-[#6C3BFF] text-white`} disabled={busy} onClick={() => runAction(automation, 'approve', run.id)}>Approve & schedule</button><button className={`${button} border border-red-200 text-red-700`} disabled={busy} onClick={() => runAction(automation, 'reject', run.id)}>Reject batch</button></div></div>)}</div>}

      {runs.length > 0 && <div className="border-b border-gray-100 p-4"><h3 className="text-sm font-semibold text-[#0B1024]">Recent executions</h3><div className="mt-2 space-y-2">{runs.map((run) => <div key={run.id} className="flex flex-wrap justify-between gap-x-4 gap-y-1 rounded-lg bg-[#F7F8FC] px-3 py-2 text-xs"><span className="text-[#0B1024]">Run #{run.id} · {run.status} · {run.generated_count} posts · attempt {run.attempts}</span><span className="text-gray-500">Started {dateText(run.started_at)}</span>{run.error && <span className="w-full text-red-700">{run.error}</span>}</div>)}</div></div>}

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
    <div className="mx-auto max-w-6xl space-y-5 pb-8">
      <header>
        <p className="text-sm font-semibold text-[#6C3BFF]">Xelobot Autopilot</p>
        <h1 className="mt-1 text-2xl font-bold text-[#0B1024]">Tell Xelobot what to manage</h1>
        <p className="mt-2 max-w-3xl text-sm text-gray-600">Describe the goal and cadence. Xelobot prepares a strategy, then runs it on a recurring schedule using your connected accounts and existing content services.</p>
      </header>
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.15fr)_minmax(380px,.85fr)]">
        <div className="space-y-3"><div className="rounded-xl border border-[#6C3BFF]/15 bg-white p-3 text-xs text-gray-600">Try: “Manage my Instagram and Facebook content. Publish three times per week, use my brand voice, and focus on product promotions.” Xelobot asks only for missing details. Auto-publishing stays off unless you explicitly enable it at activation.</div><AgentPanel module="autopilot" title="Autopilot Agent" context={context} onActionComplete={refresh} /></div>
        <div className="space-y-3"><h2 className="text-lg font-semibold text-[#0B1024]">Your automations</h2>{error && <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-3 text-sm text-red-700">{error}</div>}{loading && <p className="text-sm text-gray-500">Loading automation status…</p>}{!loading && automations.length === 0 && <div className="rounded-2xl border border-dashed border-gray-300 bg-white p-5 text-sm text-gray-600">No automation drafts yet. Tell the agent what you want Xelobot to manage.</div>}{automations.map((automation) => <AutomationCard key={automation.id} automation={automation} plan={plans[automation.preview_plan_id]} onRefresh={refresh} busy={!!busyKey} runAction={runAction} onActivate={activate} />)}</div>
      </div>
    </div>
  )
}
