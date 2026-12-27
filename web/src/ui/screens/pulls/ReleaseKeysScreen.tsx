// Every key the person can approve a production release with (calm pages C4, ADR-1821 section 2):
// `/o/:org/w/:wg/pulls/release-keys`, the page "Show all" of the operator details leads to from the card "Production
// release" and from the release pull request, which show the first ten. In the shared sub-page shell (`FullListPage`): the
// way back to the workgroup's pull requests, what an operator does with the lines behind the (i) of the heading (C15), a
// search over the fingerprint (which the hub does not store, so the page reads every key, 06-web.md section 12.4),
// the order (the hub's, or by fingerprint) and every key of `GET /v1/me/approval-passkeys`, read page by page, in the
// shared windowed list (list `release.keys`), whose further rows come while scrolling: the sign-in passkeys first, with
// the kind, fingerprint and allowed-signers line the details show. While further pages are read the page says how many
// keys it has read so far; without a usable key it says why with the sentence of the approval pages (`noKeyReason`).
// The quiet button of a row chooses its key for the person's approvals (`core/store/slices/approvalKey.ts`): the
// approval pages, which read ten keys, then offer it first; pressed again it is chosen no more. The way back leads to
// the page whose "Show all" was followed. It is no key administration: nothing here creates, removes, renames or signs.
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { isPlainObject } from '../../../core/encoding/json';
import { formatNumber } from '../../../core/i18n';
import { type ApprovalKey, type ApprovalKeys, loadEveryKey } from '../../../core/release/approvalKeys';
import { chooseApprovalKey } from '../../../core/store/slices/approvalKey';
import { FullListPage } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { ReadState } from '../../calm/ReadState';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { keyAttributes, KeyRow, keySorts, noKeyReason, QUIET } from '../../release/ApprovalKeys';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import { type PullsScope, ScopeGate } from './parts';
import '../../../core/i18n/lazy/release';

export function ReleaseKeysScreen() {
  return <ScopeGate>{(scope) => <AllKeys scope={scope} />}</ScopeGate>;
}

interface Read {
  readonly answer: ApprovalKeys | null;
  readonly error: string | null;
  /** How many keys are read so far while further pages follow; 0 before the first page. */
  readonly count: number;
}

const UNREAD: Read = { answer: null, error: null, count: 0 };
const NO_KEYS: readonly ApprovalKey[] = [];

/** A key of the page with whether it is the chosen one, and what its button does. */
interface ChoosableKey {
  readonly key: ApprovalKey;
  readonly chosen: boolean;
  readonly onChoose: (item: ChoosableKey) => void;
}

/** One row: the key as the details show it and the button that chooses it for the person's approvals. */
function ChoosableRow({ item }: RowProps<ChoosableKey>) {
  const { t } = useI18n();
  const fingerprintId = useId();
  return (
    <div className="flex min-w-0 flex-col">
      <KeyRow item={item.key} fingerprintId={fingerprintId} />
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 text-sm text-gray-700">
        <button
          type="button"
          className={QUIET}
          aria-pressed={item.chosen}
          aria-describedby={fingerprintId}
          onClick={() => item.onChoose(item)}
          data-testid="release.keys.use"
        >
          {t('release.keys.all.use')}
        </button>
        {item.chosen && <span data-testid="release.keys.used">{t('release.keys.all.used')}</span>}
      </div>
    </div>
  );
}

/** The page the person came from, as "Show all" names it in the history entry; null for an opened address. */
const cameFrom = (state: unknown): string | null =>
  isPlainObject(state) && typeof state.from === 'string' && /^\/(?!\/)/.test(state.from) ? state.from : null;

const itemId = ({ key }: ChoosableKey): string => key.credentialId;
const itemAttributes = ({ key }: ChoosableKey) => keyAttributes(key);
/** What the search matches: the key's fingerprint. */
const keyText = ({ key }: ChoosableKey): string => key.fingerprint;

function AllKeys({ scope }: { readonly scope: PullsScope }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const [read, setRead] = useState<Read>(UNREAD);
  const [attempt, setAttempt] = useState(0);
  const chosen = useStore((state) => state.approvalKey.chosen, app.store);
  // read once: a search replaces the history entry
  const location = useLocation();
  const [from] = useState(() => cameFrom(location.state));
  const landing = scope.path(scope.wg);
  useEffect(() => {
    let live = true;
    loadEveryKey(
      (method, target, options) => app.client.request(method, target, options),
      (count) => live && setRead({ ...UNREAD, count }),
    ).then(
      (answer) => live && setRead({ ...UNREAD, answer }),
      (caught: unknown) => live && setRead({ ...UNREAD, error: errorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [app, attempt]);
  const reload = useCallback(() => {
    setRead(UNREAD);
    setAttempt((value) => value + 1);
  }, []);
  const items = useMemo<readonly ChoosableKey[]>(() => {
    const onChoose = ({ key, chosen: already }: ChoosableKey) =>
      chooseApprovalKey(app.store, already ? null : key.credentialId);
    return (read.answer?.keys ?? NO_KEYS).map((key) => ({ key, chosen: key.credentialId === chosen, onChoose }));
  }, [app, read.answer, chosen]);
  const sorts = useMemo(() => keySorts(t, locale, keyText), [t, locale]);
  return (
    <FullListPage<ChoosableKey>
      title={t('release.keys.all.title')}
      back={
        from === null || from.split('?')[0] === landing
          ? { to: from ?? landing, label: t('pulls.all.back') }
          : { to: from, label: t('release.keys.all.back') }
      }
      info={
        <Info topic={t('release.keys.all.title')} testId="release.keys.all.info">
          {t('release.keys.allowlist')}
        </Info>
      }
      searchLabel={t('release.keys.all.search')}
      searchPlaceholder={t('release.keys.all.search')}
      listId="release.keys"
      items={items}
      getKey={itemId}
      Row={ChoosableRow}
      byScroll
      rowAttributes={itemAttributes}
      text={keyText}
      sorts={sorts}
      ready={read.answer !== null}
      empty={
        read.answer === null ? (
          <ReadState
            read={{ answer: null, error: read.error, reload }}
            failed="release.keys.all.failed"
            loading={read.count > 0 ? 'release.keys.loading.read' : 'release.keys.loading'}
            loadingParams={{ count: formatNumber(read.count, locale) }}
            testId="release.keys.all.read"
          />
        ) : (
          <p className="m-0 text-sm text-gray-700" data-testid="release.keys.all.empty">
            {t(noKeyReason(read.answer.signInUnusable))}
          </p>
        )
      }
      testId="release.keys.all"
    />
  );
}
