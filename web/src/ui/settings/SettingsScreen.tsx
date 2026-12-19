// One page of the settings registry (ADR-642, `settings/pages.ts`): the discovered sections
// (`settings/sections/<area>/index.tsx`, ADR-027 section 4) of that page, each as a card of the DFX Work design with
// its heading in the card's head (the prototype's settings stack: cards 24 px apart, one heading level below the page
// heading). A page whose only section has the page's own name (the skills, the credit) shows that section without a
// second heading of the same name. `/settings` (06-web.md sections 2.4, 3.6, 8; the page "Account and security") also
// has "Security" and "Sign out" as quiet tools of its head (`POST /v1/session/end`, IndexedDB session entries deleted,
// memory cleared, section 2.6): push of this browser is switched off first (`pushSignOut`), its subscription is deleted
// at the hub while the session still exists, so no notifications of the account reach a browser that signed out. A
// former address `/settings#<section>` of a section that is on another page now leads there (`formerTarget`). An address
// with the anchor of a section (`#settings-<id>`, `sectionAnchor`, as the credential list's link to the section
// "Telegram") scrolls that section into view once it is on the page, also after lazy sections rendered
// (`useHashScroll`). A page with sections in a second column (`SECOND_COLUMN`) shows their cards beside the others from
// `lg` on, one column below it (ADR-796 C2).
import { type ReactNode, useRef, useState } from 'react';
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom';
import { featureCheck } from '../../core/work/features';
import { settingsSections, shownSections, type SettingsSection } from '../registries/settings-sections';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { signOutHere } from '../push/start';
import { useAppEnv } from '../shell/context';
import { formerTarget, PAGE_TITLES, SECOND_COLUMN, sectionAnchor, type SettingsPage } from './pages';
import { useHashScroll } from './useHashScroll';
import { PAGE, PageHead } from '../calm/Page';
import { CARD, CARD_BODY, CARD_HEAD, CARD_TITLE, COUNT, QUIET, TOOLS } from '../screens/task/look';

