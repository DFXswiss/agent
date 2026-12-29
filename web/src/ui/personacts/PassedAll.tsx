// Everything one act of a person passed over (ADR-3726; calm pages C4), on the sub-page of the pull request's page
// (`/github/:owner/:repo/pull/:number/all?list=passed&org=&act=`), whose section shows the first ten below the act
// (`PersonActs.tsx`): every one, in the hub's order or by the words (`?sort=`), with a search over them. The hub names
// the newest ten acts, so an older one, like an address without a valid organization or act, has no conditions here.
import '../../core/i18n/lazy/acts';
import '../../core/i18n/lazy/pulls';
import { useCallback, useMemo } from 'react';
import { type PullRef, pullLabel } from '../../core/pulls/address';
import { ACT_KEY, deepLinkPath } from '../../core/pulls/deeplink';
import { loadActs } from '../../core/personacts/acts';
import { isUuid } from '../../core/records/model';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { asGiven, byText } from '../calm/orders';
import { useQueryParam } from '../calm/useQuery';
import { useI18n } from '../i18n';
import { useHubPages } from '../merges/pages';
import { ListState } from '../merges/parts';
import { useAppEnv } from '../shell/context';
import { conditionAttributes, conditionKey, ConditionRow, reasonText } from './words';

export function PassedAll({ pull }: { readonly pull: PullRef }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const [org] = useQueryParam('org');
  const [act] = useQueryParam(ACT_KEY);
  const known = isUuid(org) && isUuid(act);
  const read = useHubPages<{ readonly codes: readonly string[]; readonly next: null }>(
    `passed ${org} ${act}`,
    known
      ? async () => {
          const answer = await loadActs(app.tasks, org, pull);
          return { codes: answer?.newest.find(({ id }) => id === act)?.passed_over ?? [], next: null };
        }
      : null,
  );
  const text = useCallback((code: string) => reasonText(t, code), [t]);
  const sorts = useMemo<readonly SortDef<string>[]>(
    () => [
      { id: 'given', label: t('acts.passed.all.sort.given'), compare: asGiven },
      { id: 'name', label: t('acts.passed.all.sort.name'), compare: byText(text, locale) },
    ],
    [t, text, locale],
  );
  const name = pullLabel(pull);
  return (
    <FullListPage<string>
      title={t('acts.passed.all.title', { name })}
      back={{ to: deepLinkPath(pull), label: t('pulls.deeplink.all.back', { name }) }}
      listId="pulls.deeplink"
      items={read.pages[0]?.codes ?? []}
      getKey={conditionKey}
      Row={ConditionRow}
      rowAttributes={conditionAttributes}
      text={text}
      searchLabel={t('acts.passed.all.search')}
      searchPlaceholder={t('acts.passed.all.search')}
      sorts={sorts}
      ready={read.status === 'ready'}
      testId="acts.passed.all"
      empty={
        <ListState
          on
          read={known ? read : { status: 'ready', code: null }}
          words={{ loading: 'pulls.deeplink.loading', failed: 'acts.failed', none: 'acts.passed.none' }}
          testId="acts.passed.all"
        />
      }
    />
  );
}
