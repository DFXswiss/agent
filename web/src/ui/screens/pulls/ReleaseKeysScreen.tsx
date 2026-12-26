// Every key the person can approve a production release with (calm pages C4, ADR-1821 section 2):
// `/o/:org/w/:wg/pulls/release-keys`, the page "Show all {n}" of the operator details leads to from the card "Production
// release" and from the release pull request, which show the first ten. In the shared sub-page shell (`FullListPage`): the
// way back to the workgroup's pull requests, what an operator does with the lines, a search over number and fingerprint,
// and every key of `GET /v1/me/approval-passkeys` in the shared windowed list (list `release.keys`), the sign-in passkeys
// first, with the number, kind, fingerprint and allowed-signers line the details show. It is no key administration:
// nothing here creates, removes, renames or signs.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { loadApprovalKeys } from '../../../core/release/approvalKeys';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { ReadState } from '../../calm/ReadState';
import { useI18n } from '../../i18n';
import { keyAttributes, KeyRow, type NumberedKey, numberedKey, numberedKeys } from '../../release/ApprovalKeys';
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

/** What the search matches: the key's number and fingerprint. */
const keyText = ({ key, n }: NumberedKey): string => `${n} ${key.fingerprint}`;

function AllKeys({ scope }: { readonly scope: PullsScope }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [read, setRead] = useState<Read>(UNREAD);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    loadApprovalKeys((method, target, options) => app.client.request(method, target, options)).then(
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
  const sorts = useMemo<readonly SortDef<NumberedKey>[]>(
    () => [{ id: 'number', label: t('release.keys.all.sort'), compare: (a, b) => a.n - b.n }],
    [t],
  );
  return (
    <FullListPage<NumberedKey>
      title={t('release.keys.all.title')}
      back={{ to: scope.path(scope.wg), label: t('pulls.all.back') }}
      intro={<p className="m-0 text-sm text-gray-700">{t('release.keys.allowlist')}</p>}
      searchLabel={t('release.keys.all.search')}
      searchPlaceholder={t('release.keys.all.search')}
      sorts={sorts}
      listId="release.keys"
      items={read.answer ?? NO_KEYS}
      getKey={numberedKey}
      Row={KeyRow}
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
