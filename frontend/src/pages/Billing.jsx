import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'
import { useToast } from '../context/ToastContext.jsx'

export default function Billing() {
  const [plans, setPlans] = useState(null)
  const [subscription, setSubscription] = useState(null)
  const [usage, setUsage] = useState(null)
  const [events, setEvents] = useState([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const toast = useToast()
  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    const result = await Promise.allSettled([api.billingPlans(), api.billingSubscription(), api.billingUsage(), api.billingEvents()])
    if (result[0].status === 'fulfilled') setPlans(result[0].value)
    if (result[1].status === 'fulfilled') setSubscription(result[1].value)
    if (result[2].status === 'fulfilled') setUsage(result[2].value)
    if (result[3].status === 'fulfilled') setEvents(result[3].value)
    const failed = result.find((r) => r.status === 'rejected')
    if (failed) setError(failed.reason?.message || 'Some billing details could not be loaded.')
    setLoading(false)
  }, [])
  useEffect(() => { load() }, [load])
  async function checkout(planId) { setBusy(true); setError(''); try { const result = await api.billingCheckout(planId); window.location.assign(result.url) } catch (e) { setError(e.message || 'Checkout could not be started.') } finally { setBusy(false) } }
  async function portal() { setBusy(true); setError(''); try { const result = await api.billingPortal(); window.location.assign(result.url) } catch (e) { setError(e.message || 'Billing portal is unavailable.') } finally { setBusy(false) } }
  async function cancel(resume) { setBusy(true); setError(''); try { await api.cancelBilling(resume); await load(); toast.success(resume ? 'Subscription renewal restored.' : 'Subscription will cancel at the end of this period.') } catch (e) { setError(e.message || 'Subscription update failed.') } finally { setBusy(false) } }
  const formatMoney = (amount, currency) => amount == null ? 'Not configured' : new Intl.NumberFormat(undefined, { style: 'currency', currency: currency || 'USD' }).format(amount)

  return <div className="space-y-5 pb-6"><header><h1 className="text-2xl font-bold">Billing & usage</h1><p className="mt-1 text-sm text-muted">Plan, AI usage and payment events for your workspace.</p></header>
    {error && <div role="alert" className="card p-3 text-sm text-rose-700">{error}</div>}
    <section className="grid gap-4 lg:grid-cols-2"><div className="card p-5"><h2 className="font-semibold">Current plan</h2>{subscription ? <><p className="mt-3 text-xl font-bold">{subscription.plan?.name || 'No active plan'}</p><p className="mt-1 text-sm text-muted">Status: {subscription.status}{subscription.plan?.price != null && ` · ${formatMoney(subscription.plan.price, subscription.plan.currency)}/${subscription.plan.interval}`}</p>{subscription.current_period_end && <p className="mt-1 text-sm text-muted">Current period ends {new Date(subscription.current_period_end).toLocaleDateString()}</p>}{subscription.cancel_at_period_end && <p className="mt-2 text-sm text-amber-700">Cancellation is scheduled at period end.</p>}{subscription.provider_customer_id && <div className="mt-4 flex flex-wrap gap-2"><button className="btn btn-secondary" onClick={portal} disabled={busy}>Manage subscription and payment</button><button className="btn btn-secondary" onClick={() => cancel(subscription.cancel_at_period_end)} disabled={busy}>{subscription.cancel_at_period_end ? 'Resume renewal' : 'Cancel at period end'}</button></div>}</> : <p className="mt-3 text-sm text-muted">{loading ? 'Loading plan…' : 'Plan details are unavailable.'}</p>}</div>
      <div className="card p-5"><div className="flex items-center justify-between"><div><h2 className="font-semibold">AI usage</h2><p className="mt-1 text-sm text-muted">{usage?.period || 'Current period'}</p></div><span className="text-sm font-semibold">{usage ? `${usage.total_committed} completed operations` : '—'}</span></div>{usage?.items?.length ? <div className="mt-4 space-y-3">{usage.items.map((item) => <div key={item.operation} className="rounded-xl bg-inset p-3"><div className="flex justify-between gap-2 text-sm"><strong>{item.operation.replaceAll('_', ' ')}</strong><span>{item.committed} used{item.limit != null ? ` / ${item.limit}` : ''}</span></div><div className="mt-1 flex justify-between text-xs text-muted"><span>{item.remaining == null ? (item.limit == null ? 'Limit not configured' : 'Unlimited') : `${item.remaining} remaining`} · {item.priced ? 'priced' : 'cost not configured'}</span><span>{formatMoney(item.cost, usage.currency)}</span></div>{item.remaining === 0 && <a href="#plans" className="mt-2 inline-block text-xs font-semibold text-accent">Review upgrade options</a>}</div>)}</div> : <p className="mt-4 rounded-xl bg-inset p-3 text-sm text-muted">{loading ? 'Loading usage records…' : 'No completed AI usage has been recorded in this period. Operation costs and credit limits remain unset when business configuration is absent.'}</p>}</div></section>
    <section id="plans" className="card p-5"><h2 className="font-semibold">Available plans</h2>{plans ? !plans.configured ? <p className="mt-3 rounded-xl bg-inset p-4 text-sm text-muted">Plans and prices have not been configured for this deployment. No pricing is assumed. Configure plans before enabling checkout.</p> : <div className="mt-4 grid gap-3 md:grid-cols-2 xl:grid-cols-3">{plans.plans.map((plan) => <div className="rounded-xl border border-gray-200 p-4" key={plan.id}><h3 className="font-semibold">{plan.name}</h3><p className="mt-2 text-xl font-bold">{formatMoney(plan.price, plan.currency)} <span className="text-sm font-normal text-muted">/ {plan.interval}</span></p><div className="mt-3 space-y-1 text-xs text-muted">{Object.entries(plan.limits || {}).map(([key, value]) => <p key={key}>{key.replaceAll('_', ' ')}: {value < 0 ? 'unlimited' : value}</p>)}</div><button className="btn btn-primary mt-4 w-full" disabled={busy || (!plan.checkout_available && !subscription?.provider_customer_id)} onClick={() => subscription?.provider_customer_id ? portal() : checkout(plan.id)}>{subscription?.provider_customer_id ? (plan.id === subscription.plan?.id ? 'Manage current plan' : 'Change plan in portal') : plan.checkout_available ? 'Choose plan' : 'Checkout unavailable'}</button></div>)}</div> : <p className="mt-3 text-sm text-muted">{loading ? 'Loading available plans…' : 'Plan configuration is unavailable.'}</p>}</section>
    <section className="card p-5"><h2 className="font-semibold">Billing events</h2>{events.length ? <div className="mt-3 overflow-x-auto"><table className="w-full text-left text-sm"><thead className="text-xs text-muted"><tr><th className="py-2">Event</th><th>Status</th><th>Received</th></tr></thead><tbody>{events.map((event) => <tr className="border-t border-gray-100" key={event.id}><td className="py-2">{event.event_type}{event.error && <p className="text-xs text-rose-600">{event.error}</p>}</td><td>{event.status}</td><td>{new Date(event.received_at).toLocaleString()}</td></tr>)}</tbody></table></div> : <p className="mt-3 text-sm text-muted">No billing events recorded.</p>}</section>
  </div>
}
