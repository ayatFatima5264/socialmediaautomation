import { Link } from 'react-router-dom'
import {
  Container,
  CtaPanel,
  FaqItem,
  PointList,
  Section,
  SectionHead,
  Split,
} from './_ui.jsx'
import Seo from '../../components/Seo.jsx'
import Logo from '../../components/Logo.jsx'
import Icon from '../../components/marketing/Icon.jsx'
import ProductFrame from '../../components/marketing/ProductFrame.jsx'
import PlatformIcon from '../../components/PlatformIcon.jsx'
import { PLATFORMS, PLATFORM_KEYS } from '../../lib/constants'
import { PLANS } from '../../config/pricing'
import { SITE } from '../../config/site'

// Structured data — helps search engines understand the brand + product.
const JSON_LD = {
  '@context': 'https://schema.org',
  '@graph': [
    {
      '@type': 'Organization',
      name: SITE.name,
      url: SITE.url,
      logo: `${SITE.url}/xelobot-logo.png`,
      description: SITE.description,
    },
    { '@type': 'WebSite', name: SITE.name, url: SITE.url },
    {
      '@type': 'SoftwareApplication',
      name: SITE.name,
      applicationCategory: 'BusinessApplication',
      operatingSystem: 'Web',
      offers: { '@type': 'Offer', price: '0', priceCurrency: 'USD' },
    },
  ],
}

// Every claim below is checked against a screen that exists in the app. Nothing
// here describes analytics, team workflows or billing, none of which are built.

const STEPS = [
  {
    icon: 'link',
    title: 'Connect',
    body: 'Link each network once. Xelobot keeps the connection status visible, so you are not finding out from a failed post.',
    shot: { src: '/product/social-accounts.webp', w: 1600, h: 1003, alt: 'The Social Accounts screen with five networks connected and two ready to add' },
  },
  {
    icon: 'sparkle',
    title: 'Instruct',
    body: 'Tell your AI employee what you need — a post, a week of content, a campaign — in plain language.',
    shot: { src: '/product/ai-generator.webp', w: 1600, h: 960, alt: 'The Generator Agent showing a draft per platform after a short instruction' },
  },
  {
    icon: 'calendar',
    title: 'Review',
    body: 'Its agents plan, write and design. You check the drafts and approve what actually goes out.',
    shot: { src: '/product/scheduler.webp', w: 1600, h: 1003, alt: 'The Scheduler month calendar with posts waiting for review and scheduling' },
  },
  {
    icon: 'send',
    title: 'Publish',
    body: 'Publish now or let the schedule run. Everything that went out stays in Post History.',
    shot: { src: '/product/post-history.webp', w: 1600, h: 1003, alt: 'The Post History table showing published and scheduled posts' },
  },
]

const REASONS = [
  {
    icon: 'library',
    title: 'One employee, many skills',
    body: 'Planning, writing, visuals and scheduling are jobs your Xelobot handles in one workspace — not four subscriptions and a downloads folder.',
  },
  {
    icon: 'sparkle',
    title: 'One instruction, every network',
    body: 'Describe the outcome once. Xelobot writes a draft for each network you selected, already inside that network\'s limits.',
  },
  {
    icon: 'palette',
    title: 'It learns your brand',
    body: 'Your business profile and Brand Kit are applied to the work, so drafts arrive sounding and looking like you.',
  },
  {
    icon: 'calendar',
    title: 'Plan in a sentence',
    body: 'Ask for a week or a month of content. The Planner Agent proposes the plan and the calendar, and waits for your approval.',
  },
  {
    icon: 'shield',
    title: 'You stay in control',
    body: 'Sensitive actions need your confirmation. Nothing is published, scheduled or deleted without you seeing it first.',
  },
]

