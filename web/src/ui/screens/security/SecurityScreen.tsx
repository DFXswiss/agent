// Security page (06-web.md section 10.5, anonymous): the build hash (SHA-256 of the delivered `build-manifest.json`),
// version and commit, the fingerprint of the compiled platform root key (grouped hex; a manifest naming another key is
// flagged), the hub key ID, and plain explanations: what the hub sees and cannot see (04-crypto.md section 7), that
// end-to-end encryption in the browser depends on the delivered JavaScript and how to compare the build hash with the
// published one (04-crypto.md section 9), and that execution devices process the plaintext of their workgroups. Each
// part is a card of the DFX Work design; what the hub sees and cannot see are the rows of a card.
import '../../../core/i18n/lazy/security';
import { type ReactNode, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { type BuildInfo, groupHex, loadBuild, rootKeyFingerprint } from './build';
import { PAGE, PageHead } from '../../calm/Page';
import { BUTTON, CARD, CARD_BODY, CARD_HEAD, CARD_TITLE } from '../task/look';

const SEES = ['ids', 'logs', 'passkeys', 'headers', 'states', 'operations', 'metrics', 'notifications', 'audit'];
const HIDDEN = ['content', 'names', 'codes', 'keys', 'credentials'];

type Loaded<T> = { readonly status: 'loading' } | { readonly status: 'done'; readonly value: T };

/** A fact of the build: the label in a 160 px column (above the value on a phone), the value in mono. */
function Fact({
  label,
  testId,
  children,
}: {
  readonly label: string;
  readonly testId: string;
  readonly children: ReactNode;
}) {
  return (
    <div className="grid min-w-0 gap-1 border-b border-gray-200 py-2 last:border-b-0 md:grid-cols-[160px_minmax(0,1fr)] md:gap-4">
      <dt className="text-sm text-gray-600">{label}</dt>
      <dd className="min-w-0 break-all font-mono text-xs text-gray-700" data-testid={testId}>
        {children}
      </dd>
    </div>
  );
}

/** A card of the page: its title in the head; what the hub sees or cannot see as the rows of the design's card table
 *  (the sentence that leads into the list stays its name for screen readers), every other card its text. */
function Explained(props: { readonly id: string; readonly items?: readonly string[]; readonly children?: ReactNode }) {
  const { id, items } = props;
  const { t } = useI18n();
  return (
    <section className={CARD} aria-labelledby={`security-${id}`} data-testid={`security.${id}`}>
      <div className={CARD_HEAD}>
        <h2 id={`security-${id}`} className={CARD_TITLE}>
          {t(`security.${id}.title`)}
        </h2>
      </div>
      {items === undefined ? (
        <div className={CARD_BODY}>
          <p className="text-sm text-gray-700">{t(`security.${id}.body`)}</p>
          {props.children}
        </div>
      ) : (
        <ul className="flex flex-col border-t border-gray-200" aria-label={t(`security.${id}.body`)}>
          {items.map((item) => (
            <li key={item} className="border-b border-gray-200 px-4 py-3 text-sm text-gray-900 last:border-b-0">
              {t(`security.${id}.${item}`)}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function SecurityScreen() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [build, setBuild] = useState<Loaded<BuildInfo | null>>({ status: 'loading' });
  const [fingerprint, setFingerprint] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    void loadBuild(app.fetch).then((value) => live && setBuild({ status: 'done', value }));
    void rootKeyFingerprint(app.config.platform_root_key).then((value) => live && setFingerprint(value));
    return () => {
      live = false;
    };
  }, [app]);
  const info = build.status === 'done' ? build.value : null;
  const pending = build.status === 'loading' ? t('security.loading') : t('security.unavailable');
  const mismatch = info !== null && fingerprint !== null && info.rootKeyFingerprint !== fingerprint;
  return (
    <main className={PAGE} data-testid="security.screen">
      <PageHead title={t('security.title')} testId="security.head" />
      <section className={CARD} aria-labelledby="security-build" data-testid="security.build">
        <div className={CARD_HEAD}>
          <h2 id="security-build" className={CARD_TITLE}>
            {t('security.build.title')}
          </h2>
        </div>
        <div className={CARD_BODY}>
          <dl className="flex min-w-0 flex-col">
            <Fact label={t('security.build.hash')} testId="security.build-hash">
              {info === null ? pending : groupHex(info.hash)}
            </Fact>
            <Fact label={t('security.build.version')} testId="security.version">
              {info === null ? pending : info.version}
            </Fact>
            <Fact label={t('security.build.commit')} testId="security.commit">
              {info === null ? pending : info.commit}
            </Fact>
            <Fact label={t('security.build.root-key')} testId="security.root-key">
              {fingerprint === null ? t('security.loading') : groupHex(fingerprint)}
            </Fact>
            <Fact label={t('security.build.hub-key')} testId="security.hub-key">
              {app.config.hub_key.id}
            </Fact>
          </dl>
          {mismatch && (
            <p role="alert" className="text-sm font-semibold text-red-800" data-testid="security.root-key.mismatch">
              {t('security.build.mismatch')}
            </p>
          )}
          <p className="text-xs text-gray-500" data-testid="security.compare">
            {t('security.build.compare')}
          </p>
        </div>
      </section>
      <Explained id="sees" items={SEES} />
      <Explained id="hidden" items={HIDDEN} />
      <Explained id="javascript" />
      <Explained id="devices" />
      <Explained id="community">
        <Link className={`${BUTTON} self-start`} to="/community" data-testid="security.community.open">
          {t('security.community.open')}
        </Link>
      </Explained>
    </main>
  );
}
