import { createContext, useContext, useEffect, useState } from 'react'
import { api, getToken, setToken } from '../lib/api'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null)
  const [features, setFeatures] = useState({})
  const [loading, setLoading] = useState(true)

  // Server-side gating is authoritative; this only hides UI the user cannot
  // use. A failure to load the payload leaves everything hidden (fail closed).
  async function loadFeatures() {
    try {
      const data = await api.features()
      setFeatures(data?.features || {})
    } catch {
      setFeatures({})
    }
  }

  // On mount, if we have a token, load the current user and feature access.
  useEffect(() => {
    const t = getToken()
    if (!t) {
      setLoading(false)
      return
    }
    api
      .me()
      .then(async (current) => {
        setUser(current)
        await loadFeatures()
      })
      .catch(() => {
        setToken(null)
        setFeatures({})
      })
      .finally(() => setLoading(false))
  }, [])

  async function login(email, password) {
    const { access_token } = await api.login(email, password)
    setToken(access_token)
    setUser(await api.me())
    await loadFeatures()
  }

  async function register(email, password, fullName) {
    await api.register({ email, password, full_name: fullName || null })
    await login(email, password)
  }

  function logout() {
    setToken(null)
    setUser(null)
    setFeatures({})
  }

  // Merge fields into the current user (e.g. after finishing onboarding), so
  // the UI updates without a full refetch.
  function updateUser(patch) {
    setUser((u) => (u ? { ...u, ...patch } : u))
  }

  return (
    <AuthContext.Provider
      value={{ user, features, loading, login, register, logout, updateUser }}
    >
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth() {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used within AuthProvider')
  return ctx
}
