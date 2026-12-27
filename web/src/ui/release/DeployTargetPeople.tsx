// The list page of the people to ask of one deploy target (ADR-849 section 4;
// `/o/:org/w/:wg/settings/deploy-targets/:target/people`), whose row in the settings of the workgroup and in the list
// of the targets shows the first ten: every person (at most 20), by name with a search. The page changes nothing; the
// people are changed at the target's row.
import { useCallback, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { type DeployTarget, loadTarget } from '../../core/deploy/targets';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { asGiven, byText } from '../calm/orders';
import { useI18n } from '../i18n';
import { useHubPages } from '../merges/pages';
import { ListState } from '../merges/parts';
import { knownPersonName } from '../names/names';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { askKey, type AskPerson, AskRow, TargetName, targetsPath } from './DeployTargetsSection';
import '../../core/i18n/lazy/release';

export function DeployTargetPeopleScreen() {
  const { org, wg, target } = useParams() as { readonly org: string; readonly wg: string; readonly target: string };
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const { state: log } = useOrgView(org);
  const directory = useDirectory(org, true);
  const read = useHubPages<{ readonly target: DeployTarget; readonly next: null }>(
    `${org} ${wg} ${target}`,
    log === null ? null : async () => ({ target: await loadTarget(app.tasks, org, wg, target), next: null }),
  );
  const found = read.pages[0]?.target ?? null;
  const items = (found?.ask ?? []).map((id): AskPerson => ({ org, id }));
  const text = useCallback(({ id }: AskPerson) => knownPersonName(t, directory, id) ?? id, [t, directory]);
  const sorts = useMemo<readonly SortDef<AskPerson>[]>(
    () => [
      { id: 'given', label: t('release.targets.ask.sort.given'), compare: asGiven },
      {
        id: 'name',
        label: t('calm.list.sort.name'),
        compare: byText(({ id }) => knownPersonName(t, directory, id) ?? '', locale),
      },
    ],
    [t, directory, locale],
  );
  return (
    <FullListPage<AskPerson>
      title={t('release.targets.ask')}
      back={{ to: targetsPath(org, wg), label: t('release.targets.title') }}
      listId="deploy.people"
      items={items}
      getKey={askKey}
      Row={AskRow}
      text={text}
      searchLabel={t('release.targets.ask.search')}
      searchPlaceholder={t('release.targets.ask.search')}
      {...(found !== null && {
        intro: (
          <p className="m-0 text-sm text-gray-700">
            <TargetName target={found} testId="release.targets.people.target" />
          </p>
        ),
      })}
      sorts={sorts}
      ready={read.status === 'ready'}
      testId="release.targets.people"
      empty={
        <ListState
          on
          read={read}
          words={{
            loading: 'release.targets.loading',
            failed: 'release.targets.failed',
            none: 'release.targets.ask.none',
          }}
          testId="release.targets.people"
        />
      }
    />
  );
}
