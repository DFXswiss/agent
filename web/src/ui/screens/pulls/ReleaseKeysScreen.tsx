// Every key the person can approve a production release with (calm pages C4, ADR-1821 section 2):
// `/o/:org/w/:wg/pulls/release-keys`, the page "Show all {n}" of the operator details leads to from the card "Production
// release" and from the release pull request, which show the first ten. In the shared sub-page shell (`FullListPage`): the
// way back to the workgroup's pull requests, what an operator does with the lines behind the (i) of the heading (C15), a
// search over number and fingerprint (which the hub does not store, so the page reads every key, 06-web.md section 12.4),
// and every key of `GET /v1/me/approval-passkeys`, read page by page, in the shared windowed list (list `release.keys`),
// whose further rows come while scrolling: the sign-in passkeys first, with the number, kind, fingerprint and
// allowed-signers line the details show. The quiet button of a row chooses its key for the person's approvals
// (`core/store/slices/approvalKey.ts`): the approval pages, which read ten keys, then offer it first; pressed again it is
// chosen no more. The way back leads to the page whose "Show all" was followed. It is no key administration: nothing here
// creates, removes, renames or signs.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { isPlainObject } from '../../../core/encoding/json';
import { loadEveryKey } from '../../../core/release/approvalKeys';
import { chooseApprovalKey } from '../../../core/store/slices/approvalKey';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { ReadState } from '../../calm/ReadState';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { keyAttributes, KeyRow, type NumberedKey, numberedKey, numberedKeys, QUIET } from '../../release/ApprovalKeys';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import { type PullsScope, ScopeGate } from './parts';
import '../../../core/i18n/lazy/release';

export function ReleaseKeysScreen() {
  return <ScopeGate>{(scope) => <AllKeys scope={scope} />}</ScopeGate>;
}

interface Read {
  readonly answer: readonly NumberedKey[] | null;
  readonly error: string | null;
}

const UNREAD: Read = { answer: null, error: null };
const NO_KEYS: readonly NumberedKey[] = [];

/** A key of the page with whether it is the chosen one, and what its button does. */
interface ChoosableKey extends NumberedKey {
  readonly chosen: boolean;
  readonly onChoose: (item: ChoosableKey) => void;
}

/** One row: the key as the details show it and the button that chooses it for the person's approvals. */
function ChoosableRow({ item }: RowProps<ChoosableKey>) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col">
      <KeyRow item={item} />
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 text-sm text-gray-700">
        <button
          type="button"
          className={QUIET}
          aria-pressed={item.chosen}
          onClick={() => item.onChoose(item)}
          data-testid="release.keys.use"
        >
          {t('release.keys.all.use', { n: item.n })}
        </button>
        {item.chosen && <span data-testid="release.keys.used">{t('release.keys.all.used')}</span>}
      </div>
    </div>
  );
}

/** The page the person came from, as "Show all" names it in the history entry; null for an opened address. */
const cameFrom = (state: unknown): string | null =>
  isPlainObject(state) && typeof state.from === 'string' && /^\/(?!\/)/.test(state.from) ? state.from : null;

/** What the search matches: the key's number and fingerprint. */
const keyText = ({ key, n }: NumberedKey): string => `${n} ${key.fingerprint}`;

function AllKeys({ scope }: { readonly scope: PullsScope }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [read, setRead] = useState<Read>(UNREAD);
  const [attempt, setAttempt] = useState(0);
  const chosen = useStore((state) => state.approvalKey.chosen?.credentialId ?? null, app.store);
  // read once: a search or an order replaces the history entry
  const location = useLocation();
  const [from] = useState(() => cameFrom(location.state));
  const landing = scope.path(scope.wg);
  useEffect(() => {
    let live = true;
    loadEveryKey((method, target, options) => app.client.request(method, target, options)).then(
      ({ keys }) => live && setRead({ answer: numberedKeys(keys), error: null }),
      (caught: unknown) => live && setRead({ answer: null, error: errorCode(caught) }),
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
    const onChoose = ({ key, n, chosen: already }: ChoosableKey) =>
      chooseApprovalKey(app.store, already ? null : { credentialId: key.credentialId, n });
    return (read.answer ?? NO_KEYS).map((item) => ({
      ...item,
      chosen: item.key.credentialId === chosen,
      onChoose,
    }));
  }, [app, read.answer, chosen]);
  const sorts = useMemo<readonly SortDef<ChoosableKey>[]>(
    () => [{ id: 'number', label: t('release.keys.all.sort'), compare: (a, b) => a.n - b.n }],
    [t],
  );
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
      sorts={sorts}
      listId="release.keys"
      items={items}
      getKey={numberedKey}
      Row={ChoosableRow}
      byScroll
      rowAttributes={keyAttributes}
      text={keyText}
      ready={read.answer !== null}
      empty={
        read.answer === null ? (
          <ReadState
            read={{ ...read, reload }}
            failed="release.keys.all.failed"
            loading="release.keys.loading"
            testId="release.keys.all.read"
          />
        ) : (
          <p className="m-0 text-sm text-gray-700" data-testid="release.keys.all.empty">
            {t('release.keys.none')}
          </p>
        )
      }
      testId="release.keys.all"
    />
  );
}
