// The public landing page at `/` (06-web.md section 2.4a, KONZEPT E-42 and E-84 point 8, interpretation A23), in the look of
// dfx.swiss: a navy header with the logo on the left and the sign-in on the right, the sections that present the
// platform, and the DFX footer. The page sells autonomous AI agents that run in high numbers and reliably, each with
// everything it needs: parallelism comes first, then the environments an agent gets, then the prices and the
// calculator (`Offers.tsx`, every figure from the hub's public route). Every statement names something the platform has
// built (spec/01-requirements.md); nothing of a user is read before sign-in. The button top right is "Sign in"
// (→ `/login`), on an unlocked browser "Open app" (→ the landing org, else the settings, like `/app`). The page renders
// without the app shell (`shell/layout.tsx`).
import '../../../core/i18n/lazy/landing';
import { Link } from 'react-router-dom';
import { CONTENT_ID, SkipLink } from '../../a11y/SkipLink';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { DfxLogo } from '../../shell/DfxLogo';
import { OwnLook } from '../../theme/ownLook';
import { startTarget } from '../login/StartRedirect';
import { FeatureIcon, HeroArt, ICON_NAMES } from './art';
import { LandingFooter, supportUrl } from './LandingFooter';
import { VmOffers } from './Offers';

/** The sections the header links, in the order of the page. */
const SECTIONS = ['parallel', 'environments', 'offers', 'how', 'security'] as const;
const PARALLEL = ['many', 'clock', 'phone', 'team'] as const;
const ENVIRONMENTS = ['ubuntu', 'mac', 'scale'] as const;
const STEPS = ['1', '2', '3'] as const;
const HIDDEN = ['content', 'names', 'credentials', 'keys'] as const;
const TEAMS = ['rights', 'shared', 'whiteboards', 'devices', 'subscriptions', 'support'] as const;

const PRIMARY =
  'inline-flex min-h-11 items-center justify-center rounded bg-dfx-button px-5 font-semibold text-white hover:bg-dfx-button-hover';
const OUTLINE =
  'inline-flex min-h-11 items-center justify-center rounded border border-white/70 px-5 font-semibold text-white hover:bg-white/10';
const H2 = 'text-3xl font-bold tracking-tight text-white sm:text-4xl';
const LEAD = 'text-lg font-light leading-relaxed text-gray-200';