const FAQ = [
  {
    q: 'What can the agents actually do?',
    a: 'Tell Xelobot what you need and the right agent picks it up: the Planner Agent builds a content plan, the Generator Agent writes posts, the Image Agent designs visuals, and the scheduler handles timing. Analytics reads the results your connected platforms report. Sensitive actions — publishing, scheduling, deleting or changing account settings — wait for your confirmation.',
  },
  {
    q: 'Which platforms can I publish to?',
    a: 'Instagram, Facebook, LinkedIn, X, Threads and Pinterest. You connect one account per network, and you can publish to any combination of them from a single screen.',
  },
  {
    q: 'What do I need to connect an Instagram account?',
    a: 'Instagram publishing goes through the Meta Graph API, so your Instagram account needs to be a Professional account (Business or Creator) linked to a Facebook Page you manage. The Social Accounts screen walks you through it if a connection fails.',
  },
  {
    q: 'Will the writing sound like my brand?',
    a: 'You fill in a business profile once — what you do, who you are talking to, how you sound, what you are trying to achieve. Every agent works with that context, so drafts start closer to publishable. You can still edit every word.',
  },
  {
    q: 'Does Xelobot publish on its own?',
    a: 'Not unless you explicitly enable it. Drafts and planner posts wait for your approval, and Autopilot keeps auto-publishing off until you turn it on at activation. Even then, a post already being sent is allowed to finish.',
  },
  {
    q: 'Can I see how a post will look on each network?',
    a: 'The composer shows a live preview per platform as you type, along with a character counter set to the tightest limit among the networks you selected, and warnings when something will not work on a given network.',
  },
  {
    q: 'Where do the images come from?',
    a: 'Three places: the Image Agent, the built-in media library of curated stock photography, or your own uploads. Images can be edited on a layer canvas, and your Brand Kit can be applied over them.',
  },
  {
    q: 'Is there a free plan?',
    a: 'Yes. You can create an account and start without a card.',
  },
  {
    q: 'What is not built yet?',
    a: 'Team collaboration. There are no shared workspaces, roles or approval routing between teammates yet. It is in development, and we would rather say so here than let you find out after signing up.',
  },
]

// The hero's right-hand visual. It is a composition of the real logo, the
// platform icons and neutral UI chrome - intentionally no invented metrics,
// testimonials or product screenshots.
function HeroVisual() {
  return (
    <div className="relative mx-auto w-full max-w-[30rem] px-2 py-6 sm:px-6">
      {/* Orbit rings behind the card. */}
      <div className="pointer-events-none absolute inset-8 rounded-full border border-accent-line/50" />
      <div className="pointer-events-none absolute inset-20 rounded-full border border-blue/30" />

      <div className="relative overflow-hidden rounded-[1.75rem] border border-line bg-surface p-6 shadow-[0_40px_90px_-45px_rgba(11,16,36,0.5)] sm:p-7">
        <div className="pointer-events-none absolute -right-16 -top-16 h-44 w-44 rounded-full bg-accent/20 blur-2xl" />
        <div className="pointer-events-none absolute -bottom-16 -left-16 h-44 w-44 rounded-full bg-blue/20 blur-2xl" />

        <div className="relative flex flex-col items-center gap-5 text-center">
          <span className="inline-flex items-center gap-2 rounded-full border border-line bg-inset px-3 py-1 text-xs font-semibold text-muted">
            <span className="h-1.5 w-1.5 rounded-full gradient-brand" />
            Xelobot agent workspace
          </span>

          {/* The brand lockup on a clean light surface. */}
          <div className="grid h-24 w-full place-items-center rounded-2xl border border-line bg-page">
            <Logo size={34} />
          </div>

          {/* Neutral draft lines - a sketch of a post being written. */}
          <div className="w-full space-y-2.5">
            {[92, 74, 84].map((w) => (
              <div key={w} className="flex items-center gap-2">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full gradient-brand" />
                <span
                  className="h-2.5 rounded-full bg-inset"
                  style={{ width: `${w}%` }}
                />
              </div>
            ))}
          </div>

          <div className="flex w-full items-center justify-between rounded-xl border border-line bg-surface px-3 py-2">
            <span className="text-xs text-muted">Ready to publish on</span>
            <span className="flex -space-x-1.5">
              {PLATFORM_KEYS.slice(0, 5).map((key) => (
                <span
                  key={key}
                  className="grid h-7 w-7 place-items-center rounded-full border border-line bg-surface"
                >
                  <PlatformIcon platform={key} size={14} />
                </span>
              ))}
            </span>
          </div>
        </div>
      </div>

      {/* Floating chips. Hidden on very small screens so nothing overlaps. */}
      <div className="absolute -left-1 top-10 hidden items-center gap-2 rounded-xl border border-line bg-surface px-3 py-2 shadow-lg sm:flex">
        <span className="grid h-7 w-7 place-items-center rounded-lg gradient-brand text-sm text-white">
          ✦
        </span>
        <span className="text-xs font-semibold text-body">Agent working</span>
      </div>
      <div className="absolute -right-1 bottom-10 hidden items-center gap-2 rounded-xl border border-line bg-surface px-3 py-2 shadow-lg sm:flex">
        <Icon name="calendar" size={16} className="text-accent" />
        <span className="text-xs font-semibold text-body">Ready for review</span>
      </div>
    </div>
  )
}

