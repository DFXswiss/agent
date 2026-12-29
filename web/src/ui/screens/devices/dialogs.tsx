// The device dialogs (06-web.md section 7.3): assign a platform device (a workgroup or the whole organization, then the
// candidates the verified platform log certifies – for the organization those of the default workgroup –, in a
// searchable picker whose text the hub searches: it reads the ten first matches, never the whole list; others are shown
// as not certified and cannot be chosen), assign an org device to a further workgroup (every writable workgroup,
// ADR-058: key holders deliver what the admin does not hold) or the whole organization, assign a listed device to the
// whole organization
// (ADR-075 section 5, with the plain statement of what the device receives), and rename. Each runs through the
// confirmation dialog with the batch progress of the member screen.
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/lists';
import { useCallback, useEffect, useId, useState } from 'react';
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
  SEARCH_MAX,
  WHOLE_ORG,
} from '../../../core/org/devices';
import type { Directory } from '../../../core/tasks/directory';
import { useI18n } from '../../i18n';
import { Picker } from '../../lists/Picker';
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
  readonly onChoose: (row: CandidateRow) => void;
}

const choiceKey = (choice: CandidateChoice) => candidateKey(choice.row);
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
        onChange={() => item.onChoose(row)}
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

/** How long a search text stands before the hub is asked for it: a request per pause, not per key. */
const SEARCH_REST_MS = 250;

/** `text` as the hub is asked for it: once it stood for `SEARCH_REST_MS`, trimmed and at most as long as it takes. */
function useSearchText(text: string): string {
  const [asked, setAsked] = useState('');
  useEffect(() => {
    const timer = setTimeout(() => setAsked(text.trim().slice(0, SEARCH_MAX)), SEARCH_REST_MS);
    return () => clearTimeout(timer);
  }, [text]);
  return asked;
}

/**
 * The candidates as a radio group in a searchable picker: the hub's first matches (`rows`, null while they are read:
 * the ones read before stay until then), and the chosen one, which the search may hide.
 */
function Candidates(props: {
  readonly rows: readonly CandidateRow[] | null;
  /** The hub has more matches than these. */
  readonly more: boolean;
  /** The answer to the present search is on its way (else it failed or is shown). */
  readonly reading: boolean;
  readonly chosen: CandidateRow | null;
  readonly onChoose: (row: CandidateRow) => void;
  readonly onQuery: (query: string) => void;
}) {
  const { t } = useI18n();
  const { rows, chosen, onChoose } = props;
  const [read, setRead] = useState<readonly CandidateRow[]>([]);
  if (rows !== null && rows !== read) setRead(rows);
  const shown = chosen === null || read.some((row) => row.device_id === chosen.device_id) ? read : [...read, chosen];
  const items = shown.map((row): CandidateChoice => ({
    row,
    name: `${t('names.device.unknown')} · ${t('names.id.value', { id: row.device_id })}`,
    chosen: chosen?.device_id === row.device_id,
    onChoose,
  }));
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
        partial={props.more || rows === null}
        onQuery={props.onQuery}
      />
      {props.reading && (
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
  // the candidates of the chosen workgroup that match the search, the first ones only (a change of the workgroup shows
  // "loading" until its own)
  const [chosen, setChosen] = useState<CandidateRow | null>(null);
  const [query, setQuery] = useState('');
  const search = useSearchText(query);
  const read = useCallback(() => loadCandidates(app.tasks, org, source, search), [app, org, source, search]);
  const chooseWg = (next: string) => {
    setWg(next);
    setChosen(null);
    setQuery('');
  };
  const list = usePagedList(read, candidateKey, source);
  const rows = list.rows;
  const code = list.code;
  // the answer shown now before the one it was chosen from
  const candidate = rows?.find((row) => row.device_id === chosen?.device_id) ?? chosen;
  // once the hub was searched the picker stays, also while the next answer is read or nothing matches
  const searched = query !== '' || search !== '';
  return (
    <ActionDialog
      title={t('devices.assign.title')}
      testId="devices.assign"
      confirmLabel={t('devices.assign.confirm')}
      ready={candidate?.verified === true}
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
          onChange={chooseWg}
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
        {rows === null && code === null && !searched && (
          <p data-testid="devices.assign.loading">{t('devices.assign.loading')}</p>
        )}
        {rows !== null && rows.length === 0 && !list.more && !searched && (
          <p data-testid="devices.assign.none">{t('devices.assign.none')}</p>
        )}
        {(searched || (rows !== null && (rows.length > 0 || list.more))) && (
          <Candidates
            key={source}
            rows={rows}
            more={list.more}
            reading={rows === null && code === null}
            chosen={chosen}
            onChoose={setChosen}
            onQuery={setQuery}
          />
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
