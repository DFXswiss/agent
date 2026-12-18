// The sub-navigation of a category (ADR-642, rule E-61): on every page of a category (`NavEntry.category`) a bar with
// its visible pages above the screen, in the look of the light tab bar (`screens/task/Tabs.tsx`); the current page is
// marked. Nothing on a top-level page, and nothing for a category with a single visible page (the main navigation
// leads there already). `:org` is filled with the active org; a page that needs one is left out without it.
import { Link, useLocation } from 'react-router-dom';
import { currentCategory, isCurrent, type NavEntry, navEntries, useNavState } from '../nav';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { TONES } from '../screens/task/Tabs';
import { useAppEnv } from './context';
import { navTarget } from './Nav';

export function CategoryNav({ entries = navEntries() }: { readonly entries?: readonly NavEntry[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { pathname } = useLocation();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const { visible } = useNavState(entries, app.store);
  const found = currentCategory(visible, pathname);
  const pages = (found?.pages ?? []).flatMap((page) => {
    const to = navTarget(page, org);
    return to === null ? [] : [{ page, to }];
  });
  if (found === null || pages.length < 2) return null;
  const look = TONES.light;
  return (
    <nav
      aria-label={t(found.category.labelKey)}
      // the design's tab bar under the header: on the surface, 16 px inset; on a phone it fades out at its right end
      className={`${look.bar} bg-white px-4 max-md:[mask-image:linear-gradient(90deg,#000_calc(100%-48px),transparent)]`}
      data-testid="shell.subnav"
      data-category={found.category.id}
    >
      {pages.map(({ page, to }) => {
        const current = isCurrent(page, pathname);
        return (
          <Link
            key={page.id}
            to={to}
            aria-current={current ? 'page' : undefined}
            className={`${look.tab} ${current ? look.active : look.other}`}
            data-testid={`shell.subnav.${page.id}`}
          >
            {t(page.labelKey)}
          </Link>
        );
      })}
    </nav>
  );
}
