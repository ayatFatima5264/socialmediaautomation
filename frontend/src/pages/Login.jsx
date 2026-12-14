import { useState } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'
import { useAuth } from '../context/AuthContext.jsx'
import { useToast } from '../context/ToastContext.jsx'
import Logo from '../components/Logo.jsx'
import Seo from '../components/Seo.jsx'
import Spinner from '../components/Spinner.jsx'

export default function Login() {
  const { user, login } = useAuth()
  const toast = useToast()
  const navigate = useNavigate()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)

  if (user) return <Navigate to="/dashboard" replace />

  async function submit(e) {
    e.preventDefault()
    setBusy(true)
    try {
      await login(email, password)
      toast.success('Welcome back!')
      navigate('/dashboard')
    } catch (err) {
      toast.error(err.message || 'Login failed')
    } finally {
      setBusy(false)
    }
  }

  return <AuthShell title="Welcome back" subtitle="Sign in to your Xelobot workspace">
    <form onSubmit={submit} className="space-y-5">
      <div>
        <label className="label">Email</label>
        <input className="input" type="email" required value={email}
          onChange={(e) => setEmail(e.target.value)} placeholder="you@company.com" autoComplete="email" />
      </div>
      <div>
        <div className="mb-1.5 flex items-center justify-between gap-3">
          <label className="label mb-0">Password</label>
          <Link to="/forgot-password" className="text-xs font-semibold link-accent">
            Forgot password?
          </Link>
        </div>
        <PasswordField value={password} onChange={(e) => setPassword(e.target.value)}
          placeholder="••••••••" autoComplete="current-password" />
      </div>
      <button className="btn btn-primary w-full py-2.5" disabled={busy} aria-busy={busy}>
        {busy && <Spinner />}
        {busy ? 'Signing in…' : 'Sign in'}
      </button>
    </form>
    <p className="mt-7 text-center text-sm text-muted">
      No account?{' '}
      <Link to="/register" className="font-semibold link-accent">
        Create one
      </Link>
    </p>
  </AuthShell>
}

// Password input with a show/hide eye toggle. Shared by Login and Register.
export function PasswordField({ value, onChange, placeholder, autoComplete = 'current-password', required = true }) {
  const [show, setShow] = useState(false)
  return (
    <div className="relative">
      <input
        className="input pr-11"
        type={show ? 'text' : 'password'}
        required={required}
        value={value}
        onChange={onChange}
        placeholder={placeholder}
        autoComplete={autoComplete}
      />
      <button
        type="button"
        onClick={() => setShow((s) => !s)}
        className="absolute inset-y-0 right-0 grid w-11 place-items-center text-muted transition hover:text-body"
        aria-label={show ? 'Hide password' : 'Show password'}
        title={show ? 'Hide password' : 'Show password'}
        tabIndex={-1}
      >
        {show ? (
          <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 10 8 10 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24" />
            <path d="M1 1l22 22" />
            <path d="M6.61 6.61A18.5 18.5 0 0 0 2 12s3 8 10 8a9.12 9.12 0 0 0 5.39-1.61" />
          </svg>
        ) : (
          <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M1 12s3-8 11-8 11 8 11 8-3 8-11 8-11-8-11-8z" />
            <circle cx="12" cy="12" r="3" />
          </svg>
        )}
      </button>
    </div>
  )
}

const AUTH_POINTS = [
  'Plan, write, design and schedule in one workspace',
  'Your brand voice and visuals stay consistent',
  'Review every post before it goes live',
]

