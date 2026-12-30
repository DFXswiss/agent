// The open confirmations of steps of the person (ADR-1750 gap G1, feature `step_confirmation`) as the settings section
// "Confirmations" and its list page (`ConfirmationsScreen.tsx`) both show them: the requests of the user's agents - a
// local agent or the hosted orchestrator -, each with the agent, the step in words, its target, the decisive fields of
// its body (what is decided, for example whether a held message is allowed) and when it expires; the person confirms one
// with the passkey (a fresh assertion, as before a further passkey) or declines it. An act on GitHub (ADR-3819) shows
// whole - what, where, the head, the base and every condition passed over -, and the confirmation seals and signs it
// here, because an agent never signs for the person. The list is read page by page, newest first, and again while it is
// open, so a request an agent just made appears without a reload.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { CeremonyCancelled } from '../../../../core/account/ceremony';
import {
  FIELD_WORDS,
  type StepConfirmation,
  type StepField,
  confirmStep,
  declineStep,
  loadConfirmations,
  stepWords,
} from '../../../../core/account/stepConfirmations';
import { loadAgents } from '../../../../core/agents/list';
import { exactTime } from '../../../../core/calm/time';
import { sealAct } from '../../../../core/personacts/acts';
import { NameWithId } from '../../../calm/NameWithId';
import { ListFailed } from '../../../calm/ReadState';
import type { AskedView } from '../../../calm/useHubView';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { usePlacePages } from '../../../lists/PlacePages';
import type { RowProps } from '../../../lists/WindowedList';
import { knownPersonName } from '../../../names/names';
import { AskedActView } from '../../../personacts/AskedActView';
import { reasonText } from '../../../personacts/words';
import { type PagedList, usePagedList } from '../../../screens/members/usePagedList';
import { useDirectory, useOrgView } from '../../../screens/tasks/hooks';
import { useAppEnv } from '../../../shell/context';
import { errorCode } from '../../../shell/errors';

export const CONFIRMATIONS_PATH = '/settings/confirmations';
const REFRESH_MS = 5_000;
const BUTTON =
  'min-h-11 rounded-lg border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 hover:bg-gray-50 disabled:opacity-60';
const PRIMARY = 'min-h-11 rounded-lg bg-blue-700 px-4 text-sm font-medium text-white disabled:opacity-60';

/** The organization a request names in its target. */
const orgOf = (target: string) => /^\/v1\/orgs\/([^/?]+)\//.exec(target)?.[1] ?? '';

/** The account a request makes an admin: its name in that organization when one is known, and always its ID in full,
 *  because a name may be given by somebody else and the person confirms exactly this account. */
function Account({ org, id }: { readonly org: string; readonly id: string }) {
  const { t } = useI18n();
  const directory = useDirectory(org, useOrgView(org).state !== null);
  const name = knownPersonName(t, directory, id);
  return <>{name === undefined ? id : `${name} · ${id}`}</>;
}

/** One request with what its row needs. */
export interface ConfirmationItem {
  readonly row: StepConfirmation;
  /** The agent by its name, as the section "Connected agents" names it. */
  readonly agent: string;
  /** A decision is on its way: no other is taken. */
  readonly busy: boolean;
  readonly onAct: (row: StepConfirmation, confirm: boolean) => void;
}

const confirmationId = (row: StepConfirmation): string => row.id;
export const confirmationKey = (item: ConfirmationItem): string => item.row.id;
export const confirmationAttributes = (item: ConfirmationItem) => ({
  'data-testid': 'confirmations.item',
  'data-confirmation': item.row.id,
});

