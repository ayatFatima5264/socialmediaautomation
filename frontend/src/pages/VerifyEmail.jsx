import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { api } from '../lib/api'
import { useToast } from '../context/ToastContext.jsx'
import Spinner from '../components/Spinner.jsx'
import { AuthShell } from './Login.jsx'

const EMPTY_CODE = ['', '', '', '', '', '']

export default function VerifyEmail() {
  const [params, setSearchParams] = useSearchParams()
  const emailFromUrl = params.get('email') || ''
  const [email, setEmail] = useState(emailFromUrl)
  const [digits, setDigits] = useState(EMPTY_CODE)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [countdown, setCountdown] = useState(0)
  const [changing, setChanging] = useState(false)
  const [newEmail, setNewEmail] = useState('')
  const [password, setPassword] = useState('')
  const inputs = useRef([])
  const toast = useToast()
  const navigate = useNavigate()

  useEffect(() => {
    setEmail(emailFromUrl)
  }, [emailFromUrl])

  useEffect(() => {
    if (!countdown) return undefined
    const timer = setTimeout(() => setCountdown((value) => value - 1), 1000)
    return () => clearTimeout(timer)
  }, [countdown])

  const code = digits.join('')

  function setDigit(index, value) {
    const digit = value.replace(/\D/g, '').slice(-1)
    setDigits((previous) => {
      const next = [...previous]
      next[index] = digit
      return next
    })
    if (digit && index < 5) inputs.current[index + 1]?.focus()
  }

  function handlePaste(event) {
    const pasted = event.clipboardData.getData('text').replace(/\D/g, '').slice(0, 6)
    if (!pasted) return
    event.preventDefault()
    const next = [...EMPTY_CODE]
    for (let index = 0; index < pasted.length; index += 1) next[index] = pasted[index]
    setDigits(next)
    inputs.current[Math.min(pasted.length, 5)]?.focus()
  }

  function handleKeyDown(index, event) {
    if (event.key === 'Backspace' && !digits[index] && index > 0) {
      inputs.current[index - 1]?.focus()
    }
  }

  async function verify(event) {
    event.preventDefault()
    setError('')
    setNotice('')
    if (code.length !== 6) {
      setError('Enter the complete 6-digit code.')
      return
    }
    setBusy(true)
    try {
      await api.verifyEmail({ email, otp: code })
      toast.success('Email verified. Sign in to continue.')
      navigate('/login')
    } catch (err) {
      setError(err.message || 'We could not verify that code.')
    } finally {
      setBusy(false)
    }
  }

  async function resend() {
    if (countdown || !email) return
    setError('')
    setNotice('')
    setBusy(true)
    try {
      await api.resendVerification(email)
      setDigits(EMPTY_CODE)
      setCountdown(60)
      setNotice('A new code has been sent. It expires in 10 minutes.')
      toast.success('Verification code resent.')
    } catch (err) {
      setError(err.message || 'We could not resend the code.')
    } finally {
      setBusy(false)
    }
  }

  async function changeEmail(event) {
    event.preventDefault()
    setError('')
    setNotice('')
    setBusy(true)
    try {
      await api.changeVerificationEmail({
        current_email: email,
        new_email: newEmail,
        password,
      })
      const updated = newEmail.trim().toLowerCase()
      setSearchParams({ email: updated })
      setEmail(updated)
      setNewEmail('')
      setPassword('')
      setChanging(false)
      setDigits(EMPTY_CODE)
      setCountdown(60)
      setNotice('Code sent to the new email address. It expires in 10 minutes.')
      toast.success('Verification email address updated.')
    } catch (err) {
      setError(err.message || 'We could not change the verification email.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthShell
      title="Verify your email"
      subtitle="Enter the 6-digit code we sent to activate your Xelobot account"
    >
      {!email ? (
        <div className="space-y-4">
          <p className="text-sm leading-relaxed text-muted">
            Enter the email address you used to sign up and we will send a new code.
          </p>
          <input
            className="input"
            type="email"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            placeholder="you@company.com"
            autoComplete="email"
          />
          {error && <p className="text-sm font-medium text-rose-600">{error}</p>}
          <button className="btn btn-primary w-full py-2.5" disabled={busy || !email} onClick={resend}>
            {busy && <Spinner />}
            {busy ? 'Sending…' : 'Send verification code'}
          </button>
        </div>
      ) : (
        <>
          <div className="mb-6 rounded-2xl border border-accent-line bg-accent-soft/60 px-4 py-3">
            <p className="text-xs font-semibold uppercase tracking-wide text-accent">Code sent to</p>
            <p className="mt-1 break-all text-sm font-semibold text-body">{email}</p>
          </div>

          <form onSubmit={verify}>
            <label className="label">Verification code</label>
            <div className="mt-2 flex items-center justify-between gap-2 sm:gap-3" onPaste={handlePaste}>
              {digits.map((digit, index) => (
                <input
                  key={index}
                  ref={(element) => { inputs.current[index] = element }}
                  className="h-14 w-full min-w-0 rounded-xl border border-line bg-surface text-center text-xl font-bold text-body outline-none transition focus:border-accent focus:ring-2 focus:ring-accent/20 sm:h-16 sm:text-2xl"
                  inputMode="numeric"
                  autoComplete={index === 0 ? 'one-time-code' : 'off'}
                  maxLength={1}
                  value={digit}
                  onChange={(event) => setDigit(index, event.target.value)}
                  onKeyDown={(event) => handleKeyDown(index, event)}
                  aria-label={`Digit ${index + 1}`}
                />
              ))}
            </div>
            <p className="mt-2 text-xs text-muted">The code expires 10 minutes after it is sent.</p>

            {error && <p className="mt-4 text-sm font-medium text-rose-600">{error}</p>}
            {notice && <p className="mt-4 text-sm font-medium text-emerald-600">{notice}</p>}

            <button className="btn btn-primary mt-6 w-full py-2.5" disabled={busy} aria-busy={busy}>
              {busy && <Spinner />}
              {busy ? 'Verifying…' : 'Verify Email'}
            </button>
          </form>

          <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
            <button
              type="button"
              className="text-sm font-semibold link-accent disabled:cursor-not-allowed disabled:opacity-50"
              onClick={resend}
              disabled={busy || countdown > 0}
            >
              {countdown > 0 ? `Resend Code in ${countdown}s` : 'Resend Code'}
            </button>
            <button
              type="button"
              className="text-sm font-semibold link-accent"
              onClick={() => {
                setChanging((value) => !value)
                setError('')
                setNotice('')
              }}
            >
              Change Email
            </button>
          </div>

          {changing && (
            <form onSubmit={changeEmail} className="mt-5 space-y-3 rounded-2xl border border-line bg-inset p-4">
              <label className="label">New email address</label>
              <input
                className="input"
                type="email"
                required
                value={newEmail}
                onChange={(event) => setNewEmail(event.target.value)}
                placeholder="new@company.com"
                autoComplete="email"
              />
              <label className="label">Current password</label>
              <input
                className="input"
                type="password"
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                placeholder="Confirm it is your account"
                autoComplete="current-password"
              />
              <button className="btn btn-secondary w-full py-2.5" disabled={busy || !newEmail || !password}>
                {busy ? 'Updating…' : 'Send code to new email'}
              </button>
            </form>
          )}
        </>
      )}

      <p className="mt-7 text-center text-sm text-muted">
        Already verified?{' '}
        <Link to="/login" className="font-semibold link-accent">
          Sign in
        </Link>
      </p>
    </AuthShell>
  )
}
