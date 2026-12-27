// The device dialogs (06-web.md section 7.3): assign a platform device (a workgroup or the whole organization, then the
// candidates the verified platform log certifies – for the organization those of the default workgroup –, in a
// searchable picker that renders a bounded number of them and reads the hub's further pages while its search finds
// fewer; others are shown as not certified and cannot be chosen), assign an org device to a further workgroup (every writable workgroup, ADR-058: key holders
// deliver what the admin does not hold) or the whole organization, assign a listed device to the whole organization
// (ADR-075 section 5, with the plain statement of what the device receives), and rename. Each runs through the
// confirmation dialog with the batch progress of the member screen.
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/lists';
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import type { OrgState } from '../../../core/log/state';
import { keyRing } from '../../../core/org/batch';
import {
  assignableWorkgroups,
  assignDevice,
  canAssignToOrg,
  type CandidateRow,
  deviceLabel,
  type DeviceRow,
  loadCandidates,
  renameDevice,
  WHOLE_ORG,
} from '../../../core/org/devices';
import type { Directory } from '../../../core/tasks/directory';
import { useI18n } from '../../i18n';
import type { ListPaging } from '../../../core/lists/window';
import { Picker, PICKER_LIMIT, useMatches } from '../../lists/Picker';
import { PickerSelect } from '../../lists/PickerSelect';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { ActionDialog } from '../members/ActionDialog';
import { usePagedList } from '../members/usePagedList';
import { wholeGib } from './Capacity';
import { useCapacityText } from './CapacityBadge';
import { deviceName } from './parts';
import { NoName } from '../../names/names';
import '../../../core/i18n/lazy/names';

function WorkgroupSelect(props: {
  readonly choices: readonly string[];
  readonly value: string;
  readonly onChange: (wg: string) => void;
  readonly directory: Directory;
  readonly testId: string;
  /** Offer "Whole organization" (value `WHOLE_ORG`) after the workgroups. */
  readonly org?: boolean;
  /** `data-testid` of the label (it leads to the select). */
  readonly labelTestId?: string;
}) {
  const { t } = useI18n();
  const id = useId();
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} data-testid={props.labelTestId}>
        {t(props.org === true ? 'devices.assign.scope' : 'devices.assign.workgroup')}
      </label>
      <PickerSelect
        id={id}
        className="min-h-11 rounded border border-gray-300 px-2"
        options={[
          ...props.choices.map((wg) => ({
            value: wg,
            label: props.directory.workgroups.get(wg) ?? t('devices.wg.unnamed'),
          })),
          ...(props.org === true ? [{ value: WHOLE_ORG, label: t('devices.whole-org') }] : []),
        ]}
        value={props.value}
        onChange={props.onChange}
        testId={props.testId}
      />
    </div>
  );
}

/** What a device given to the whole organization receives (06-web.md section 7.3, said plainly). */
export function OrgNotice() {
  const { t } = useI18n();
  return (
    <p
      className="rounded-lg border border-amber-300 bg-amber-50 p-4 text-amber-950"
      data-testid="devices.assign.org-notice"
    >
      {t('devices.org-notice')}
    </p>
  );
}

const candidateKey = (row: CandidateRow) => row.device_id;

/** A loaded candidate and the radio group's state. */
interface CandidateChoice {
  readonly row: CandidateRow;
  /** What the line of the chosen one calls it: a device has no name here, so its ID beside the words. */
  readonly name: string;
  readonly chosen: boolean;
  readonly onChoose: (device: string) => void;
}

const choiceKey = (choice: CandidateChoice) => choice.row.device_id;
const choiceText = (choice: CandidateChoice) => choice.row.device_id;
const choiceChosen = (choice: CandidateChoice) => (choice.chosen ? choice.name : null);

function CandidateRowView({ item }: RowProps<CandidateChoice>) {
  const { t } = useI18n();
  const text = useCapacityText();
  const { row } = item;
  const use = row.memory_use;
  return (
    <label
      className="flex min-h-11 flex-wrap items-center gap-2"
      data-testid="devices.assign.candidate"
      data-device={row.device_id}
      data-verified={String(row.verified)}
    >
      <input
        type="radio"
        name="candidate"
        disabled={!row.verified}
        checked={item.chosen}
        onChange={() => item.onChoose(row.device_id)}
      />
      <NoName t={t} text={t('names.device.unknown')} id={row.device_id} showId />
      <span>{row.online ? t('devices.online') : t('devices.offline')}</span>
      {use !== null && (
        <span>{t('devices.capacity', { used: wholeGib(use.used_mib), total: wholeGib(use.budget_mib) })}</span>
      )}
      {row.capacity_low && (
        <span data-testid="devices.assign.candidate.low">
          {text(row.capacity, row.capacity_reasons, 'devices.capacity-low')}
        </span>
      )}
      {!row.verified && <span className="text-red-800">{t('devices.assign.unverifiable')}</span>}
    </label>
  );
}