export default function Home() {
  return (
    <>
      <Seo jsonLd={JSON_LD} />

      {/* ---- Hero ------------------------------------------------------- */}
      {/* Copy on the left, a branded AI workspace visual on the right. The
          visual is built from the real logo, the platform icons and neutral
          UI chrome - no invented product claims or fake metrics. */}
      <section className="hero-glow relative overflow-hidden border-b border-line">
        <Container>
          <div className="grid items-center gap-12 py-14 md:py-20 lg:grid-cols-[minmax(0,1fr)_minmax(0,0.95fr)] lg:gap-14">
            <div>
              <span className="inline-flex items-center gap-2 rounded-full border border-accent-line bg-accent-soft px-3 py-1 text-xs font-semibold text-accent">
                <span className="h-1.5 w-1.5 rounded-full gradient-brand" />
                Your AI social media employee
              </span>

              <h1 className="mt-5 text-balance text-4xl font-bold leading-[1.05] tracking-tight md:text-[3.4rem]">
                Tell Xelobot what you want.{' '}
                <span className="gradient-text">Xelobot does the work.</span>
              </h1>

              <p className="mt-6 max-w-xl text-lg leading-relaxed text-muted">
                Xelobot is an AI social media employee. It understands your
                instructions and uses agents to plan, write, design visuals and
                prepare posts for every network. You review and approve before
                anything goes live.
              </p>

              <div className="mt-8 flex flex-wrap gap-3">
                <Link to="/register" className="btn btn-primary px-7 py-3 text-base">
                  Meet your agent
                </Link>
                <Link to="/features" className="btn btn-secondary px-7 py-3 text-base">
                  See what it can do
                </Link>
              </div>

              {/* Supported networks, directly under the primary action. */}
              <div className="mt-9 flex flex-wrap items-center gap-x-4 gap-y-3 border-t border-line pt-6">
                <span className="text-xs font-semibold uppercase tracking-[0.12em] text-muted">
                  Publish to
                </span>
                {PLATFORM_KEYS.map((key) => (
                  <span
                    key={key}
                    className="inline-flex items-center gap-1.5 text-sm text-muted"
                    title={PLATFORMS[key].label}
                  >
                    <PlatformIcon platform={key} size={20} />
                    <span className="hidden sm:inline">{PLATFORMS[key].label}</span>
                  </span>
                ))}
              </div>

              <p className="mt-5 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted">
                <Icon name="shield" size={16} className="text-accent" />
                Free plan available <span aria-hidden="true">•</span> No credit card
                required
              </p>
            </div>

            <HeroVisual />
          </div>
        </Container>
      </section>

      {/* ---- Problem ---------------------------------------------------- */}
      <Section>
        <div className="grid gap-10 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] lg:gap-16">
          <SectionHead
            eyebrow="The problem"
            title="Social media is a full-time job made of five part-time ones"
          />
          <div className="max-w-xl space-y-5 text-lg leading-relaxed text-muted">
            <p>
              A doc for the caption. A design app for the image. A downloads
              folder for the assets. A scheduler that wants all of it again,
              formatted its way. Every handoff is somewhere the work can stall —
              which is why the posts you planned on Monday are still unpublished
              on Friday.
            </p>
            <p className="text-body">
              Xelobot takes the brief and does the work: it plans, writes,
              designs, schedules and prepares the post for every network, then
              hands it back for your approval.
            </p>
          </div>
        </div>
      </Section>

      {/* ---- Create ----------------------------------------------------- */}
      <Section tone="surface">
        <Split
          media={
            <ProductFrame
              src="/product/ai-generator.webp"
              width={1600}
              height={960}
              label="xelobot.com/generate"
              alt="The Generator Agent with an instruction typed on the left and four finished drafts on the right for Instagram, Facebook, LinkedIn and X, each with its own character count and hashtags"
            />
          }
        >
          <SectionHead
            eyebrow="Generator Agent"
            title="Tell it what you need — in a sentence"
            subtitle="Describe the post, paste a link, drop in a document, or hand over something you already published. The Generator Agent writes a separate draft for each network you selected."
          />
          <PointList
            items={[
              'Sources: an instruction, a blog or product URL, pasted text, a PDF, DOCX or TXT file, an image, or an existing post to rewrite',
              'Ask it to rewrite, shorten, expand, change tone or translate into eight languages',
              'A character counter tracks the tightest limit among the platforms you picked',
            ]}
          />
        </Split>
      </Section>

      {/* ---- Brand ------------------------------------------------------ */}
      <Section>
        <Split
          reverse
          media={
            <ProductFrame
              src="/product/brand-kit.webp"
              width={1600}
              height={1003}
              label="xelobot.com/business-profile"
              alt="The Brand Kit section of the business profile: logo upload, three brand colours, contact details, and a live preview of how the branding is laid over an image"
            />
          }
        >
          <SectionHead
            eyebrow="Business context"
            title="Tell it about your brand once"
            subtitle="Your business profile — what you do, who you are talking to, how you sound, what you are trying to achieve — is applied to the work, so drafts arrive closer to publishable."
          />
          <PointList
            items={[
              'Industry, description, audience, brand voice and goals steer every agent',
              'Brand Kit holds your logo, colours and contact details',
              'Branding is laid over generated images as layers you can still move and edit',
            ]}
          />
        </Split>
      </Section>

      {/* ---- Plan ------------------------------------------------------- */}
      <Section tone="surface">
        <Split
          media={
            <ProductFrame
              src="/product/content-planner.webp"
              width={1600}
              height={960}
              label="xelobot.com/planner"
              alt="The Planner Agent review step: posts grouped by day, each with its platform, content type, a pending badge, a scheduled time and edit, regenerate and delete actions"
            />
          }
        >
          <SectionHead
            eyebrow="Planner Agent"
            title="Ask for a fortnight, not just the next post"
            subtitle="Say how far ahead to plan and how often to post. The Planner Agent proposes a theme and a topic for each day, writes the posts, and lays them out for review."
          />
          <PointList
            items={[
              'Plan 7, 14 or 30 days, at a posting frequency you choose',
              'Every post can be edited, regenerated or removed before it is scheduled',
              'Nothing publishes until you approve it',
            ]}
          />
        </Split>

        {/* The calendar is the other half of planning, and it earns its own
            full-width row rather than being stacked under the prose. */}
        <div className="mt-14">
          <ProductFrame
            src="/product/scheduler.webp"
            width={1600}
            height={1003}
            mobileSrc="/product/m-scheduler.webp"
            mobileWidth={860}
            mobileHeight={1720}
            label="xelobot.com/scheduler"
            alt="The Scheduler: a month calendar with scheduled posts on their days beside a pending queue with publish and cancel actions"
            caption="Everything queued sits on one calendar, with a pending list you can publish early or cancel from."
          />
        </div>
      </Section>

      {/* ---- Connect ---------------------------------------------------- */}
      <Section>
        <Split
          reverse
          media={
            <ProductFrame
              src="/product/social-accounts.webp"
              width={1600}
              height={1003}
              label="xelobot.com/accounts"
              alt="The Social Accounts screen with eight platform cards: five connected, one needing reconnection and two ready to add, each with status and last sync time"
            />
          }
        >
          <SectionHead
            eyebrow="Connect"
            title="Your employee needs the keys"
            subtitle="Six networks, one connection each, all on one screen with their current status. When a token expires you refresh it from the same card — you do not find out because a post failed."
          />
          <PointList
            items={[
              'Instagram, Facebook, LinkedIn, X, Threads and Pinterest',
              'Per-account status: connected, token expired, syncing or error',
              'Pinterest posts to a board you choose; Instagram needs a Professional account linked to a Page',
            ]}
          />
        </Split>
      </Section>

      {/* ---- Media ------------------------------------------------------ */}
      <Section tone="surface">
        <SectionHead
          eyebrow="Image Agent"
          title="Visuals made where the copy is written"
          subtitle="Everything you have uploaded plus a curated stock set, filtered by category, tag and shape. Ask the Image Agent for something new, or drop an existing image straight onto the canvas."
        />
        <div className="mt-10">
          <ProductFrame
            src="/product/media-library.webp"
            width={1600}
            height={1003}
            label="xelobot.com/ads/media-library"
            alt="The Media Library: All, My Library and Stock tabs above a search box, category filter chips, and a grid of stock photographs"
          />
        </div>
      </Section>

      {/* ---- Ads Studio ------------------------------------------------- */}
      <Section>
        <Split
          media={
            <ProductFrame
              src="/product/ads-studio.webp"
              width={1600}
              height={960}
              label="xelobot.com/ads"
              alt="A campaign inside Ads Agent, listing the creative tools it can run: product ads, banner generator, carousel ads, four video tools, ad copy, headlines and CTAs"
            />
          }
        >
          <SectionHead
            eyebrow="Ads Agent"
            title="Campaign work, briefed once"
            subtitle="Brief a campaign once — what you are advertising, to whom, on which platforms — and every tool inside it works from that brief instead of asking again."
          />
          <PointList
            items={[
              'Product ads, banner sets, carousel ads and website promotion creative',
              'Video tools: image to video, text to video, product showcase and slideshow',
              'Copy tools: ad copy, headlines, calls to action and A/B variants',
              'Everything a tool generates is saved into the campaign automatically',
            ]}
          />
          <p className="mt-6 text-sm text-muted">
            Ad performance reporting is not part of Xelobot — campaigns are
            where the creative is made, not where results are measured.
          </p>
        </Split>
      </Section>

      {/* ---- How it works ----------------------------------------------- */}
      <Section tone="surface">
        <SectionHead
          eyebrow="How it works"
          title="You brief. It works. You approve."
          subtitle="Four steps, and each one is a screen you will actually use."
        />
        <ol className="mt-12 grid gap-10 md:grid-cols-2 lg:grid-cols-4 lg:gap-6">
          {STEPS.map((step, i) => (
            <li key={step.title} className="min-w-0">
              <div className="mb-4 flex items-center gap-3">
                <span className="grid h-8 w-8 shrink-0 place-items-center rounded-full border border-accent-line bg-accent-soft text-sm font-bold text-accent">
                  {i + 1}
                </span>
                <h3 className="flex items-center gap-2 text-lg font-bold">
                  <Icon name={step.icon} size={18} className="text-accent" />
                  {step.title}
                </h3>
              </div>
              <ProductFrame
                src={step.shot.src}
                width={step.shot.w}
                height={step.shot.h}
                alt={step.shot.alt}
              />
              <p className="mt-4 text-[15px] leading-relaxed text-muted">{step.body}</p>
            </li>
          ))}
        </ol>
      </Section>

      {/* ---- Product tour ----------------------------------------------- */}
      <Section>
        <SectionHead
          eyebrow="Product tour"
          title="A closer look at your agent's workspace"
        />
        <div className="mt-10 grid gap-8 lg:grid-cols-2">
          <ProductFrame
            className="lg:col-span-2"
            src="/product/dashboard.webp"
            width={1600}
            height={621}
            mobileSrc="/product/m-dashboard.webp"
            mobileWidth={860}
            mobileHeight={1720}
            label="xelobot.com/dashboard"
            alt="The Dashboard: counts of total, scheduled, published and failed posts above an upcoming schedule list and recent activity"
            caption="Dashboard — what is queued, what went out, and what failed."
          />
          <ProductFrame
            src="/product/planner-setup.webp"
            width={1600}
            height={960}
            label="xelobot.com/planner"
            alt="The Planner Agent setup step: planning period, posting frequency, platform selection and content goals, with a plan summary beside it"
            caption="Planner Agent — set the period, cadence, platforms and goals, then let it propose the plan."
          />
          <ProductFrame
            src="/product/ai-generator-sources.webp"
            width={1600}
            height={960}
            label="xelobot.com/generate"
            alt="The Generator Agent input panel: a create-from source selector, tone, platform toggles, content types and an image template"
            caption="Generator Agent — start from an instruction, a URL, a document, an image, or a post you already published."
          />
        </div>
      </Section>

      {/* ---- Why -------------------------------------------------------- */}
      <Section tone="surface">
        <SectionHead
          eyebrow="Why Xelobot"
          title="What actually changes about your week"
        />
        <div className="mt-12 grid gap-x-10 gap-y-10 md:grid-cols-2 lg:grid-cols-3">
          {REASONS.map((r) => (
            <div key={r.title}>
              <Icon name={r.icon} size={22} className="text-accent" />
              <h3 className="mt-3 text-lg font-bold">{r.title}</h3>
              <p className="mt-2 text-[15px] leading-relaxed text-muted">{r.body}</p>
            </div>
          ))}
        </div>
      </Section>

      {/* ---- Pricing preview -------------------------------------------- */}
      <Section>
        <SectionHead
          eyebrow="Pricing"
          title="Start free, give it more to do later"
          subtitle="Every plan starts by creating an account."
        />
        <div className="mt-10 grid gap-5 md:grid-cols-3">
          {PLANS.map((plan) => (
            <div
              key={plan.id}
              className={`card flex flex-col p-6 ${plan.highlight ? 'border-accent' : ''}`}
            >
              <div className="flex items-center gap-2">
                <span className="text-sm font-semibold text-muted">{plan.name}</span>
                {plan.highlight && (
                  <span className="badge badge-accent">Most popular</span>
                )}
              </div>
              <div className="mt-3 flex items-baseline gap-1">
                <span className="text-3xl font-bold tracking-tight">{plan.price}</span>
                <span className="text-sm text-muted">{plan.cadence}</span>
              </div>
              <p className="mt-1 text-sm text-muted">{plan.tagline}</p>
              <ul className="mt-5 flex-1 space-y-2.5 text-sm">
                {plan.features.slice(0, 4).map((f) => (
                  <li key={f} className="flex gap-2.5">
                    <Icon name="check" size={16} className="mt-0.5 shrink-0 text-accent" />
                    <span className="text-body">{f}</span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
        <div className="mt-8">
          <Link to="/pricing" className="inline-flex items-center gap-2 font-semibold link-accent">
            Compare all plans
            <Icon name="arrowRight" size={18} />
          </Link>
        </div>
      </Section>

      {/* ---- FAQ -------------------------------------------------------- */}
      <Section tone="surface">
        <div className="grid gap-10 lg:grid-cols-[minmax(0,20rem)_minmax(0,1fr)] lg:gap-16">
          <SectionHead
            eyebrow="FAQ"
            title="Questions worth asking before you sign up"
          />
          <div>
            {FAQ.map((item) => (
              <FaqItem key={item.q} q={item.q} a={item.a} />
            ))}
          </div>
        </div>
      </Section>

      <CtaPanel />
    </>
  )
}
