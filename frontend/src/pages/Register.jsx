import { useState } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'
import { useAuth } from '../context/AuthContext.jsx'
import { useToast } from '../context/ToastContext.jsx'
import Spinner from '../components/Spinner.jsx'
import { AuthShell, PasswordField } from './Login.jsx'

export default function Register() {
  const { user, register } = useAuth()
  const toast = useToast()
  const navigate = useNavigate()
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)

  if (user) return <Navigate to="/dashboard" replace />

  async function submit(e) {
    e.preventDefault()
    if (password.length < 8) {
      toast.error('Password must be at least 8 characters')
      return
    }
    setBusy(true)
    try {
      await register(email, password, fullName)
      toast.success('Account created! Check your email for the verification code.')
      navigate(`/verify-email?email=${encodeURIComponent(email.trim().toLowerCase())}`)
    } catch (err) {
      toast.error(err.message || 'Registration failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthShell title="Create your account" subtitle="Start generating AI posts in minutes">
      <form onSubmit={submit} className="space-y-5">
        <div>
          <label className="label">Full name</label>
          <input className="input" value={fullName} onChange={(e) => setFullName(e.target.value)}
            placeholder="Ada Lovelace" autoComplete="name" />
        </div>
        <div>
          <label className="label">Email</label>
          <input className="input" type="email" required value={email}
            onChange={(e) => setEmail(e.target.value)} placeholder="you@company.com" autoComplete="email" />
        </div>
        <div>
          <label className="label">Password</label>
          <PasswordField value={password} onChange={(e) => setPassword(e.target.value)}
            placeholder="At least 8 characters" autoComplete="new-password" />
          <p className="mt-2 text-xs text-muted">Use at least 8 characters.</p>
        </div>
        <button className="btn btn-primary w-full py-2.5" disabled={busy} aria-busy={busy}>
          {busy && <Spinner />}
          {busy ? 'Creating…' : 'Create account'}
        </button>
      </form>
      <p className="mt-7 text-center text-sm text-muted">
        Already have an account?{' '}
        <Link to="/login" className="font-semibold link-accent">
          Sign in
        </Link>
      </p>
    </AuthShell>
  )
}
