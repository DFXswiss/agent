// Every open deploy request that waits for the signed-in person in one organization (the sub-page `/o/:org/deploys`,
// right `org:member`; ADR-849 section 7, calm pages ADR-796 C4): the full list whose first ten rows Home and the lists
// "Needs a decision" and "Waiting for me" show (`DeployApprovals.tsx`), in the sub-page shell with the way back to Home,
// a search over the workgroup names and the shared windowed list (`home.deploys`), longest waiting first (the hub's
// order). A row is the row of the overview: it leads to the request's approval page.
import { useCallback } from 'react';
import { useParams } from 'react-router-dom';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { workgroupLabel } from '../tasks/FirstTask';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { type DeployEntry, deployKey, DeployRow, useDeployEntries } from './DeployApprovals';

/** Rows added by a move and the most rows in the DOM (the windows of the other full lists of Home). */
const STEP = 50;
const WINDOW = 200;

const entryText = (entry: DeployEntry): string => entry.wgName;

export function DeploysScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const wgName = useCallback(
    (wg: string) => (state === null ? t('home.deploys.wg.unnamed') : workgroupLabel(t, directory, state, wg)),
    [t, directory, state],
  );
  const entries = useDeployEntries(org, wgName);
  return (
    <FullListPage<DeployEntry>
      title={t('home.deploys.title')}
      back={{ to: `/o/${encodeURIComponent(org)}`, label: t('home.nav') }}
      testId="home.deploys.page"
      searchLabel={t('home.deploys.search')}
      listId="home.deploys"
      items={entries ?? []}
      getKey={deployKey}
      Row={DeployRow}
      text={entryText}
      ready={entries !== null}
      empty={<p className="text-sm text-gray-600">{t('home.deploys.empty')}</p>}
      page={STEP}
      maxRows={WINDOW}
    />
  );
}
