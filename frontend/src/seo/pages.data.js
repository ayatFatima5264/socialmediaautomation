// ---------------------------------------------------------------------------
// Per-route SEO metadata — the single source of truth for titles, descriptions,
// and sitemap weighting on every public page.
//
// This module is deliberately dependency-free and free of Vite-specific syntax
// (no import.meta, no ?raw globs) so it can be imported BOTH by the React app
// and by the Node-side build plugin that generates sitemap.xml and prerenders
// static meta tags. That is what guarantees the HTML a non-JavaScript crawler
// sees is identical to what the app renders at runtime.
//
// The one import below holds to the same rule: lib/ads/tools.js is plain data
// and plain functions, with no Vite syntax, so Node can load this module.
// ---------------------------------------------------------------------------

import { ADS_BASE_PATH, adsRouteTitle, isAdsPath } from '../lib/ads/tools.js'
import { VIDEO_BASE_PATH, isVideoPath, videoRouteTitle } from '../lib/video/tools.js'

// Brand facts needed at build time. Kept here (rather than in config/site.js)
// because that module reads import.meta.env and cannot be loaded by Node.
// Article byline. Kept here so the visible author on the page and the author
// in the BlogPosting structured data are always the same person — Google
// flags a mismatch between them.
export const AUTHOR = {
  name: 'Fatima Aslam',
  initial: 'F',
}

export const BRAND = {
  name: 'Xelobot',
  tagline: 'Your AI Social Media Employee',
  defaultDescription:
    'Xelobot is an AI social media employee. Tell it what you need and its agents plan, write, design visuals, schedule and prepare posts across every network. You review and approve before anything publishes.',
  locale: 'en_US',
  twitter: '@xelobot',
  ogImage: '/xelobot-og.png',
}

// Every indexable marketing route. `title` is the page title WITHOUT the brand
// suffix — `fullTitle()` below applies the same rule the <Seo> component uses.
export const MARKETING_PAGES = [
  {
    path: '/',
    title: null, // Home uses the brand + tagline as its title
    description:
      'Tell Xelobot what you want and it does the work. Your AI social media employee plans content, writes posts, designs visuals and prepares your schedule across every network. Start free.',
    priority: '1.0',
    changefreq: 'weekly',
  },
  {
    path: '/features',
    title: 'Features',
    description:
      'Meet your AI social media employee. Xelobot agents plan, write, design images and carousels, and prepare posts across every network, with your brand context and your approval at every step.',
    priority: '0.8',
    changefreq: 'monthly',
  },
  {
    path: '/pricing',
    title: 'Pricing',
    description:
      'Simple pricing for your AI social media employee. Start free, upgrade to Pro or Business for higher usage and more connected accounts, or talk to us about Enterprise.',
    priority: '0.8',
    changefreq: 'monthly',
  },
  {
    path: '/blog',
    // Kept short: the brand suffix is appended, and Google truncates page
    // titles past roughly 60 characters in search results.
    title: 'AI Social Media Marketing Blog',
    description:
      'Practical, no-fluff guides on working with AI agents for social media, content strategy, scheduling, and platform marketing — written for busy teams and small businesses.',
    priority: '0.9',
    changefreq: 'weekly',
  },
  {
    path: '/about',
    title: 'About',
    description:
      'Xelobot is building an AI social media employee that understands your business and does the work with you. Learn what is built, what is not, and how we build it.',
    priority: '0.5',
    changefreq: 'monthly',
  },
  {
    path: '/contact',
    title: 'Contact',
    description:
      'Questions, feedback, or partnership ideas? Get in touch with the Xelobot team — we respond within one business day.',
    priority: '0.5',
    changefreq: 'monthly',
  },
  {
    path: '/privacy',
    title: 'Privacy Policy',
    description:
      'How Xelobot collects, uses, and protects your account, business profile, agent instructions, and connected social accounts.',
    priority: '0.3',
    changefreq: 'yearly',
  },
  {
    path: '/terms',
    title: 'Terms of Service',
    description:
      'The terms governing your use of Xelobot, including acceptable use, connected accounts, AI-generated content, and account terms.',
    priority: '0.3',
    changefreq: 'yearly',
  },
  {
    path: '/cookies',
    title: 'Cookie Policy',
    description:
      'Which cookies Xelobot sets, why we set them, how advertising and analytics cookies are used, and how you can change your choices at any time.',
    priority: '0.3',
    changefreq: 'yearly',
  },
  {
    path: '/data-deletion',
    title: 'Data Deletion',
    description:
      'How to disconnect a social account or permanently delete your Xelobot account and all of its data, what we store, and how to request deletion if you cannot sign in.',
    priority: '0.3',
    changefreq: 'yearly',
  },
]