/** Reads the next page of a list a picker searches while the search finds no more rows than the picker shows; a page
 *  that failed is asked for again only with another search. */
function useReadOn(paging: ListPaging, found: number, query: string): void {
  const { hasMore, loading, failed, loadMore } = paging;
  const tried = useRef<string | null>(null);
  useEffect(() => {
    if (!hasMore || loading || found > PICKER_LIMIT || (failed && tried.current === query)) return;
    tried.current = query;
    loadMore();
  }, [hasMore, loading, failed, loadMore, found, query]);
}

/**
 * The candidates as a radio group in a searchable picker: a bounded number of rows is rendered, the search matches the
 * device ID, and the hub's further pages are read while it finds too few (`useReadOn`).
 */
function Candidates(props: {
  readonly rows: readonly CandidateRow[];
  readonly paging: ListPaging;
  readonly chosen: string;
  readonly onChoose: (device: string) => void;
}) {
  const { t } = useI18n();
  const items = props.rows.map((row): CandidateChoice => ({
    row,
    name: `${t('names.device.unknown')} · ${t('names.id.value', { id: row.device_id })}`,
    chosen: props.chosen === row.device_id,
    onChoose: props.onChoose,
  }));
  const [query, setQuery] = useState('');
  useReadOn(props.paging, useMatches(items, choiceText, query).length, query);
  return (
    <fieldset className="flex flex-col gap-2">
      <legend>{t('devices.assign.candidates')}</legend>
      <Picker
        items={items}
        getKey={choiceKey}
        text={choiceText}
        Row={CandidateRowView}
        testId="devices.assign.candidates"
        label={t('devices.assign.candidates.search')}
        chosen={choiceChosen}
        partial={props.paging.hasMore}
        onQuery={setQuery}
      />
      {props.paging.loading && (
        <p role="status" className="text-sm text-gray-700" data-testid="devices.assign.reading">
          {t('lists.loading')}
        </p>
      )}
    </fieldset>
  );
}

/** "Assign platform device": workgroup, verified candidate, the batch with WK/OK and the CK wrap. */
export function AssignPlatformDialog(props: {
  readonly org: string;
  readonly state: OrgState;
  readonly directory: Directory;
  readonly onClose: () => void;
}) {
  const { org, state, directory, onClose } = props;
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const held = keyRing(app.store, org);
  // never empty: the default workgroup is never archived
  const choices = assignableWorkgroups(state);
  const orgChoice = canAssignToOrg(state, held);
  const [wg, setWg] = useState(choices[0]!);
  // the whole organization takes the platform candidates of the default workgroup
  const source = wg === WHOLE_ORG ? state.defaultWg : wg;
  // the candidates of the chosen workgroup, page by page (a change of the workgroup shows "loading" until its own)
  const [chosen, setChosen] = useState('');
  const read = useCallback(
    (before: string | null) => loadCandidates(app.tasks, org, source, before),
    [app, org, source],
  );
  const list = usePagedList(read, candidateKey, source);
  const rows = list.rows;
  const code = list.code;
  const candidate = rows?.find((row) => row.device_id === chosen && row.verified);
  return (
    <ActionDialog
      title={t('devices.assign.title')}
      testId="devices.assign"
      confirmLabel={t('devices.assign.confirm')}
      ready={candidate !== undefined}
      run={(progress) =>
        assignDevice(
          app.tasks,
          org,
          wg,
          { kind: 'platform', device: candidate!.device_id, platformSeq: candidate!.platform_seq },
          progress,
        )
      }
      onDone={onClose}
      onClose={onClose}
    >
      <div className="flex flex-col gap-4">
        <WorkgroupSelect
          choices={choices}
          value={wg}
          onChange={setWg}
          directory={directory}
          testId="devices.assign.scope"
          labelTestId="devices.assign.wg"
          org={orgChoice}
        />
        {wg === WHOLE_ORG ? <OrgNotice /> : <p>{t('devices.assign.note')}</p>}
        {code !== null && (
          <p role="alert" className="text-red-800" data-testid="devices.assign.load-error" data-code={code}>
            {error(code).title}
          </p>
        )}
        {rows === null && code === null && <p data-testid="devices.assign.loading">{t('devices.assign.loading')}</p>}
        {rows !== null && rows.length === 0 && !list.more && (
          <p data-testid="devices.assign.none">{t('devices.assign.none')}</p>
        )}
        {rows !== null && (rows.length > 0 || list.more) && (
          <Candidates key={source} rows={rows} paging={list.paging} chosen={chosen} onChoose={setChosen} />
        )}
        {list.truncated && (
          <p className="rounded bg-gray-100 p-4 text-gray-800" role="note" data-testid="devices.assign.truncated">
            {t('devices.assign.truncated')}
          </p>
        )}
      </div>
    </ActionDialog>
  );
}

