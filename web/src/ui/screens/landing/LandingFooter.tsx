// The footer of the landing page in the order of dfx.swiss (06-web.md section 2.4a): resources, company and the address
// of DFX AG. Every legal entry links the existing DFX page in the page's language; nothing legal is written here. The
// security page of this platform (section 10.5) is linked as well, like the footer of every other page.
import { Link } from 'react-router-dom';
import type { Locale } from '../../../core/i18n';
import { useI18n } from '../../i18n';

type Entry = { readonly key: string; readonly href: string };

/** The DFX support page in the language `locale` (footer and closing band). */
export const supportUrl = (locale: Locale): string => `https://app.dfx.swiss/support?lang=${locale}`;

/** The external entries of the footer in the language `locale` (links of the footer of dfx.swiss). */
export function footerLinks(locale: Locale): { readonly resources: Entry[]; readonly company: Entry[] } {
  const docs = (page: string) => `https://docs.dfx.swiss/${locale}/${page}.html`;
  return {
    resources: [
      { key: 'brand-kit', href: 'https://github.com/DFXswiss/landing-page/tree/develop/DFX_Brand_Kit' },
      { key: 'github', href: 'https://github.com/DFXswiss/agent' },
      { key: 'support', href: supportUrl(locale) },
      { key: 'status', href: 'https://status.dfx.swiss/' },
    ],
    company: [
      { key: 'imprint', href: docs('imprint') },
      { key: 'privacy', href: docs('privacy') },
      { key: 'disclaimer', href: docs('disclaimer') },
      { key: 'terms', href: docs('tnc') },
      {
        key: 'services',
        href: locale === 'de' ? 'https://dfx.swiss/de/dfx-services-ag.html' : 'https://dfx.swiss/dfx-services-ag.html',
      },
    ],
  };
}

const LINK = 'inline-flex min-h-11 items-center text-gray-100 hover:text-white hover:underline';
const HEADING = 'text-sm font-semibold uppercase tracking-wider text-gray-300';

function Column({ id, children }: { readonly id: string; readonly children: React.ReactNode }) {
  const { t } = useI18n();
  return (
    <nav aria-labelledby={`landing-footer-${id}`} className="flex flex-col gap-1">
      <h2 id={`landing-footer-${id}`} className={HEADING}>
        {t(`landing.footer.${id}`)}
      </h2>
      <ul className="flex flex-col">{children}</ul>
    </nav>
  );
}

export function LandingFooter() {
  const { t, locale } = useI18n();
  const links = footerLinks(locale);
  const item = ({ key, href }: Entry) => (
    <li key={key}>
      <a className={LINK} href={href} data-testid={`landing.footer.${key}`}>
        {t(`landing.footer.${key}`)}
      </a>
    </li>
  );
  return (
    <footer className="bg-dfx-deep text-gray-100" data-testid="landing.footer">
      <div className="mx-auto grid w-full max-w-6xl gap-8 px-4 py-12 sm:grid-cols-2 lg:grid-cols-3">
        <Column id="resources">
          {links.resources.map(item)}
          <li>
            <Link className={LINK} to="/security" data-testid="landing.footer.security">
              {t('landing.footer.security')}
            </Link>
          </li>
        </Column>
        <Column id="company">{links.company.map(item)}</Column>
        <section aria-labelledby="landing-footer-about" className="flex flex-col gap-3">
          <h2 id="landing-footer-about" className={HEADING}>
            {t('landing.footer.about')}
          </h2>
          <address className="not-italic leading-relaxed text-gray-100" data-testid="landing.footer.address">
            {t('landing.footer.company-name')}
            <br />
            {t('landing.footer.street')}
            <br />
            {t('landing.footer.city')}
          </address>
        </section>
      </div>
    </footer>
  );
}
