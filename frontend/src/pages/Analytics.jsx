import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import PlatformIcon from '../components/PlatformIcon.jsx'
import { formatRelative } from '../lib/datetime'

const METRICS = [
  'views',
  'reach',
  'page_media_view',
  'page_total_media_view_unique',
  'page_post_engagements',
  'page_daily_follows_unique',
  'page_follows',
  'impressions',
  'engagements',
  'likes',
  'comments',
  'shares',
  'clicks',
  'saves',
  'outbound_clicks',
  'followers_count',
]
const LABELS = {
  page_media_view: 'Media Views',
  page_total_media_view_unique: 'Unique Media Viewers',
  page_post_engagements: 'Post Engagements',
  page_daily_follows_unique: 'New Follows',
  page_follows: 'Followers',
  followers_count: 'Followers',
}
const label = (key) => LABELS[key] || key.replaceAll('_', ' ').replace(/\b\w/g, (c) => c.toUpperCase())

export default function Analytics() {
  const [days, setDays] = useState(30)
  const [data, setData] = useState(null)
  const [status, setStatus] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try { const [overview, syncStatus] = await Promise.all([api.analyticsOverview(days, 20), api.analyticsStatus()]); setData(overview); setStatus(syncStatus) }
    catch (e) { setError(e.message || 'Could not load analytics.') }
    finally { setLoading(false) }
  }, [days])
  useEffect(() => { load() }, [load])
  async function sync() { setBusy(true); setError(''); try { await api.syncAnalytics(days, true); await load() } catch (e) { setError(e.message || 'Analytics sync failed.') } finally { setBusy(false) } }
  const metricKeys = [...new Set((data?.accounts || []).flatMap((a) => [...Object.keys(a.totals || {}), ...Object.keys(a.latest || {})]))].filter((key) => METRICS.includes(key))
  const totalMetricKeys = Object.keys(data?.totals || {}).filter((key) => METRICS.includes(key))

  return <div className="space-y-5 pb-6">
    <header className="flex flex-wrap items-end justify-between gap-3"><div><h1 className="text-2xl font-bold">What Xelobot is seeing</h1><p className="mt-1 text-sm text-muted">Metrics are read from your connected platforms and may vary by platform and permission.</p></div><div className="flex gap-2"><select className="input" value={days} onChange={(e) => setDays(Number(e.target.value))}><option value={7}>Last 7 days</option><option value={30}>Last 30 days</option><option value={90}>Last 90 days</option><option value={365}>Last year</option></select><button className="btn btn-primary" onClick={sync} disabled={busy}>{busy ? 'Syncing…' : 'Sync now'}</button></div></header>
    {error && <div role="alert" className="card p-3 text-sm text-rose-700">{error}</div>}
    <div className="card flex flex-wrap items-center justify-between gap-3 p-4 text-sm"><span>{loading ? 'Loading analytics…' : status ? `${status.accounts_with_data} of ${status.connected_accounts} accounts have analytics data.` : 'Analytics status unavailable.'}</span><span className="text-muted">{data?.last_synced_at ? `Updated ${formatRelative(data.last_synced_at)}` : loading ? 'Checking last sync…' : 'No completed sync'}</span></div>
    {totalMetricKeys.length > 0 && <section className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">{totalMetricKeys.map((key) => { const change = data.changes?.[key]; return <div className="card p-4" key={key}><div className="text-2xl font-bold">{Number(data.totals[key]).toLocaleString()}</div><div className="mt-1 text-sm text-muted">{label(key)} · selected period</div><div className="mt-2 text-xs text-muted">{change?.change_percent == null ? 'No comparable prior period data' : `${change.change_percent > 0 ? '+' : ''}${Number(change.change_percent).toFixed(1)}% vs previous ${days} days`}</div></div> })}</section>}
    <section className="card p-5"><h2 className="font-semibold">Historical performance</h2><p className="mt-1 text-sm text-muted">Daily values reported by each platform. Gaps mean the platform did not return a value.</p>
      {loading ? <p className="mt-4 text-sm text-muted">Retrieving platform data…</p> : !data?.accounts?.length ? <p className="mt-4 text-sm text-muted">No connected accounts. <Link className="link-accent" to="/accounts">Connect an account</Link> to check available analytics.</p> : metricKeys.length === 0 ? <p className="mt-4 rounded-xl bg-inset p-4 text-sm text-muted">No metrics were returned for this date range. Check platform permissions or the sync details below.</p> : <div className="mt-5 space-y-5">{data.accounts.map((account) => <div key={account.social_account_id} className="rounded-xl border border-gray-100 p-4"><div className="mb-3 flex items-center gap-2"><PlatformIcon platform={account.platform} /><strong className="text-sm">{account.display_name || account.username || account.platform}</strong><span className="ml-auto text-xs text-muted">{account.last_synced_at ? `Updated ${formatRelative(account.last_synced_at)}` : 'Not synced'}</span></div>{Object.keys(account.totals || {}).length || Object.keys(account.latest || {}).length ? <div className="space-y-3">{[...new Set([...Object.keys(account.totals || {}), ...Object.keys(account.latest || {})])].filter((key) => METRICS.includes(key)).map((key) => <Trend key={key} name={key} daily={account.daily || []} />)}</div> : <div className="text-sm text-muted">{account.last_error || account.unavailable?.map((u) => u.reason).join(' ') || 'The platform has not returned metrics for this account.'}</div>}</div>)}</div>}
    </section>
    <section className="grid gap-5 lg:grid-cols-2"><div className="card p-5"><h2 className="font-semibold">Platform availability</h2><div className="mt-3 space-y-3">{(data?.accounts || []).map((a) => <div key={a.social_account_id} className="rounded-xl bg-inset p-3"><div className="flex items-center gap-2"><PlatformIcon platform={a.platform} /><strong className="text-sm">{a.display_name || a.username || a.platform}</strong><span className="ml-auto text-xs text-muted">{a.source === 'platform_api' ? 'Live platform data' : 'Unavailable'}</span></div>{Object.keys(a.latest || {}).length > 0 && <p className="mt-2 text-xs text-muted">Latest reported: {Object.entries(a.latest).map(([k, v]) => `${label(k)} ${Number(v).toLocaleString()}`).join(' · ')}</p>}{a.unavailable?.length > 0 && <ul className="mt-2 space-y-1 text-xs text-muted">{a.unavailable.map((u, i) => <li key={i}><b>{label(u.metric)}:</b> {u.reason}</li>)}</ul>}{a.last_error && <p className="mt-2 text-xs text-rose-700">{a.last_error}</p>}</div>)}</div></div>
      <div className="card p-5"><h2 className="font-semibold">Top posts by reported engagement</h2><p className="mt-1 text-xs text-muted">Ranking includes only posts with returned engagement metrics.</p>{data?.top_posts?.length ? <PostList posts={data.top_posts} /> : <p className="mt-4 text-sm text-muted">No per-post performance metrics are available yet.</p>}<h3 className="mt-5 font-semibold">Lowest reported engagement</h3>{data?.low_posts?.length ? <PostList posts={data.low_posts} /> : <p className="mt-2 text-sm text-muted">No comparable post metrics yet.</p>}</div></section>
  </div>
}

