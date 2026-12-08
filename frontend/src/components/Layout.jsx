import { useEffect, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../context/AuthContext.jsx'
import { VIDEO_NAV } from '../lib/video/tools.js'
import Logo from './Logo.jsx'
import Seo from './Seo.jsx'

const NAV = [
  { to: '/dashboard', label: 'Dashboard', icon: '◧', end: true },
  { to: '/analytics', label: 'Analytics', icon: '▥' },
  { to: '/billing', label: 'Billing & usage', icon: '$' },

  { to: '/agent', label: 'Xelobot Agent', icon: '✦' },
  { to: '/autopilot', label: 'Autopilot', icon: '↻' },
  { to: '/planner', label: 'Planner Agent', icon: '🗓️' },
  { to: '/generate', label: 'Generator Agent', icon: '✦' },
  // No `end`: the item stays active on /ads/product-ads and every other page
  // inside the module, which is what makes it read as a section.
  { to: '/ads', label: 'Ads Agent', icon: '◈' },
  // Video Studio owns nine destinations, which is too many to sit flat in a
  // sidebar beside eight other top-level items. `children` makes it a section
  // that expands, and it expands automatically whenever the current route is
  // inside it — so arriving from a link never leaves the nav looking collapsed
  // while the page it points at is open.
  { to: '/video', label: 'Video Agent', icon: '▶', children: VIDEO_NAV },
  { to: '/create', label: 'Create Post', icon: '✍' },
  { to: '/scheduler', label: 'Scheduler', icon: '◷' },
  { to: '/history', label: 'Post History', icon: '≡' },
  { to: '/accounts', label: 'Social Accounts', icon: '⬡' },
  { to: '/settings', label: 'Settings', icon: '⚙' },
]

// Keep server-gated sections out of the sidebar. The backend is authoritative;
// this only avoids showing links that would 503 or redirect.
const FEATURE_BY_PATH = {
  '/analytics': 'analytics',
  '/billing': 'billing',
  '/agent': 'agent',
  '/autopilot': 'autopilot',
  '/planner': 'planner',
  '/generate': 'generator',
  '/ads': 'ads',
  '/video': 'video_ai',
}

function Brand() {
  // The supplied logo is a wide lockup that includes the Xelobot wordmark, so
  // it is shown on its own rather than beside a second copy of the name. The
  // white chip keeps the dark navy logo legible on the navy sidebar.
  return (
    <Link to="/dashboard" className="flex items-center px-2">
      <span className="brand-chip inline-flex items-center rounded-xl px-3 py-2 shadow-sm ring-1 ring-white/10">
        <Logo size={26} className="shrink-0" />
      </span>
    </Link>
  )
}

// A top-level item that owns a sub-nav. The section is expanded whenever the
// current route is inside it, and the user can also toggle it by hand — so
// their choice holds while they work inside the section, and navigating in
// from elsewhere still reveals where they landed.
function NavSection({ item, onNavigate }) {
  const location = useLocation()
  const inSection =
    location.pathname === item.to || location.pathname.startsWith(`${item.to}/`)
  const [open, setOpen] = useState(inSection)

  useEffect(() => {
    if (inSection) setOpen(true)
  }, [inSection])

  return (
    <div>
      <div className={`nav-link gap-0 pr-1 ${inSection ? 'nav-link-active' : ''}`}>
        <NavLink
          to={item.to}
          onClick={onNavigate}
          className="flex min-w-0 flex-1 items-center gap-3 text-inherit"
        >
          <span className="w-5 shrink-0 text-center text-base">{item.icon}</span>
          <span className="truncate">{item.label}</span>
        </NavLink>
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          aria-label={`${open ? 'Collapse' : 'Expand'} ${item.label}`}
          className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-xs transition-transform hover:bg-accent-soft"
          style={{ transform: open ? 'rotate(90deg)' : 'none' }}
        >
          ›
        </button>
      </div>

      {open && (
        // The rail is what says "these belong to the item above" without
        // indenting so far that the labels lose their left edge.
        <div className="mt-1 ml-[1.65rem] flex flex-col gap-0.5 border-l border-white/10 pl-2">
          {item.children.map((child) => (
            <NavLink
              key={child.to}
              to={child.to}
              end={child.end}
              onClick={onNavigate}
              className={({ isActive }) =>
                `rounded-lg px-3 py-1.5 text-[13px] font-medium transition-colors ${
                  isActive
                    ? 'bg-accent-soft text-white'
                    : 'text-white/55 hover:bg-white/10 hover:text-white'
                }`
              }
            >
              {child.label}
            </NavLink>
          ))}
        </div>
      )}
    </div>
  )
}

function NavItems({ onNavigate }) {
  const { features } = useAuth()
  const visible = NAV.filter((item) => {
    const feature = FEATURE_BY_PATH[item.to]
    return !feature || Boolean(features?.[feature])
  })
  return (
    <nav className="flex flex-col gap-1">
      {visible.map((item) =>
        item.children ? (
          <NavSection key={item.to} item={item} onNavigate={onNavigate} />
        ) : (
          <NavLink
            key={item.to}
            to={item.to}
            end={item.end}
            onClick={onNavigate}
            className={({ isActive }) => `nav-link ${isActive ? 'nav-link-active' : ''}`}
          >
            <span className="w-5 shrink-0 text-center text-base">{item.icon}</span>
            <span className="truncate">{item.label}</span>
          </NavLink>
        ),
      )}
    </nav>
  )
}

export default function Layout() {
  const { user, features, logout } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [menuOpen, setMenuOpen] = useState(false)
  const [drawerOpen, setDrawerOpen] = useState(false)

  // Close the mobile drawer whenever the route changes.
  useEffect(() => {
    setDrawerOpen(false)
  }, [location.pathname])

  // The app shell owns the viewport: <main> is the only scroll area, and the
  // document must not scroll behind it (see .app-viewport-locked in index.css).
  // Applied here rather than in the stylesheet because it has to end when the
  // user leaves the app for the marketing site, which is a long scrolling page.
  useEffect(() => {
    const root = document.documentElement
    root.classList.add('app-viewport-locked')
    return () => root.classList.remove('app-viewport-locked')
  }, [])

  const initials = (user?.full_name || user?.email || '?').slice(0, 1).toUpperCase()

  return (
    // h-full, not h-screen. `100vh` can resolve taller than the real viewport
    // (browser UI, zoom, a window resized after load), and when it does the
    // shell overflows <body> — the document grows a SECOND scrollbar beside
    // <main>'s, and scrolling it drags the whole shell up so the topbar and the
    // first nav items disappear. index.css already gives html, body and #root
    // height:100%, so 100% here is the actual viewport and cannot drift from it.
    <div className="app-bg flex h-full overflow-hidden">
      {/* Titles every route rendered inside this shell. Without it the app
          inherits the prerendered 404 shell's "Page Not Found" title, because
          private routes are served that shell by design. */}
      <Seo />

      {/* ---- Desktop sidebar ---------------------------------------- */}
      {/* h-full for the same reason as the shell above — a 100vh sidebar inside
          a shorter shell is what pushed the nav out of view. */}
      <aside className="app-sidebar sticky top-0 hidden h-full w-64 shrink-0 flex-col overflow-y-auto border-r border-white/10 p-4 md:flex">
        <div className="mb-8">
          <Brand />
        </div>
        <NavItems />
        <button
          onClick={() => navigate('/agent')}
          className="btn btn-primary mt-6"
          style={{ display: features?.agent ? undefined : 'none' }}
        >
          ✦ Ask Xelobot
        </button>
        <div className="mt-auto px-2 pt-4 text-xs text-white/40">
          Signed in as
          <div className="truncate font-medium text-white/80">{user?.email}</div>
        </div>
      </aside>

      {/* ---- Mobile drawer ------------------------------------------ */}
      {drawerOpen && (
        <div className="fixed inset-0 z-50 md:hidden">
          <div
            className="absolute inset-0 bg-black/40"
            onClick={() => setDrawerOpen(false)}
            aria-hidden
          />
          <aside className="app-sidebar absolute inset-y-0 left-0 flex w-72 max-w-[85%] flex-col border-r border-white/10 p-4 shadow-xl">
            <div className="mb-6 flex items-center justify-between gap-2">
              <Brand />
              <button
                onClick={() => setDrawerOpen(false)}
                className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-white/20 text-sm text-white transition hover:bg-white/10"
                aria-label="Close menu"
              >
                ✕
              </button>
            </div>
            <NavItems onNavigate={() => setDrawerOpen(false)} />
            <button
              onClick={() => navigate('/agent')}
              className="btn btn-primary mt-6"
              style={{ display: features?.agent ? undefined : 'none' }}
            >
              ✦ Ask Xelobot
            </button>
            <div className="mt-auto px-2 pt-4 text-xs text-white/40">
              Signed in as
              <div className="truncate font-medium text-white/80">{user?.email}</div>
            </div>
          </aside>
        </div>
      )}

      {/* ---- Main column -------------------------------------------- */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Topbar */}
        <header className="sticky top-0 z-30 flex items-center gap-2 border-b border-line bg-surface/90 px-3 py-3 backdrop-blur-xl sm:gap-3 sm:px-4 md:px-6">
          <button
            onClick={() => setDrawerOpen(true)}
            className="btn btn-ghost btn-sm shrink-0 md:hidden"
            aria-label="Open menu"
          >
            ☰
          </button>

          <input
            placeholder="Search posts…"
            className="input hidden max-w-xs sm:block"
            aria-label="Search"
          />

          <div className="ml-auto flex items-center gap-2">
            <button
              onClick={() => navigate('/agent')}
              className="btn btn-primary btn-sm hidden shrink-0 sm:inline-flex"
            >
              ✦ Ask
            </button>
            <div className="relative shrink-0">
              <button
                onClick={() => setMenuOpen((o) => !o)}
                className="grid h-9 w-9 place-items-center rounded-full bg-accent font-bold text-accent-contrast"
                aria-label="Account menu"
              >
                {initials}
              </button>
              {menuOpen && (
                <div
                  className="menu absolute right-0 z-50 mt-2 w-48"
                  onMouseLeave={() => setMenuOpen(false)}
                >
                  <div className="truncate px-3 py-2 text-xs text-muted">{user?.email}</div>
                  <button
                    onClick={() => {
                      setMenuOpen(false)
                      navigate('/settings')
                    }}
                    className="menu-item"
                  >
                    Settings
                  </button>
                  <button
                    onClick={() => {
                      setMenuOpen(false)
                      logout()
                      navigate('/')
                    }}
                    className="menu-item text-rose-500 hover:text-rose-400"
                  >
                    Log out
                  </button>
                </div>
              )}
            </div>
          </div>
        </header>

        <main className="min-w-0 flex-1 overflow-y-auto p-4 md:p-6">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