export function SettingsScreen({
  page = 'account',
  sections = settingsSections(),
}: {
  readonly page?: SettingsPage;
  readonly sections?: readonly SettingsSection[];
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const navigate = useNavigate();
  const { hash } = useLocation();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const [leaving, setLeaving] = useState(false);
  const main = useRef<HTMLElement>(null);
  useHashScroll(main, hash);
  const former = page === 'account' && hash.length > 1 ? formerTarget(hash.slice(1), sections, org) : null;
  if (former !== null) return <Navigate to={former} replace />;
  // a section of a feature this hub has switched off is not on its page (ADR-906 section 11)
  const shown = shownSections(sections, page, featureCheck(app.config));
  const title = t(PAGE_TITLES[page]);
  // the one section of a page that has the page's name is the page itself: no second heading of that name below it
  const alone = shown.length === 1 && t(shown[0]!.titleKey) === title;
  // a page with a second column on a wide screen (`SECOND_COLUMN`): its sections after the others, the first of them
  // starting the second column (ADR-796 C2)
  const aside = SECOND_COLUMN[page] ?? [];
  const second = shown.filter((section) => aside.includes(section.id));
  const columns = second.length > 0 && second.length < shown.length;
  const ordered = columns ? [...shown.filter((section) => !aside.includes(section.id)), ...second] : shown;
  /** The card's place in the two columns: whole in one column, the first of `SECOND_COLUMN` starting the second. */
  const place = (id: string) =>
    columns ? ` lg:mb-6 lg:break-inside-avoid${id === second[0]!.id ? ' lg:break-before-column' : ''}` : '';
  const signOut = async () => {
    setLeaving(true);
    await signOutHere(app);
    navigate('/login', { replace: true });
  };
  const tools =
    page === 'account' ? (
      <>
        <Link className={QUIET} to="/security" data-testid="settings.security">
          {t('settings.security')}
        </Link>
        <button
          type="button"
          className={QUIET}
          onClick={() => void signOut()}
          disabled={leaving}
          data-testid="settings.sign-out"
        >
          {t('settings.sign-out')}
        </button>
      </>
    ) : undefined;
  // one column below `lg`; from `lg` two, the second starting with the first section of `SECOND_COLUMN`
  const wrap = (cards: ReactNode) =>
    columns ? (
      <div className="flex flex-col gap-6 lg:block lg:columns-2 lg:gap-x-6" data-testid="settings.columns">
        {cards}
      </div>
    ) : (
      cards
    );
  return (
    <main
      ref={main}
      className={`${PAGE}${columns ? ' lg:max-w-6xl' : ''}`}
      data-testid="settings.page"
      data-page={page}
    >
      <PageHead title={title} tools={tools} testId="settings.head" />
      {page === 'account' && app.landingOrg() === null && (
        <p className="text-sm text-gray-700" data-testid="settings.no-org">
          {t('settings.no-org')}
        </p>
      )}
      {wrap(
        cardsOf(ordered).map((group) => {
          const first = group[0]!;
          if (alone) {
            const { id, Component } = first;
            return (
              <section
                key={id}
                id={sectionAnchor(id)}
                className="flex min-w-0 flex-col gap-4"
                aria-label={title}
                data-testid={`settings.${id}`}
              >
                <Component />
              </section>
            );
          }
          if (first.card !== undefined) {
            // one card for the sections that share it: its heading, then each section with its own field label
            const cardId = `settings-card-${first.card.replace(/\W+/g, '-')}`;
            return (
              <section
                key={cardId}
                className={`${CARD}${place(first.id)}`}
                aria-labelledby={cardId}
                data-testid={`settings.card.${first.id}`}
              >
                <div className={CARD_HEAD}>
                  <h2 id={cardId} className={CARD_TITLE}>
                    {t(first.card)}
                  </h2>
                </div>
                {/* the sections side by side from `md` (the design's Interface: Theme beside Language) */}
                <div className={`${CARD_BODY} gap-6 md:grid md:grid-cols-2`}>
                  {group.map(({ id, Component }) => (
                    <div
                      key={id}
                      id={sectionAnchor(id)}
                      className="flex min-w-0 flex-col"
                      data-testid={`settings.${id}`}
                    >
                      <Component />
                    </div>
                  ))}
                </div>
              </section>
            );
          }
          const { id, titleKey, Component, Count, Tools } = first;
          if (first.ownHead === true) {
            return (
              <section
                key={id}
                className={`${CARD}${place(id)}`}
                aria-labelledby={sectionAnchor(id)}
                data-testid={`settings.${id}`}
              >
                <Component />
              </section>
            );
          }
          return (
            <section
              key={id}
              className={`${CARD}${place(id)}`}
              aria-labelledby={sectionAnchor(id)}
              data-testid={`settings.${id}`}
            >
              <div className={CARD_HEAD}>
                <h2 id={sectionAnchor(id)} className={CARD_TITLE}>
                  {t(titleKey)}
                </h2>
                {Count !== undefined && (
                  <span className={COUNT} data-testid={`settings.${id}.count`}>
                    <Count />
                  </span>
                )}
                {Tools !== undefined && (
                  <div className={TOOLS}>
                    <Tools />
                  </div>
                )}
              </div>
              <div className={CARD_BODY}>
                <Component />
              </div>
            </section>
          );
        }),
      )}
    </main>
  );
}

/** The sections in their order, those that share a card (`card`) and stand side by side as one group. */
function cardsOf(sections: readonly SettingsSection[]): SettingsSection[][] {
  const groups: SettingsSection[][] = [];
  for (const section of sections) {
    const last = groups.at(-1);
    if (section.card !== undefined && last !== undefined && last[0]!.card === section.card) last.push(section);
    else groups.push([section]);
  }
  return groups;
}

/** The page "Account and security" (`/settings`); the export the lazy routes load. */
export const AccountPage = () => <SettingsScreen page="account" />;
/** The page "Preferences" (`/settings/preferences`). */
export const PreferencesPage = () => <SettingsScreen page="preferences" />;
/** The page "Connections" (`/settings/connections`). */
export const ConnectionsPage = () => <SettingsScreen page="connections" />;
/** The page "Vault" (`/settings/vault`): the agent vault, a tab of its own as the DFX Work design has it. */
export const VaultPage = () => <SettingsScreen page="vault" />;
/** The page "Manage subscriptions" of the category "AI subscriptions" (`/subscriptions/manage`). */
export const ManagePage = () => <SettingsScreen page="manage" />;
/** The page "Model access" of the category "AI subscriptions" (`/subscriptions/access`). */
export const AccessPage = () => <SettingsScreen page="access" />;
/** The page "Organization skills" of the category "Organization" (`/o/:org/skills`, ADR-433 section 6). */
export const OrgSkillsPage = () => <SettingsScreen page="skills" />;
/** The page "Credit and usage" of the category "Organization" (`/o/:org/billing`). */
export const BillingPage = () => <SettingsScreen page="billing" />;