function PostList({ posts }) {
  return <ul className="mt-3 space-y-3">{posts.map((p) => <li className="rounded-xl bg-inset p-3" key={`${p.post_id}-${p.platform}`}><div className="flex gap-2"><PlatformIcon platform={p.platform} /><p className="text-sm">{p.content_excerpt || `Post ${p.post_id}`}</p></div><div className="mt-2 flex flex-wrap gap-3 text-xs text-muted">{Object.entries(p.metrics).map(([k, v]) => <span key={k}>{label(k)}: {Number(v).toLocaleString()}</span>)}</div></li>)}</ul>
}

function Trend({ name, daily }) {
  const points = daily.map((item) => ({ day: item.day, value: item.metrics?.[name] })).filter((p) => typeof p.value === 'number')
  const max = Math.max(1, ...points.map((p) => p.value))
  return <div><div className="mb-1 flex justify-between text-xs"><span>{label(name)}</span><span>{points.length ? `${points.length} daily readings` : 'No daily readings'}</span></div>{points.length ? <div className="flex h-8 items-end gap-1" role="img" aria-label={`${label(name)} daily trend, ${points.length} readings`}>{points.map((p, i) => <div key={`${p.day}-${i}`} title={`${p.day}: ${p.value.toLocaleString()}`} className="min-w-[2px] flex-1 rounded-t bg-accent" style={{ height: `${Math.max(8, p.value / max * 100)}%` }} />)}</div> : <div className="h-2 rounded bg-gray-100" />}</div>
}
