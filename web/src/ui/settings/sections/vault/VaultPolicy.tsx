// The policy of a vault item (ADR-101 decision 4, ADR-904 decision 13): the workgroups whose tasks may use it, the tasks
// (every task of those workgroups, or the named ones) and the tools (every tool, or the chosen ones). The hub decides
// and checks again at every use: a personal item serves only the user's own tasks in workgroups of the user's private
// organization where the user alone writes and no write release to support exists; a tool that reaches a work or test
// VM needs the release for one task as well (`VaultVm`). A refusal is shown with its reason.
import { useState } from 'react';
import { ORG, WG } from '../../../../core/log/state';
import { requestErrorCode } from '../../../../core/requests/client';
import {
  CRED,
  type Meta,
  setPolicy,
  TOOLS,
  type VaultEntry,
  type VaultTool,
  VM_TOOLS,
} from '../../../../core/vault/items';
import { CopyButton } from '../../../calm/CopyButton';
import { Info } from '../../../calm/Info';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../../calm/Overview';
import { useI18n } from '../../../i18n';
import { CheckPicker } from '../../../lists/CheckPicker';
import type { RowProps } from '../../../lists/WindowedList';
import { useOrgView } from '../../../screens/tasks/hooks';
import { useAppEnv } from '../../../shell/context';
import {
  type UnknownNames,
  useReleasable,
  useWorkgroupNames,
  type WorkgroupFormat,
  WorkgroupLabel,
} from '../../ReleaseChoice';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';
import { WORKGROUPS_PATH } from './paths';

/** The task IDs of their text: one per line (or separated by spaces or commas). */
export const idsOf = (text: string): string[] => text.split(/[\s,]+/).filter((id) => id !== '');

/** How long "Copied" stays beside the control. */
const COPIED_MS = 3000;

/** The IDs the hub stores - the named tasks of a policy, the confirmed sessions of a release - on demand only, by the
 *  shared copy control (ADR-796 C9: an ID is never on the page), one per line. The view counts none of them
 *  (CONTRIBUTING.md, "The frontend shows what the database holds"). Without an ID there is no control: it would copy
 *  an empty text. */