/** The button of the header and the hero: "Sign in", or "Open app" on an unlocked browser. */
function EntryButton({ className, testId }: { readonly className: string; readonly testId: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  return unlocked ? (
    <Link className={className} to={startTarget(app.landingOrg())} data-testid={`${testId}.open-app`}>
      {t('landing.open-app')}
    </Link>
  ) : (
    <Link className={className} to="/login" data-testid={`${testId}.signin`}>
      {t('landing.signin')}
    </Link>
  );
}

function Header() {
  const { t } = useI18n();
  return (
    <header className="sticky top-0 z-20 border-b border-dfx-line bg-dfx-navy/95" data-testid="landing.header">
      <div className="mx-auto flex w-full max-w-6xl items-center gap-4 px-4 py-2">
        <Link className="mr-auto flex min-h-11 items-center gap-3 text-white" to="/" data-testid="landing.brand">
          <DfxLogo label={t('shell.logo.alt')} light />
          <span className="text-lg font-bold tracking-tight">{t('shell.brand')}</span>
        </Link>
        <nav aria-label={t('landing.nav.label')} className="hidden lg:block">
          <ul className="flex gap-1">
            {SECTIONS.map((id) => (
              <li key={id}>
                <a
                  className="inline-flex min-h-11 items-center px-3 text-gray-100 hover:text-white hover:underline"
                  href={`#${id}`}
                  data-testid={`landing.nav.${id}`}
                >
                  {t(`landing.nav.${id}`)}
                </a>
              </li>
            ))}
          </ul>
        </nav>
        <EntryButton className={OUTLINE} testId="landing.header" />
      </div>
    </header>
  );
}

function Hero() {
  const { t } = useI18n();
  return (
    <section
      aria-labelledby="landing-title"
      className="mx-auto grid w-full max-w-6xl items-center gap-10 px-4 py-16 lg:grid-cols-2 lg:py-24"
    >
      <div className="flex flex-col gap-6">
        <h1
          id="landing-title"
          className="text-4xl font-bold leading-tight tracking-tight text-white sm:text-5xl lg:text-6xl"
          data-testid="landing.title"
        >
          {t('landing.hero.title.before')} <span className="text-dfx-accent">{t('landing.hero.title.accent')}</span>{' '}
          {t('landing.hero.title.after')}
        </h1>
        <p className={LEAD}>{t('landing.hero.lead')}</p>
        <div className="flex flex-wrap gap-3">
          <EntryButton className={PRIMARY} testId="landing.hero" />
          <a className={OUTLINE} href="#offers" data-testid="landing.hero.offers">
            {t('landing.hero.offers')}
          </a>
        </div>
      </div>
      <div className="flex justify-center lg:justify-end">
        <HeroArt />
      </div>
    </section>
  );
}

function Section({
  id,
  band = false,
  children,
}: {
  readonly id: string;
  readonly band?: boolean;
  readonly children: React.ReactNode;
}) {
  return (
    <section
      id={id}
      aria-labelledby={`landing-${id}`}
      className={`scroll-mt-16 ${band ? 'bg-dfx-deep' : ''}`}
      data-testid={`landing.${id}`}
    >
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-8 px-4 py-16">{children}</div>
    </section>
  );
}

function Heading({ id, children }: { readonly id: string; readonly children: React.ReactNode }) {
  return (
    <h2 id={`landing-${id}`} className={H2}>
      {children}
    </h2>
  );
}

/** A panel with a title and a text, the card of the sections on the navy page. */
function Panel({ title, body, testId }: { readonly title: string; readonly body: string; readonly testId: string }) {
  return (
    <div className="flex w-full flex-col gap-3 rounded-lg border border-dfx-line bg-dfx-panel p-6" data-testid={testId}>
      <h3 className="text-xl font-semibold text-white">{title}</h3>
      <p className="leading-relaxed text-gray-200">{body}</p>
    </div>
  );
}

/** The main advantage, first on the page: many agents at once, around the clock, from the phone, for the team. */
function Parallel() {
  const { t } = useI18n();
  return (
    <Section id="parallel" band>
      <div className="flex max-w-3xl flex-col gap-4">
        <Heading id="parallel">{t('landing.parallel.title')}</Heading>
        <p className={LEAD}>{t('landing.parallel.lead')}</p>
      </div>
      <ul className="grid gap-6 sm:grid-cols-2 lg:grid-cols-4">
        {PARALLEL.map((id) => (
          <li key={id} className="flex">
            <Panel
              title={t(`landing.parallel.${id}.title`)}
              body={t(`landing.parallel.${id}.body`)}
              testId={`landing.parallel.${id}`}
            />
          </li>
        ))}
      </ul>
    </Section>
  );
}

/** Why the agents work on their own: an Ubuntu VM on request, a whole Mac mini, more than local hardware. */
function Environments() {
  const { t } = useI18n();
  return (
    <Section id="environments">
      <div className="flex max-w-3xl flex-col gap-4">
        <Heading id="environments">{t('landing.environments.title')}</Heading>
        <p className={LEAD}>{t('landing.environments.lead')}</p>
      </div>
      <ul className="grid gap-6 md:grid-cols-3">
        {ENVIRONMENTS.map((id) => (
          <li key={id} className="flex">
            <Panel
              title={t(`landing.environments.${id}.title`)}
              body={t(`landing.environments.${id}.body`)}
              testId={`landing.environments.${id}`}
            />
          </li>
        ))}
      </ul>
    </Section>
  );
}

/** The prices and the calculator: everything from the hub's public route (`Offers.tsx`). */
function OffersSection() {
  const { t } = useI18n();
  return (
    <Section id="offers" band>
      <Heading id="offers">{t('landing.offers.title')}</Heading>
      <VmOffers />
    </Section>
  );
}

function How() {
  const { t } = useI18n();
  return (
    <Section id="how">
      <Heading id="how">{t('landing.how.title')}</Heading>
      <ol className="grid gap-6 md:grid-cols-3">
        {STEPS.map((step) => (
          <li key={step} className="flex flex-col gap-3 rounded-lg border border-dfx-line bg-dfx-panel p-6">
            <span aria-hidden="true" className="text-4xl font-bold text-dfx-accent">
              {step}
            </span>
            <h3 className="text-xl font-semibold text-white">{t(`landing.how.${step}.title`)}</h3>
            <p className="leading-relaxed text-gray-200">{t(`landing.how.${step}.body`)}</p>
          </li>
        ))}
      </ol>
    </Section>
  );
}

function Features() {
  const { t } = useI18n();
  return (
    <Section id="features" band>
      <div className="flex max-w-3xl flex-col gap-4">
        <Heading id="features">{t('landing.features.title')}</Heading>
        <p className={LEAD}>{t('landing.features.lead')}</p>
      </div>
      <ul className="grid gap-6 sm:grid-cols-2 lg:grid-cols-4">
        {ICON_NAMES.map((id) => (
          <li
            key={id}
            className="flex flex-col gap-3 rounded-lg bg-white p-6 text-gray-900"
            data-testid={`landing.feature.${id}`}
          >
            <span className="flex h-12 w-12 items-center justify-center rounded bg-blue-50 text-blue-800">
              <FeatureIcon name={id} />
            </span>
            <h3 className="text-xl font-semibold">{t(`landing.features.${id}.title`)}</h3>
            <p className="leading-relaxed text-gray-700">{t(`landing.features.${id}.body`)}</p>
          </li>
        ))}
      </ul>
    </Section>
  );
}

function Security() {
  const { t } = useI18n();
  return (
    <Section id="security">
      <div className="flex max-w-3xl flex-col gap-4">
        <Heading id="security">{t('landing.security.title')}</Heading>
        <p className={LEAD}>{t('landing.security.lead')}</p>
      </div>
      <div className="grid gap-6 md:grid-cols-2">
        <div className="flex flex-col gap-3 rounded-lg border border-dfx-line bg-dfx-panel p-6">
          <h3 className="text-xl font-semibold text-white">{t('landing.security.hidden.title')}</h3>
          <ul className="flex flex-col gap-2 text-gray-200">
            {HIDDEN.map((id) => (
              <li key={id} className="flex gap-3">
                <span aria-hidden="true" className="mt-2 inline-block h-2 w-2 shrink-0 rounded-full bg-dfx-accent" />
                {t(`landing.security.hidden.${id}`)}
              </li>
            ))}
          </ul>
        </div>
        <div className="flex flex-col gap-3 rounded-lg border border-dfx-line bg-dfx-panel p-6">
          <h3 className="text-xl font-semibold text-white">{t('landing.security.devices.title')}</h3>
          <p className="leading-relaxed text-gray-200">{t('landing.security.devices.body')}</p>
          <Link
            className="mt-auto inline-flex min-h-11 items-center font-semibold text-white underline"
            to="/security"
            data-testid="landing.security.link"
          >
            {t('landing.security.link')}
          </Link>
        </div>
      </div>
    </Section>
  );
}

function Teams() {
  const { t } = useI18n();
  return (
    <Section id="teams" band>
      <div className="flex max-w-3xl flex-col gap-4">
        <Heading id="teams">{t('landing.teams.title')}</Heading>
        <p className={LEAD}>{t('landing.teams.lead')}</p>
      </div>
      <div className="grid gap-8 lg:grid-cols-[3fr_2fr]">
        <ul className="grid gap-4 sm:grid-cols-2">
          {TEAMS.map((id) => (
            <li key={id} className="flex gap-3 leading-relaxed text-gray-200">
              <svg
                viewBox="0 0 20 20"
                className="mt-1 h-5 w-5 shrink-0 text-dfx-accent"
                aria-hidden="true"
                focusable="false"
              >
                <path
                  d="M4 10.5 L8 14.5 L16 6"
                  stroke="currentColor"
                  strokeWidth="2.4"
                  fill="none"
                  strokeLinecap="round"
                />
              </svg>
              {t(`landing.teams.${id}`)}
            </li>
          ))}
        </ul>
        <div className="flex flex-col gap-6">
          <div className="flex flex-col gap-3 rounded-lg bg-white p-6 text-gray-900" data-testid="landing.pricing">
            <h3 className="text-xl font-semibold">{t('landing.pricing.title')}</h3>
            <p className="leading-relaxed text-gray-700">{t('landing.pricing.body')}</p>
          </div>
          <div
            className="flex flex-col gap-3 rounded-lg border border-dfx-line bg-dfx-panel p-6"
            data-testid="landing.agents"
          >
            <h3 className="text-xl font-semibold text-white">{t('landing.agents.title')}</h3>
            <p className="leading-relaxed text-gray-200">{t('landing.agents.body')}</p>
          </div>
        </div>
      </div>
    </Section>
  );
}

function CallToAction() {
  const { t, locale } = useI18n();
  return (
    <section aria-labelledby="landing-cta" className="bg-dfx-panel" data-testid="landing.cta">
      <div className="mx-auto flex w-full max-w-4xl flex-col items-center gap-6 px-4 py-16 text-center">
        <h2 id="landing-cta" className={H2}>
          {t('landing.cta.title')}
        </h2>
        <p className={LEAD}>{t('landing.cta.body')}</p>
        <div className="flex flex-wrap justify-center gap-3">
          <EntryButton className={PRIMARY} testId="landing.cta" />
          <a className={OUTLINE} href={supportUrl(locale)} data-testid="landing.cta.contact">
            {t('landing.cta.contact')}
          </a>
        </div>
      </div>
    </section>
  );
}

export function LandingScreen() {
  return (
    <div className="landing-page flex min-h-screen flex-col bg-dfx-navy text-gray-50" data-testid="landing.page">
      {/* the page keeps the look of dfx.swiss: no theme is applied to the document while it is shown (section 12.3a) */}
      <OwnLook />
      <SkipLink />
      <Header />
      <main id={CONTENT_ID} tabIndex={-1} className="flex-1 focus:outline-none">
        <Hero />
        <Parallel />
        <Environments />
        <OffersSection />
        <How />
        <Features />
        <Security />
        <Teams />
        <CallToAction />
      </main>
      <LandingFooter />
    </div>
  );
}