export function ConfirmationRow({ item }: RowProps<ConfirmationItem>) {
  const { row, agent, busy, onAct } = item;
  const { t, locale } = useI18n();
  const pages = usePlacePages(row.act?.over ?? []);
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const words = (step: StepConfirmation) => {
    const key = stepWords(step);
    return key === undefined ? `${step.method} ${step.route}` : t(`confirmations.step.${key}`);
  };
  const fieldName = (name: string) => (FIELD_WORDS.has(name) ? t(`confirmations.field.${name}`) : name);
  const fieldValue = (value: StepField) => {
    if (value === true) return t('confirmations.value.yes');
    if (value === false) return t('confirmations.value.no');
    return value === null ? t('confirmations.value.empty') : String(value);
  };
  return (
    <div className="flex min-w-0 flex-col gap-2 py-2">
      <p className="text-sm font-medium text-gray-900">{words(row)}</p>
      <p className="flex min-w-0 flex-wrap items-center gap-x-1 text-xs text-gray-700">
        <NameWithId name={agent} id={row.agentId} testId="confirmations.agent">
          {t('confirmations.agent', { agent: agent })}
        </NameWithId>
        <span className="break-all">· {row.target}</span>
      </p>
      {row.act !== null && <AskedActView asked={row.act} pages={pages} />}
      {row.fields.length > 0 && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm" data-testid="confirmations.fields">
          {row.fields.map(([name, value]) => (
            <div key={name} className="contents" data-field={name}>
              <dt className="text-gray-700">{fieldName(name)}</dt>
              <dd className="break-all font-medium text-gray-900">
                {name === 'account' && typeof value === 'string' ? (
                  <Account org={orgOf(row.target)} id={value} />
                ) : (
                  fieldValue(value)
                )}
              </dd>
            </div>
          ))}
        </dl>
      )}
      <p className="text-xs text-gray-500">
        {t('confirmations.expires', { time: exactTime(row.expiresAt, { locale, timeZone }) })}
      </p>
      <div className="flex flex-wrap gap-4">
        <button
          type="button"
          className={PRIMARY}
          onClick={() => onAct(row, true)}
          disabled={busy || !pages.all}
          data-testid="confirmations.confirm"
        >
          {t('confirmations.confirm')}
        </button>
        <button
          type="button"
          className={BUTTON}
          onClick={() => onAct(row, false)}
          disabled={busy}
          data-testid="confirmations.decline"
        >
          {t('confirmations.decline')}
        </button>
      </div>
    </div>
  );
}

/** The open confirmations, `limit` a page, in the view `asked` of the list page, with the decision on each and what came
 *  of the last one. */
export function useConfirmations(limit: number, active = true, asked?: AskedView) {
  const { view, took } = asked ?? {};
  const { app, credentials } = useAppEnv();
  const { t, error } = useI18n();
  const [turn, setTurn] = useState(0);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const read = useCallback(
    async (before: string | null) => {
      const page = await loadConfirmations(app.client, before, limit, view);
      return took?.(page) ?? page;
    },
    [app, limit, view, took],
  );
  const list = usePagedList(read, confirmationId, turn, active);
  const load = useCallback(() => setTurn((value) => value + 1), []);
  useFreshReload(app.store, load, REFRESH_MS);
  // the agents' list is read once when nobody read it yet
  const agents = useStore((state) => state.agents, app.store);
  useEffect(() => {
    if (active && app.store.getState().agents.status === 'idle') void loadAgents(app.tasks);
  }, [app, active]);
  const act = useCallback(
    async (row: StepConfirmation, confirm: boolean) => {
      const request = (method: string, target: string, options?: { body: unknown }) =>
        app.client.request(method, target, options);
      setBusy(true);
      setNotice(null);
      try {
        if (confirm) {
          const place = { org: orgOf(row.target) };
          const sealed = row.act === null ? null : await sealAct(app.tasks, place, row.act.order, row.act);
          if (row.act !== null && sealed === null) {
            setNotice(reasonText(t, 'no_device'));
            setBusy(false);
            return;
          }
          await confirmStep(request, credentials, row.id, sealed);
        } else await declineStep(request, row.id);
        setNotice(confirm ? t('confirmations.confirmed') : t('confirmations.declined'));
      } catch (caught) {
        setNotice(caught instanceof CeremonyCancelled ? t('confirmations.cancelled') : error(errorCode(caught)).title);
      }
      setBusy(false);
      load();
    },
    [app, credentials, t, error, load],
  );
  const { rows } = list;
  const items = useMemo(
    () =>
      (rows ?? []).map((row): ConfirmationItem => ({
        row,
        agent:
          agents.entries?.find((entry) => entry.agentId === row.agentId)?.label?.name ??
          t('confirmations.agent-unknown'),
        busy,
        onAct: (asked, confirm) => void act(asked, confirm),
      })),
    [rows, agents, busy, act, t],
  );
  return { list, items, notice };
}

/** What came of the last decision, and why the list could not be read, with "Try again". */
export function ConfirmationsNotice({
  text,
  list,
}: {
  readonly text: string | null;
  readonly list: PagedList<StepConfirmation>;
}) {
  return (
    <>
      {text !== null && (
        <p role="status" className="text-sm text-gray-700" data-testid="confirmations.notice">
          {text}
        </p>
      )}
      <ListFailed code={list.code} reload={list.reload} testId="confirmations.failed" />
    </>
  );
}
