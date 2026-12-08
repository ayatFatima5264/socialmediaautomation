import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import AgentPanel from '../components/agent/AgentPanel.jsx'
import PlatformIcon from '../components/PlatformIcon.jsx'
import StatusBadge from '../components/StatusBadge.jsx'
import { api } from '../lib/api'
import { useToast } from '../context/ToastContext.jsx'
import { formatDateTime, formatRelative } from '../lib/datetime'

const cards = [
  ['scheduled', 'Scheduled'], ['pending_approvals', 'Needs approval'],
  ['failed', 'Failed'], ['connected_accounts', 'Connected accounts'],
]
const metricNames = { impressions: 'Impressions', reach: 'Reach', engagements: 'Engagements', likes: 'Likes', comments: 'Comments', shares: 'Shares', clicks: 'Clicks', views: 'Views' }

export default function Dashboard() {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const toast = useToast()
  const refresh = useCallback(() => api.dashboardOverview().then((value) => { setData(value); setError('') }).catch((e) => setError(e.message || 'Could not load your overview.')), [])
  useEffect(() => { refresh() }, [refresh])
  const stats = data?.stats || {}
  const metrics = data?.analytics?.totals || {}

  return <div className="space-y-6 pb-6">
    <header className="flex flex-wrap items-end justify-between gap-3">
      <div><p className="text-xs font-semibold uppercase tracking-[0.14em] text-accent">Your workspace</p><h1 className="mt-1 text-2xl font-bold">Tell Xelobot what you need</h1><p className="mt-1 text-sm text-muted">Your AI employee keeps content, accounts and performance in view.</p></div>
      <Link to="/agent" className="btn btn-primary">Ask Xelobot</Link>
    </header>
    {error && <div className="card p-4 text-sm text-rose-700">{error} <button className="ml-2 underline" onClick={refresh}>Retry</button></div>}
    <section className="grid grid-cols-2 gap-3 lg:grid-cols-4" aria-label="Content overview">
      {cards.map(([key, label]) => <div key={key} className="card p-4"><div className="text-2xl font-bold">{data ? stats[key] ?? 0 : '—'}</div><div className="mt-1 text-sm text-muted">{label}</div></div>)}
    </section>
    <div className="grid gap-5 xl:grid-cols-[1.2fr_.8fr]">
      <section className="card p-5"><div className="flex items-start justify-between"><div><h2 className="font-semibold">Needs your attention</h2><p className="mt-1 text-sm text-muted">Only items tied to your actual account activity.</p></div><Link to="/history" className="text-sm link-accent">Post history</Link></div>
        {!data ? <p className="py-6 text-sm text-muted">Loading your overview…</p> : <div className="mt-4 space-y-3">
          {(data.reminders || []).map((item, i) => <Link key={`${item.kind}-${i}`} to={item.href} className="block rounded-xl border border-amber-200 bg-amber-50/60 p-3 text-sm text-body">{item.text}</Link>)}
          {(data.attention_posts || []).map((post) => <div key={post.id} className="flex items-center gap-3 rounded-xl border border-gray-100 p-3"><PlatformIcon platform={post.platform} /><div className="min-w-0 flex-1"><p className="truncate text-sm">{post.excerpt}</p>{post.error && <p className="mt-1 truncate text-xs text-rose-600">{post.error}</p>}</div><StatusBadge status={post.status === 'failed' ? 'failed' : post.approval_status || post.status} /></div>)}
          {!data.reminders?.length && !data.attention_posts?.length && <p className="rounded-xl bg-emerald-50 p-3 text-sm text-emerald-800">Nothing needs attention right now.</p>}
          <h3 className="pt-2 text-sm font-semibold">Suggested next steps</h3>{(data.next_steps || []).map((step, i) => <Link key={i} to={step.href} className="flex gap-2 rounded-lg p-2 text-sm hover:bg-inset"><span className="text-accent">→</span>{step.text}</Link>)}
        </div>}
      </section>
      <section className="card p-5"><div className="flex items-start justify-between"><div><h2 className="font-semibold">Performance</h2><p className="mt-1 text-sm text-muted">Platform data for the last 30 days.</p></div><Link to="/analytics" className="text-sm link-accent">Analytics</Link></div>
        {!data ? <p className="py-6 text-sm text-muted">Loading…</p> : Object.keys(metrics).length ? <div className="mt-4 grid grid-cols-2 gap-3">{Object.entries(metrics).filter(([key]) => metricNames[key]).map(([key, value]) => <div key={key} className="rounded-xl bg-inset p-3"><div className="text-xl font-bold">{Number(value).toLocaleString()}</div><div className="text-xs text-muted">{metricNames[key]}</div></div>)}</div> : <div className="mt-4 rounded-xl bg-inset p-4 text-sm text-muted">No performance metrics have been returned by your connected platforms yet. Open Analytics to see platform availability and sync status.</div>}
        <p className="mt-3 text-xs text-muted">{data?.analytics?.last_synced_at ? `Last updated ${formatRelative(data.analytics.last_synced_at)}` : 'No analytics sync has completed yet.'}</p>
      </section>
    </div>
    <div className="grid gap-5 lg:grid-cols-2">
      <section className="card p-5"><div className="mb-3 flex justify-between"><h2 className="font-semibold">Upcoming posts</h2><Link to="/scheduler" className="text-sm link-accent">Calendar</Link></div>{!data ? <p className="text-sm text-muted">Loading…</p> : data.upcoming.length ? <ul className="divide-y divide-gray-100">{data.upcoming.map((p) => <li key={p.id} className="flex items-center gap-3 py-3"><PlatformIcon platform={p.platform} /><span className="min-w-0 flex-1 truncate text-sm">{p.excerpt}</span><time className="shrink-0 text-xs text-muted">{formatDateTime(p.scheduled_time)}</time></li>)}</ul> : <div className="rounded-xl bg-inset p-4 text-sm text-muted">No posts are scheduled. Add a post to your calendar when you’re ready.</div>}</section>
      <section className="card p-5"><div className="mb-3 flex justify-between"><h2 className="font-semibold">Social accounts</h2><Link to="/accounts" className="text-sm link-accent">Manage accounts</Link></div>{!data ? <p className="text-sm text-muted">Loading…</p> : data.accounts.length ? <ul className="space-y-2">{data.accounts.map((a) => <li key={a.id} className="flex items-center gap-3 rounded-xl bg-inset p-3"><PlatformIcon platform={a.platform} /><span className="flex-1 text-sm">{a.name}</span><span className={`text-xs ${a.status === 'connected' ? 'text-emerald-700' : 'text-amber-700'}`}>{a.status.replaceAll('_', ' ')}</span></li>)}</ul> : <div className="rounded-xl bg-inset p-4 text-sm text-muted">No accounts connected yet. Connect one to publish and retrieve available analytics.</div>}</section>
    </div>
    <section><div className="mb-3 flex items-center justify-between"><div><h2 className="font-semibold">Ask your AI employee</h2><p className="text-sm text-muted">Get context-aware answers, content ideas and action previews.</p></div><Link to="/agent" className="text-sm link-accent">Open full agent</Link></div><AgentPanel module="general" title="Xelobot Agent" context={{ source: 'dashboard' }} onActionComplete={(result) => { refresh(); if (result.action?.status === 'completed') toast.success('Agent action completed.') }} /></section>
    <section className="card p-5"><div className="mb-3 flex justify-between"><h2 className="font-semibold">Recently published</h2><Link to="/history" className="text-sm link-accent">View history</Link></div>{data?.recent_published?.length ? <ul className="space-y-2">{data.recent_published.slice(0, 4).map((p) => <li key={p.id} className="flex items-center gap-3 text-sm"><PlatformIcon platform={p.platform} /><span className="flex-1 truncate">{p.excerpt}</span><StatusBadge status={p.status} />{p.published_time && <span className="text-xs text-muted">{formatRelative(p.published_time)}</span>}</li>)}</ul> : <p className="text-sm text-muted">Published posts will appear here.</p>}</section>
  </div>
}