export function CopyIds({
  ids,
  label,
  testId,
}: {
  readonly ids: readonly string[];
  readonly label: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  if (ids.length === 0) return null;
  return (
    <CopyButton
      text={ids.join('\n')}
      label={label}
      status={{ copied: t('vault-view.copy.copied'), failed: t('vault-view.copy.failed') }}
      resetMs={COPIED_MS}
      className={BUTTON}
      testId={testId}
    />
  );
}

/** The organization whose directory names a workgroup of the item's policy: the item's own for a workgroup or
 *  organization collection (the hub takes only workgroups of it, `agent_hub.vault.store.check_policy`), for a personal
 *  item (which has none) the one the user can release the workgroup in (undefined outside it). */
export function useOrgOf(meta: Pick<Meta, 'org'>): (wg: string) => string | undefined {
  const releasable = useReleasable();
  return (wg) => meta.org ?? releasable.get(wg);
}

/** The texts of the shared `WorkgroupLabel` for a policy's workgroups: named from the directory of their organization
 *  (`useOrgOf`) - also a workgroup the user has no explicit access to (an organization's admin, an archived workgroup) -
 *  and in words until the names are read or when the organization is not known, never a part of an ID (ADR-796 C9). */
export function useWorkgroupTexts(): { readonly format: WorkgroupFormat; readonly unknown: UnknownNames } {
  const { t } = useI18n();
  return {
    format: (workgroup, org) => t('vault-view.workgroup', { workgroup, org }),
    unknown: { workgroup: t('vault-view.collection.unnamed-wg'), org: t('vault-view.workgroup.unnamed-org') },
  };
}

/** The workgroups the policy form offers, by the collection's rule (`agent_hub.vault.store.check_policy`): a workgroup
 *  collection only its own workgroup, an organization's collection the active workgroups of that organization, a
 *  personal item the workgroups the user can release to (the hub checks decision 13 on save); the ones the policy names
 *  already stay, so they can be switched off. */
export function policyChoices(
  meta: Pick<Meta, 'scope' | 'scopeId' | 'policy'>,
  releasable: readonly string[],
  orgWorkgroups: readonly string[],
): string[] {
  const allowed = meta.scope === WG ? [meta.scopeId] : meta.scope === ORG ? orgWorkgroups : releasable;
  return [...new Set([...allowed, ...meta.policy.wgs])];
}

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

export function VaultPolicy({
  item,
  onSaved,
  onClose,
}: {
  readonly item: VaultEntry;
  readonly onSaved: () => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const releasable = useReleasable();
  const orgOf = useOrgOf(item.meta);
  const texts = useWorkgroupTexts();
  const orgState = useOrgView(item.meta.org ?? '').state;
  const orgWorkgroups = orgState === null ? [] : [...orgState.workgroups.keys()].filter((wg) => orgState.writable(wg));
  const { policy } = item.meta;
  const shown = policyChoices(item.meta, [...releasable.keys()], orgWorkgroups);
  const name = useWorkgroupNames(shown, orgOf, texts.format, texts.unknown);
  const [wgs, setWgs] = useState<readonly string[]>(policy.wgs);
  const [anyTask, setAnyTask] = useState(policy.tasks === null);
  const [tasks, setTasks] = useState((policy.tasks ?? []).join('\n'));
  const [anyTool, setAnyTool] = useState(policy.tools === null);
  const [tools, setTools] = useState<readonly VaultTool[]>(policy.tools ?? []);
  const [state, setState] = useState<{ kind: 'idle' | 'saving' } | { kind: 'error'; code: string }>({ kind: 'idle' });
  const toggle = <T,>(list: readonly T[], value: T): T[] =>
    list.includes(value) ? list.filter((other) => other !== value) : [...list, value];
  const save = async () => {
    setState({ kind: 'saving' });
    try {
      await setPolicy(app.tasks, item.meta.id, {
        wgs,
        tasks: anyTask ? null : idsOf(tasks),
        tools: anyTool ? null : tools,
      });
      onSaved();
    } catch (error) {
      setState({ kind: 'error', code: requestErrorCode(error) });
    }
  };
  return (
    <div className="flex flex-col gap-4 rounded-lg border border-gray-200 p-4" data-testid="vault.policy">
      <fieldset className="flex flex-col gap-1">
        <legend className="flex items-center gap-x-1 font-medium">
          <span>{t('vault-view.policy.wgs.label')}</span>
          {item.meta.scope === CRED && (
            <Info topic={t('vault-view.policy.wgs.label')} testId="vault.policy.personal">
              {t('vault-view.policy.personal')}
            </Info>
          )}
        </legend>
        {shown.length === 0 && <p data-testid="vault.policy.no-wgs">{t('vault-view.policy.no-wgs')}</p>}
        <CheckPicker
          options={shown.map((wg) => ({ id: wg, name: name(wg) }))}
          chosen={wgs}
          onToggle={(wg) => setWgs(toggle(wgs, wg))}
          attributes={(wg) => ({ 'data-testid': `vault.policy.wg.${wg}` })}
          testId="vault.policy.wgs"
          label={t('lists.picker.workgroups')}
        />
      </fieldset>
      <fieldset className="flex flex-col gap-1">
        <legend className="font-medium">{t('vault-view.policy.tasks.label')}</legend>
        <label className="flex min-h-11 items-center gap-2">
          <input
            type="checkbox"
            checked={anyTask}
            onChange={() => setAnyTask(!anyTask)}
            data-testid="vault.policy.any-task"
          />
          {t('vault-view.policy.every-task')}
        </label>
        {!anyTask && (
          <label className="flex flex-col gap-1">
            <span>{t('vault-view.policy.task-ids')}</span>
            <textarea
              className="min-h-20 rounded-[10px] border border-gray-300 bg-white px-4 py-2 font-mono text-sm"
              value={tasks}
              onChange={(event) => setTasks(event.target.value)}
              data-testid="vault.policy.tasks"
            />
          </label>
        )}
      </fieldset>
      <fieldset className="flex flex-col gap-1">
        <legend className="font-medium">{t('vault-view.policy.tools.label')}</legend>
        <label className="flex min-h-11 items-center gap-2">
          <input
            type="checkbox"
            checked={anyTool}
            onChange={() => setAnyTool(!anyTool)}
            data-testid="vault.policy.any-tool"
          />
          {t('vault-view.policy.every-tool')}
        </label>
        {!anyTool &&
          TOOLS.map((tool) => (
            <label key={tool} className="flex min-h-11 items-center gap-2">
              <input
                type="checkbox"
                checked={tools.includes(tool)}
                onChange={() => setTools(toggle(tools, tool))}
                data-testid={`vault.policy.tool.${tool}`}
              />
              {t(`vault-view.tool.${tool}`)}
              {VM_TOOLS.includes(tool) && (
                <span className="text-sm text-gray-600">{t('vault-view.tool.needs-vm')}</span>
              )}
            </label>
          ))}
      </fieldset>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className={PRIMARY}
          disabled={state.kind === 'saving'}
          onClick={() => void save()}
          data-testid="vault.policy.save"
        >
          {t('vault-view.policy.save')}
        </button>
        <button type="button" className={BUTTON} onClick={onClose} data-testid="vault.policy.cancel">
          {t('vault-view.cancel')}
        </button>
      </div>
      {state.kind === 'error' && (
        <p role="alert" data-testid="vault.policy.failed" data-code={state.code}>
          {t('vault-view.save-failed', { reason: reason(state.code) })}
        </p>
      )}
    </div>
  );
}
