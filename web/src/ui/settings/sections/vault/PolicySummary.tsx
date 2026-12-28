// The policy of a vault item in words, as its details show it (`VaultItem.tsx`); the form is `VaultPolicy.tsx`. It shows
// what the item holds and reads nothing of its own.
import type { Meta } from '../../../../core/vault/items';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../../calm/Overview';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { type UnknownNames, type WorkgroupFormat, WorkgroupLabel } from '../../ReleaseChoice';
import { WORKGROUPS_PATH } from './paths';
import { CopyIds, useOrgOf, useWorkgroupTexts } from './VaultPolicy';

/** A workgroup of a policy with what its label needs. */
interface PolicyWorkgroupItem {
  readonly wg: string;
  readonly org: string | undefined;
  readonly format: WorkgroupFormat;
  readonly unknown: UnknownNames;
}

const workgroupKey = (item: PolicyWorkgroupItem): string => item.wg;

function PolicyWorkgroup({ item }: RowProps<PolicyWorkgroupItem>) {
  return <WorkgroupLabel org={item.org} wg={item.wg} format={item.format} unknown={item.unknown} />;
}

/** The policy in words (the first ten workgroups by name with a link to all of them, the named tasks by their IDs on
 *  demand, the tools by name). An empty list is no list to show: the hub lets no workgroup, no task or no tool use the
 *  item (03-api), and the summary says so. */
export function PolicySummary({ meta }: { readonly meta: Pick<Meta, 'id' | 'org' | 'policy'> }) {
  const { t } = useI18n();
  const orgOf = useOrgOf(meta);
  const texts = useWorkgroupTexts();
  const { policy } = meta;
  return (
    <div className="flex flex-col gap-1" data-testid="vault.policy.summary">
      {policy.wgs.length === 0 ? (
        <p>{t('vault-view.policy.nowhere')}</p>
      ) : (
        <Overview
          more={policy.wgs.length > OVERVIEW_LIMIT}
          allTo={WORKGROUPS_PATH}
          filters={{ item: meta.id }}
          testId="vault.policy.workgroups"
        >
          <div>
            <p>{t('vault-view.policy.wgs')}</p>
            <OverviewList
              items={policy.wgs.map((wg) => ({ wg, org: orgOf(wg), ...texts }))}
              getKey={workgroupKey}
              Row={PolicyWorkgroup}
              label={t('vault-view.policy.wgs')}
              framed={false}
              testId="vault.policy.workgroups.list"
            />
          </div>
        </Overview>
      )}
      {policy.tasks === null ? (
        <p>{t('vault-view.policy.every-task')}</p>
      ) : policy.tasks.length === 0 ? (
        <p data-testid="vault.policy.no-task">{t('vault-view.policy.no-task')}</p>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <p>{t('vault-view.policy.tasks')}</p>
          <CopyIds ids={policy.tasks} label={t('vault-view.policy.tasks.copy')} testId="vault.policy.task-ids" />
        </div>
      )}
      {policy.tools?.length === 0 ? (
        <p data-testid="vault.policy.no-tool">{t('vault-view.policy.no-tool')}</p>
      ) : (
        <p>
          {policy.tools === null
            ? t('vault-view.policy.every-tool')
            : t('vault-view.policy.tools', {
                tools: policy.tools.map((tool) => t(`vault-view.tool.${tool}`)).join(', '),
              })}
        </p>
      )}
    </div>
  );
}