/** "Assign to workgroup" of an org device (a further `device_assign`, wraps of WK, and CK afterwards). */
export function AssignToWorkgroupDialog(props: {
  readonly org: string;
  readonly row: DeviceRow;
  readonly state: OrgState;
  readonly directory: Directory;
  readonly onClose: () => void;
}) {
  const { org, row, state, directory, onClose } = props;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const held = keyRing(app.store, org);
  const choices = assignableWorkgroups(state).filter((wg) => !row.workgroups.includes(wg));
  const orgChoice = canAssignToOrg(state, held);
  const [wg, setWg] = useState(choices[0] ?? (orgChoice ? WHOLE_ORG : ''));
  return (
    <ActionDialog
      title={t('devices.to-wg.title', { name: deviceName(t, row) })}
      testId="devices.to-wg"
      confirmLabel={t('devices.to-wg.confirm')}
      ready={wg !== ''}
      run={(progress) => assignDevice(app.tasks, org, wg, { kind: 'org', device: row.id }, progress)}
      onDone={onClose}
      onClose={onClose}
    >
      {choices.length === 0 && !orgChoice ? (
        <p data-testid="devices.to-wg.none">{t('devices.to-wg.none')}</p>
      ) : (
        <WorkgroupSelect
          choices={choices}
          value={wg}
          onChange={setWg}
          directory={directory}
          testId="devices.to-wg.wg"
          org={orgChoice}
        />
      )}
      {wg === WHOLE_ORG && <OrgNotice />}
    </ActionDialog>
  );
}

/** "Assign to the whole organization" of a listed device (`device_assign_org`, its `platform_seq` from the log). */
export function AssignOrgDialog(props: {
  readonly org: string;
  readonly row: DeviceRow;
  readonly onClose: () => void;
}) {
  const { org, row, onClose } = props;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const target =
    row.platformSeq === null
      ? ({ kind: 'org', device: row.id } as const)
      : ({ kind: 'platform', device: row.id, platformSeq: row.platformSeq } as const);
  return (
    <ActionDialog
      title={t('devices.assign-org.title', { name: deviceName(t, row) })}
      testId="devices.assign-org"
      confirmLabel={t('devices.assign-org.confirm')}
      run={(progress) => assignDevice(app.tasks, org, WHOLE_ORG, target, progress)}
      onDone={onClose}
      onClose={onClose}
    >
      <OrgNotice />
    </ActionDialog>
  );
}

/** Rename (a new `device.profile` event). */
export function RenameDialog(props: { readonly org: string; readonly row: DeviceRow; readonly onClose: () => void }) {
  const { org, row, onClose } = props;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = useId();
  const [label, setLabel] = useState(row.label ?? '');
  return (
    <ActionDialog
      title={t('devices.rename.title', { name: deviceName(t, row) })}
      testId="devices.rename"
      confirmLabel={t('devices.rename.confirm')}
      ready={deviceLabel(label) !== null}
      run={() => renameDevice(app.tasks, org, row.id, label)}
      onDone={onClose}
      onClose={onClose}
    >
      <label htmlFor={id} className="flex flex-col gap-1">
        <span>{t('devices.rename.label')}</span>
        <input
          id={id}
          className="min-h-11 rounded border border-gray-300 px-2"
          value={label}
          maxLength={200}
          onChange={(event) => setLabel(event.target.value)}
          data-testid="devices.rename.input"
        />
      </label>
    </ActionDialog>
  );
}