export function AuthShell({ title, subtitle, children, eyebrow = 'AI social media workspace' }) {
  return (
    <div className="relative min-h-screen overflow-hidden bg-[#F6F7FC]">
      <Seo />

      <div
        aria-hidden
        className="pointer-events-none absolute inset-0"
        style={{
          backgroundImage:
            'radial-gradient(48rem 32rem at 8% 8%, rgba(108,59,255,0.18), transparent 62%), radial-gradient(40rem 30rem at 88% 18%, rgba(37,131,255,0.16), transparent 62%), radial-gradient(30rem 24rem at 60% 88%, rgba(181,160,255,0.18), transparent 66%)',
        }}
      />
      <div aria-hidden className="pointer-events-none absolute -left-20 top-24 h-56 w-56 rounded-full border border-accent/10 bg-white/30 blur-[1px]" />
      <div aria-hidden className="pointer-events-none absolute right-[6%] top-[12%] h-28 w-28 rounded-full bg-blue/10 blur-2xl" />
      <div aria-hidden className="pointer-events-none absolute bottom-[10%] left-[42%] h-40 w-40 rounded-full bg-accent/10 blur-3xl" />

      <div className="relative mx-auto grid min-h-screen w-full max-w-7xl grid-cols-1 lg:grid-cols-[minmax(0,1.05fr)_minmax(0,0.95fr)]">
        <section className="flex flex-col justify-center px-5 py-8 sm:px-8 lg:px-12 lg:py-12 xl:px-16">
          <Link to="/" className="inline-flex w-fit items-center" aria-label="Xelobot home">
            <Logo size={38} />
          </Link>

          <div className="mt-8 max-w-xl lg:mt-12">
            <span className="inline-flex items-center gap-2 rounded-full border border-accent-line bg-white/70 px-3 py-1 text-xs font-semibold text-accent shadow-sm backdrop-blur">
              <span className="h-1.5 w-1.5 rounded-full gradient-brand" />
              {eyebrow}
            </span>
            <h2 className="mt-5 text-balance text-3xl font-bold leading-tight tracking-tight text-body sm:text-4xl xl:text-[3.2rem] xl:leading-[1.06]">
              Your Social Media,{' '}
              <span className="gradient-text">Powered by AI</span>
            </h2>
            <p className="mt-5 max-w-lg text-base leading-relaxed text-muted sm:text-lg">
              Xelobot plans, writes, designs and schedules content across your channels - so you can review and publish with confidence.
            </p>

            <ul className="mt-7 space-y-3">
              {AUTH_POINTS.map((point) => (
                <li key={point} className="flex items-start gap-3 text-sm text-body sm:text-[15px]">
                  <span className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full bg-accent-soft text-accent">
                    <svg viewBox="0 0 20 20" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M4 10.5 8 14l8-8" />
                    </svg>
                  </span>
                  <span>{point}</span>
                </li>
              ))}
            </ul>
          </div>

          <div className="relative mt-10 hidden max-w-2xl lg:block">
            <div aria-hidden className="absolute -inset-4 rounded-[2rem] bg-gradient-to-br from-accent/10 via-white/0 to-blue/10 blur-2xl" />
            <div className="relative overflow-hidden rounded-2xl border border-white/80 bg-white/75 p-3 shadow-[0_28px_70px_-34px_rgba(11,16,36,0.45)] backdrop-blur">
              <div className="overflow-hidden rounded-xl border border-line bg-surface">
                <div className="flex items-center gap-2 border-b border-line bg-inset px-4 py-3">
                  <span className="flex gap-1.5">
                    <span className="h-2.5 w-2.5 rounded-full bg-rose-200" />
                    <span className="h-2.5 w-2.5 rounded-full bg-amber-200" />
                    <span className="h-2.5 w-2.5 rounded-full bg-emerald-200" />
                  </span>
                  <span className="ml-2 rounded-md bg-white px-2 py-0.5 text-[11px] font-medium text-muted">
                    Xelobot dashboard
                  </span>
                </div>
                <img
                  src="/product/dashboard.webp"
                  alt="Xelobot dashboard preview showing scheduled posts, analytics and content planning"
                  width={1600}
                  height={621}
                  className="block h-auto w-full max-w-full"
                  loading="eager"
                  decoding="async"
                />
              </div>
            </div>

            <div className="absolute -right-3 top-10 hidden rounded-xl border border-line bg-white/90 px-4 py-3 shadow-lg backdrop-blur xl:flex xl:items-center xl:gap-3">
              <span className="grid h-9 w-9 place-items-center rounded-lg bg-accent-soft text-accent">
                <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M12 2v4" /><path d="m6.3 6.3 2.8 2.8" /><path d="M2 12h4" /><path d="m6.3 17.7 2.8-2.8" /><path d="M12 22v-4" /><path d="m17.7 17.7-2.8-2.8" /><path d="M22 12h-4" /><path d="m17.7 6.3-2.8 2.8" />
                </svg>
              </span>
              <div>
                <div className="text-xs font-semibold text-body">AI agent working</div>
                <div className="text-[11px] text-muted">Drafts ready for review</div>
              </div>
            </div>
          </div>
        </section>

        <section className="flex items-start justify-center px-5 pb-10 pt-2 sm:px-8 lg:items-center lg:px-10 lg:py-12">
          <div className="w-full max-w-md">
            <div className="rounded-3xl border border-white/80 bg-white/90 p-6 shadow-[0_24px_70px_-32px_rgba(11,16,36,0.35)] backdrop-blur sm:p-8">
              <div className="mb-6 flex items-center justify-between gap-4">
                <div className="h-1 w-12 rounded-full gradient-brand" />
                <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">Xelobot</span>
              </div>
              <h1 className="text-2xl font-bold tracking-tight text-body sm:text-[2rem]">{title}</h1>
              <p className="mb-7 mt-2 text-sm leading-relaxed text-muted sm:text-[15px]">{subtitle}</p>
              {children}
            </div>
            <p className="mt-6 text-center text-xs text-muted">
              © 2026 Xelobot. All rights reserved.
            </p>
          </div>
        </section>
      </div>
    </div>
  )
}