// Look up a page's metadata by path. Pages call this so the tags they render at
// runtime can never drift from the tags baked into the prerendered HTML.
export function pageSeo(path) {
  return MARKETING_PAGES.find((p) => p.path === path) || null
}

// The exact title rule used by <Seo>: "Page — Brand", or "Brand — Tagline".
export function fullTitle(title) {
  return title ? `${title} — ${BRAND.name}` : `${BRAND.name} — ${BRAND.tagline}`
}

// Browser-tab titles for the authenticated app.
//
// These routes are deliberately not prerendered, so the host answers them with
// the noindex 404 shell and React takes over. That shell's <title> says "Page
// Not Found", which is right for a crawler and wrong for the user staring at a
// working page — so every private route names itself here and <Seo> applies it
// on mount. A route missing from this map falls back to the plain brand title,
// never to the shell's.
export const PRIVATE_PAGE_TITLES = {
  '/dashboard': 'Dashboard',
  '/planner': 'Planner Agent',
  '/generate': 'Generator Agent',
  '/create': 'Create Post',
  '/scheduler': 'Scheduler',
  '/history': 'Post History',
  '/accounts': 'Social Accounts',
  '/settings': 'Settings',
  '/business-profile': 'Business Profile',
  '/onboarding': 'Get Started',
  '/login': 'Log In',
  '/register': 'Create Account',
  '/forgot-password': 'Reset Your Password',
  '/reset-password': 'Choose a New Password',
  '/verify-email': 'Verify Your Email',
  // AI Ads Studio's own pages are titled by adsRouteTitle() below, since its
  // tool routes are generated from a registry and its campaign routes carry ids.
  // Video Studio does the same through videoRouteTitle(), for the same reason.
}

/**
 * Tab title for a private route, or null if the path is not one.
 *
 * Modules with dynamic paths answer for themselves — an id-bearing route like
 * /ads/campaigns/42 can never appear in a fixed map.
 */
export function privatePageTitle(path) {
  return PRIVATE_PAGE_TITLES[path] ?? adsRouteTitle(path) ?? videoRouteTitle(path) ?? null
}

// Routes behind authentication — excluded from the sitemap and disallowed in
// robots.txt. Keeping the list here means adding a private route updates both.
export const PRIVATE_ROUTES = [
  '/dashboard',
  '/planner',
  '/generate',
  // One entry covers the whole AI Ads Studio subtree: a robots.txt Disallow is
  // a prefix rule, so "/ads" also disallows /ads/product-ads and every campaign.
  ADS_BASE_PATH,
  // Likewise one entry for the whole Video Studio subtree — /video also
  // disallows /video/projects/42 and every tool page.
  VIDEO_BASE_PATH,
  '/create',
  '/scheduler',
  '/history',
  '/accounts',
  '/settings',
  '/business-profile',
  '/onboarding',
  '/login',
  '/register',
  '/forgot-password',
  '/reset-password',
  '/verify-email',
]

/**
 * Is this path behind authentication?
 *
 * PRIVATE_ROUTES is an exact list, which is all robots.txt needs — but <Seo>
 * also asks per rendered path, and a module with nested routes has more paths
 * than the list can name. Sections answer for their whole subtree so a page
 * like /ads/carousel-ads is still forced noindex.
 */
export function isPrivatePath(path) {
  return PRIVATE_ROUTES.includes(path) || isAdsPath(path) || isVideoPath(path)
}
