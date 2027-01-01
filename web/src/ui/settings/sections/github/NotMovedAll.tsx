// Every workgroup the own GitHub connection is to be released to again after "Make primary" took the release off and
// could not write it (ADR-636, `core/github/release.ts` `ReleaseNotMoved`): the list page
// `/settings/connections/github?list=release-again` below the page "Connections", whose notice names the first ten. The
// store holds them until the next change of an account or a saved release; without them the page says that none waits.
import '../../../../core/i18n/lazy/github';
import '../../../../core/i18n/lazy/identities';
import { FullListPage } from '../../../calm/FullListPage';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useListSorts } from '../../../screens/task/work/sorts';
import { useAppEnv } from '../../../shell/context';
import { useReleasable, useWorkgroupNames } from '../../ReleaseChoice';

interface Waiting {
  readonly wg: string;
  readonly name: string;
}

const NONE: readonly string[] = [];
const waitingKey = ({ wg }: Waiting): string => wg;
const waitingText = ({ name }: Waiting): string => name;
const waitingAttributes = ({ wg }: Waiting) => ({ 'data-testid': 'github.release-again.item', 'data-wg': wg });

function WaitingRow({ item }: RowProps<Waiting>) {
  return <span className="break-words">{item.name}</span>;
}

export function NotMovedAll() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const notMoved = useStore((state) => state.githubIdentities.notMoved, app.store);
  const releasable = useReleasable();
  const wgs = notMoved?.wgs ?? NONE;
  const name = useWorkgroupNames(
    wgs,
    (wg) => releasable.get(wg),
    (workgroup, org) => t('github.release.workgroup', { workgroup, org }),
  );
  const items = wgs.map((wg): Waiting => ({ wg, name: name(wg) }));
  const sorts = useListSorts(items, waitingKey, { given: { label: t('calm.list.sort.given') }, name: waitingText });
  return (
    <FullListPage<Waiting>
      listId="settings.github"
      title={t('identities.release-again.title')}
      back={{ to: '/settings/connections', label: t('shell.page.connections') }}
      {...(notMoved !== null && {
        intro: <p>{t(notMoved.promoted ? 'identities.release-not-moved' : 'identities.release-not-given-back')}</p>,
      })}
      items={items}
      sorts={sorts}
      getKey={waitingKey}
      Row={WaitingRow}
      rowAttributes={waitingAttributes}
      text={waitingText}
      searchLabel={t('identities.release-again.search')}
      searchPlaceholder={t('identities.release-again.search')}
      empty={<p data-testid="github.release-again.empty">{t('identities.release-again.none')}</p>}
      testId="github.release-again"
    />
  );
}
