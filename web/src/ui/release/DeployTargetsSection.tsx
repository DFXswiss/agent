// The deploy targets of a workgroup in its settings (ADR-849 section 4; `core/deploy/targets.ts`), for every reader of
// the workgroup (the hub serves them without a switch). A calm card (ADR-796): the newest ten targets one under the
// other, which is all the card reads, and one link with the hub's total to their list page (`DeployTargetsAll.tsx`);
// each with its label, repository, target string, its state, the three fingerprints of section 3.1, the reader's line
// for `reader.pub` and the people to ask, the first ten with a link to all of them (`DeployTargetPeople.tsx`); a writer of the workgroup retires a target (kept, never deleted, E-66) behind the confirmation of destructive changes.
//
// A writer creates a target in two steps: the form (label, repository, the gate's target string, the device's
// `ssh-ed25519` line and X25519 receive key as the gate's installer printed them, the people to ask), then "Check",
// which makes the reader key pair in this browser and shows the three fingerprints to compare with the installer's
// output at the device before anything is stored; "Store the deploy target" seals the record under the workgroup key
// and stores it, then the card shows the reader's line to install. The hub never sees the label, the repository, the
// target string or the reader's private key. Every read and write goes through the Agent API.
//
// Every active target that opened shows its open deploy request (`core/deploy/openRequest.ts`): the newest proposal of
// its device that has not expired and is not deployed, with a link to its approval page `/deploy/<target>/<request ID>`,
// where a person with a key of the device's allowlist approves it. The link is all this card decides; the page checks
// the device's signature and the text itself.
import { type FormEvent, useCallback, useEffect, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { approvalPath, loadOpenRequest, type OpenState } from '../../core/deploy/openRequest';
import {
  changeAsk,
  type DeployTarget,
  loadTarget,
  type PreparedTarget,
  prepareTarget,
  readerLine,
  retireTarget,
  sealTarget,
  storeTarget,
  type TargetPage,
  type TargetRequest,
  TARGETS_COUNTED,
  targetsPage,
} from '../../core/deploy/targets';
import { type OrgState, USER, WG } from '../../core/log/state';
import { requestErrorCode } from '../../core/requests/client';
import { CARD_FORM, CARD_SECTION, CARD_TITLE, FORM_FIELD, FORM_LABEL } from '../calm/Card';
import { Info, InfoRow } from '../calm/Info';
import { NameWithId } from '../calm/NameWithId';
import { OVERVIEW_LIMIT, Overview, OverviewList } from '../calm/Overview';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useI18n } from '../i18n';
import { Picker } from '../lists/Picker';
import type { RowProps } from '../lists/WindowedList';
import { ConfirmDanger } from '../merges/ConfirmDanger';
import { useNewestRead } from '../merges/pages';
import { PersonName } from '../merges/parts';
import { knownPersonName } from '../names/names';
import { BUTTON as KIT_BUTTON, PRIMARY as KIT_PRIMARY } from '../screens/members/ActionDialog';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/release';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;
const PRIMARY = `${KIT_PRIMARY} self-start disabled:opacity-50`;
const TERM = 'text-xs font-medium text-gray-600';
const CODE = 'min-w-0 font-mono text-xs [overflow-wrap:anywhere]';

interface SectionProps {
  readonly org: string;
  readonly wg: string;
  readonly writer: boolean;
  /** The members who read the workgroup: the people a target may ask. */
  readonly members: readonly string[];
}

type Load =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed'; readonly code: string }
  | ({ readonly kind: 'ready' } & Pick<TargetPage, 'targets' | 'next' | 'total'>);

/** The address of the list page of the workgroup's deploy targets. */
export const targetsPath = (org: string, wg: string): string =>
  `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}/settings/deploy-targets`;

/** The people a target of the workgroup may ask: the members who read it. */
export const readersOf = (state: OrgState, wg: string): readonly string[] =>
  [...state.principals.values()]
    .filter(({ id, kind }) => kind === USER && state.member(id) !== null && state.canRead(id, WG, wg))
    .map(({ id }) => id)
    .sort();

/** The section for every reader of the workgroup: the hub serves the deploy targets without a switch (#1827). */
export function DeployTargetsSection(props: SectionProps) {
  return <Section {...props} />;
}

/** The label of a target, or words for one whose sealed record does not open, its ID only on demand (calm pages C9). */
export function TargetName({
  target: { id, secret },
  testId,
}: {
  readonly target: DeployTarget;
  readonly testId: string;
}) {
  const { t } = useI18n();
  if (secret === null) return <NameWithId name={t('release.targets.unnamed')} id={id} testId={testId} />;
  return <span data-testid={testId}>{secret.label}</span>;
}

/** The three fingerprints of section 3.1. */
function Fingerprints({
  target,
  testId,
}: {
  readonly target: Pick<DeployTarget, 'fingerprints'>;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const { fingerprints } = target;
  return (
    <dl
      className="grid min-w-0 grid-cols-[auto_minmax(0,1fr)] items-baseline gap-x-4 gap-y-2 text-sm"
      data-testid={testId}
    >
      <dt className={TERM}>{t('release.targets.fp.device_sig')}</dt>
      <dd className={CODE} data-testid={`${testId}.device_sig`}>
        {fingerprints.deviceSig}
      </dd>
      <dt className={TERM}>{t('release.targets.fp.device_kem')}</dt>
      <dd className={CODE} data-testid={`${testId}.device_kem`}>
        {fingerprints.deviceKem}
      </dd>
      <dt className={TERM}>{t('release.targets.fp.reader')}</dt>
      <dd className={CODE} data-testid={`${testId}.reader`}>
        {fingerprints.reader}
      </dd>
    </dl>
  );
}

/** The reader's line for `/etc/dfx-deploy-gate/reader.pub`. */
function ReaderLine({ target }: { readonly target: Pick<DeployTarget, 'readerKem'> }) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <span className={TERM}>{t('release.targets.reader_line')}</span>
      <code className={`${CODE} select-all`} data-testid="release.targets.reader_line">
        {readerLine(target)}
      </code>
    </div>
  );
}

type OpenLoad =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed'; readonly code: string }
  | { readonly kind: 'ready'; readonly state: OpenState };

/** The open deploy request of an active target with the link to its approval page (module comment). */
function OpenRequestLink({ target }: { readonly target: Pick<DeployTarget, 'id'> }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [load, setLoad] = useState<OpenLoad>({ kind: 'loading' });
  useEffect(() => {
    let live = true;
    loadOpenRequest(app.tasks, target.id, app.tasks.now()).then(
      (state) => live && setLoad({ kind: 'ready', state }),
      (caught: unknown) => live && setLoad({ kind: 'failed', code: requestErrorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [app, target.id]);
  if (load.kind === 'loading') return null;
  if (load.kind === 'failed') {
    return (
      <p className="m-0 text-sm text-gray-600" data-testid="release.targets.request.failed" data-code={load.code}>
        {t('release.targets.request.failed')}
      </p>
    );
  }
  const { state } = load;
  if (state.kind !== 'open') {
    return (
      <p className="m-0 text-sm text-gray-600" data-testid={`release.targets.request.${state.kind}`}>
        {t(state.kind === 'cut' ? 'release.targets.request.cut' : 'release.targets.request.none')}
      </p>
    );
  }
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="release.targets.request" data-request={state.request}>
      <p className="m-0 text-sm text-gray-900">{t('release.targets.request.open')}</p>
      <Link
        to={approvalPath(target.id, state.request)}
        className={`${BUTTON} no-underline`}
        data-testid="release.targets.request.link"
      >
        {t('release.targets.request.link')}
      </Link>
    </div>
  );
}

/** One member of the searchable choice of the people to ask (ADR-086: the members grow with the organization). */
interface MemberChoice {
  readonly id: string;
  readonly name: string;
  readonly chosen: boolean;
  readonly toggle: (id: string, on: boolean) => void;
  readonly testId: string;
}

const memberKey = (item: MemberChoice): string => item.id;
const memberText = (item: MemberChoice): string => item.name;
const memberChosen = (item: MemberChoice): string | null => (item.chosen ? item.name : null);

function MemberRow({ item }: RowProps<MemberChoice>) {
  return (
    <label className="flex min-h-11 items-center gap-2 text-sm">
      <input
        type="checkbox"
        className="h-5 w-5"
        checked={item.chosen}
        onChange={(event) => item.toggle(item.id, event.target.checked)}
        data-testid={item.testId}
        data-person={item.id}
      />
      <span data-testid={`${item.testId}.name`}>{item.name}</span>
    </label>
  );
}

/** The choice of the people to ask among `members`: the shared searchable picker of checkboxes. A person without a
 *  known name is told apart by the ID beside the words, and the search finds the ID as well. Enter in the search field
 *  narrows the list and never submits the form. */
function MemberPicker({
  org,
  members,
  chosen,
  onToggle,
  disabled,
  testId,
}: {
  readonly org: string;
  readonly members: readonly string[];
  readonly chosen: readonly string[];
  readonly onToggle: (id: string, on: boolean) => void;
  readonly disabled: boolean;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const items = useMemo(
    () =>
      members.map((id): MemberChoice => ({
        id,
        name: knownPersonName(t, directory, id) ?? `${t('names.person.unknown')} · ${t('names.id.value', { id })}`,
        chosen: chosen.includes(id),
        toggle: onToggle,
        testId,
      })),
    [members, t, directory, chosen, onToggle, testId],
  );
  return (
    <fieldset
      className="flex min-w-0 flex-col gap-1"
      disabled={disabled}
      onKeyDown={(event) => {
        if (event.key === 'Enter' && event.target instanceof HTMLInputElement && event.target.type === 'search') {
          event.preventDefault();
        }
      }}
    >
      <legend className={TERM}>{t('release.targets.field.ask')}</legend>
      <Picker
        items={items}
        getKey={memberKey}
        text={memberText}
        Row={MemberRow}
        testId={`${testId}.picker`}
        label={t('release.targets.ask.search')}
        chosen={memberChosen}
      />
    </fieldset>
  );
}

/** One person to ask of a target. */
export interface AskPerson {
  readonly org: string;
  readonly id: string;
}

export const askKey = (item: AskPerson): string => item.id;

export function AskRow({ item }: RowProps<AskPerson>) {
  return <PersonName org={item.org} id={item.id} testId="release.targets.person" />;
}

/** The people to ask of a target, changed at the version the page read (`changeAsk`). A row that holds the first ones
 *  only reads the target whole before anything is chosen, so a change never drops the others. */
function AskChange({
  org,
  target,
  members,
  onChanged,
}: {
  readonly org: string;
  readonly target: DeployTarget;
  readonly members: readonly string[];
  readonly onChanged: (target: DeployTarget) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [chosen, setChosen] = useState<readonly string[] | null>(null);
  const [whole, setWhole] = useState(target);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const open = async () => {
    setBusy(true);
    setFailed(null);
    try {
      const found = target.asked > target.ask.length ? await loadTarget(app.tasks, org, target.wg, target.id) : target;
      setWhole(found);
      setChosen(found.ask);
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };
  // the picker is shown only while a choice is open (`chosen` is set)
  const toggle = useCallback(
    (person: string, on: boolean) =>
      setChosen((value) => (on ? [...value!, person] : value!.filter((item) => item !== person))),
    [],
  );
  const save = async (ask: readonly string[]) => {
    setBusy(true);
    setFailed(null);
    try {
      onChanged(await changeAsk(app.tasks, org, whole, ask));
      setChosen(null);
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };
  if (chosen === null) {
    return (
      <>
        <button
          type="button"
          className={BUTTON}
          disabled={busy}
          onClick={() => void open()}
          data-testid="release.targets.ask.change"
        >
          {t(failed === null ? 'release.targets.ask.change' : 'release.targets.retry')}
        </button>
        {failed !== null && (
          <p
            role="alert"
            className="m-0 text-sm text-red-800"
            data-testid="release.targets.ask.unread"
            data-code={failed}
          >
            {t('release.targets.failed')}
          </p>
        )}
      </>
    );
  }
  return (
    <form
      className="flex min-w-0 flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        void save(chosen);
      }}
      data-testid="release.targets.ask.form"
    >
      <MemberPicker
        org={org}
        members={members}
        chosen={chosen}
        onToggle={toggle}
        disabled={busy}
        testId="release.targets.ask.person"
      />
      <button type="submit" className={PRIMARY} disabled={busy} data-testid="release.targets.ask.save">
        {t('release.targets.ask.save')}
      </button>
      {failed !== null && (
        <p
          role="alert"
          className="m-0 text-sm text-red-800"
          data-testid="release.targets.ask.failed"
          data-code={failed}
        >
          {t(failed === 'version_conflict' ? 'release.targets.ask.conflict' : 'release.targets.ask.failed')}
        </p>
      )}
    </form>
  );
}

function TargetItem({
  org,
  target,
  writer,
  members,
  onRetired,
}: {
  readonly org: string;
  readonly target: DeployTarget;
  readonly writer: boolean;
  readonly members: readonly string[];
  readonly onRetired: (target: DeployTarget) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const { secret } = target;
  const name = secret?.label ?? t('release.targets.unnamed');
  const retire = async () => {
    setBusy(true);
    setFailed(null);
    try {
      onRetired(await retireTarget(app.tasks, org, target));
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };
  const asked = useMemo(() => target.ask.map((id): AskPerson => ({ org, id })), [org, target.ask]);
  return (
    <div
      className="flex min-w-0 flex-col gap-3 py-2"
      data-testid="release.targets.item"
      data-target={target.id}
      data-retired={target.retiredAt === null ? 'false' : 'true'}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        <h3 className="m-0 min-w-0 text-sm font-semibold text-gray-900 [overflow-wrap:anywhere]">
          <TargetName target={target} testId="release.targets.name" />
        </h3>
        <StateLabel
          label={t(target.retiredAt === null ? 'release.targets.active' : 'release.targets.retired')}
          ring={target.retiredAt === null ? 'done' : 'cancel'}
          code={target.retiredAt === null ? 'active' : 'retired'}
          testId="release.targets.state"
        />
        {writer && target.retiredAt === null && (
          <span className="ml-auto">
            <ConfirmDanger
              label={t('release.targets.retire')}
              name={name}
              question={t('release.targets.retire.question', { label: name })}
              busy={busy}
              onConfirm={() => void retire()}
              testId="release.targets.retire"
            />
          </span>
        )}
      </div>
      {secret === null ? (
        <p className="m-0 text-sm text-amber-900" data-testid="release.targets.unopened" data-code={target.code}>
          {t('release.targets.unopened', { code: target.code! })}
        </p>
      ) : (
        <p className={`m-0 ${CODE} text-gray-700`} data-testid="release.targets.what">
          {`${secret.repository} · ${secret.target} · ${secret.environment} · ${secret.branch}`}
        </p>
      )}
      {secret !== null && target.retiredAt === null && <OpenRequestLink target={target} />}
      <p className="m-0 flex flex-wrap gap-x-2 text-xs text-gray-600">
        <span>{t('release.targets.created')}</span>
        <TimeLabel at={Date.parse(target.createdAt)} testId="release.targets.created" />
      </p>
      <span className={TERM}>{t('release.targets.fingerprints')}</span>
      <Fingerprints target={target} testId="release.targets.fp" />
      <ReaderLine target={target} />
      <div className="flex min-w-0 flex-col gap-1 text-sm" data-testid="release.targets.ask">
        <span className={TERM}>{t('release.targets.ask')}</span>
        {target.asked === 0 ? (
          <span>{t('release.targets.ask.none')}</span>
        ) : (
          <Overview
            total={target.asked}
            allTo={`${targetsPath(org, target.wg)}/${target.id}/people`}
            testId="release.targets.ask.first"
          >
            <OverviewList
              items={asked}
              getKey={askKey}
              Row={AskRow}
              label={t('release.targets.ask')}
              framed={false}
              testId="release.targets.ask.list"
            />
          </Overview>
        )}
      </div>
      {writer && target.retiredAt === null && members.length > 0 && (
        <AskChange org={org} target={target} members={members} onChanged={onRetired} />
      )}
      {failed !== null && (
        <p
          role="alert"
          className="m-0 text-sm text-red-800"
          data-testid="release.targets.retire.failed"
          data-code={failed}
        >
          {t('release.targets.retire.failed')}
        </p>
      )}
    </div>
  );
}

/** One target of the list with what its row needs. */
export interface TargetEntry {
  readonly org: string;
  readonly target: DeployTarget;
  readonly writer: boolean;
  readonly members: readonly string[];
  readonly onRetired: (target: DeployTarget) => void;
}

export const targetKey = (item: TargetEntry): string => item.target.id;

export function TargetRow({ item }: RowProps<TargetEntry>) {
  return <TargetItem {...item} />;
}

const EMPTY = { label: '', repository: '', target: '', deviceSig: '', deviceKem: '' };

function CreateForm({
  org,
  wg,
  members,
  onCreated,
}: {
  readonly org: string;
  readonly wg: string;
  readonly members: readonly string[];
  readonly onCreated: (target: DeployTarget) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = useId();
  const [fields, setFields] = useState(EMPTY);
  const [ask, setAsk] = useState<readonly string[]>([]);
  const [prepared, setPrepared] = useState<PreparedTarget | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const set = (name: keyof typeof EMPTY) => (event: { target: { value: string } }) =>
    setFields((value) => ({ ...value, [name]: event.target.value }));
  const toggle = useCallback(
    (person: string, on: boolean) =>
      setAsk((value) => (on ? [...value, person] : value.filter((item) => item !== person))),
    [],
  );

  const check = async (event: FormEvent) => {
    event.preventDefault();
    setFailed(null);
    try {
      setPrepared(await prepareTarget({ ...fields, ask }, app.tasks.now()));
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    }
  };
  // the sealed request of the prepared target: sealed once, sent again unchanged after a lost reply
  const [sealed, setSealed] = useState<TargetRequest | null>(null);
  const store = async (value: PreparedTarget) => {
    setBusy(true);
    setFailed(null);
    try {
      const request = sealed ?? (await sealTarget(app.tasks, org, wg, value));
      setSealed(request);
      onCreated(await storeTarget(app.tasks, org, wg, request));
      setSealed(null);
      setPrepared(null);
      setFields(EMPTY);
      setAsk([]);
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };
  const field = (name: keyof typeof EMPTY, mono = false) => (
    <label className={FORM_LABEL}>
      {t(`release.targets.field.${name === 'deviceSig' ? 'device_sig' : name === 'deviceKem' ? 'device_kem' : name}`)}
      <input
        className={`${FORM_FIELD}${mono ? ' font-mono' : ''}`}
        value={fields[name]}
        onChange={set(name)}
        disabled={prepared !== null}
        required
        spellCheck={false}
        data-testid={`release.targets.field.${name}`}
      />
    </label>
  );
  return (
    <section className="flex min-w-0 flex-col gap-4 border-t border-gray-200 pt-4" aria-labelledby={id}>
      <h3 id={id} className="m-0 text-sm font-semibold text-gray-900">
        {t('release.targets.new')}
      </h3>
      <form className={CARD_FORM} onSubmit={(event) => void check(event)} data-testid="release.targets.form">
        {field('label')}
        {field('repository', true)}
        {field('target', true)}
        <p className="m-0 text-xs text-gray-600">{t('release.targets.environment')}</p>
        {field('deviceSig', true)}
        {field('deviceKem', true)}
        {members.length > 0 && (
          <MemberPicker
            org={org}
            members={members}
            chosen={ask}
            onToggle={toggle}
            disabled={prepared !== null}
            testId="release.targets.field.ask"
          />
        )}
        {prepared === null && (
          <button type="submit" className={BUTTON} data-testid="release.targets.check">
            {t('release.targets.check')}
          </button>
        )}
      </form>
      {prepared !== null && (
        <div className="flex min-w-0 flex-col gap-3" data-testid="release.targets.prepared">
          <p className="m-0 text-sm text-gray-800">{t('release.targets.compare')}</p>
          <Fingerprints target={prepared} testId="release.targets.prepared.fp" />
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className={PRIMARY}
              disabled={busy}
              onClick={() => void store(prepared)}
              data-testid="release.targets.store"
            >
              {t('release.targets.store')}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => {
                setPrepared(null);
                setSealed(null);
              }}
              data-testid="release.targets.back"
            >
              {t('release.targets.back')}
            </button>
          </div>
        </div>
      )}
      {failed !== null && (
        <p
          role="alert"
          className="m-0 text-sm text-red-800"
          data-testid="release.targets.create.failed"
          data-code={failed}
        >
          {t(failed === 'params_invalid' ? 'release.targets.invalid' : 'release.targets.create.failed')}
        </p>
      )}
    </section>
  );
}

function Section({ org, wg, writer, members }: SectionProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = useId();
  const [load, setLoad] = useState<Load>({ kind: 'loading' });
  const [created, setCreated] = useState<DeployTarget | null>(null);
  const begin = useNewestRead();
  const read = useCallback(() => {
    const isNewest = begin();
    targetsPage(app.tasks, org, wg, { limit: OVERVIEW_LIMIT, total: true, people: OVERVIEW_LIMIT }).then(
      (page) => isNewest() && setLoad({ kind: 'ready', ...page }),
      (caught: unknown) => isNewest() && setLoad({ kind: 'failed', code: requestErrorCode(caught) }),
    );
  }, [app, org, wg, begin]);
  useEffect(read, [read]);
  // a created or changed target stands in its place at once; the read after it brings the hub's rows and total, and
  // drops a read that began before the change
  const replace = useCallback(
    (target: DeployTarget) => {
      setLoad((value) =>
        value.kind !== 'ready'
          ? value
          : {
              ...value,
              targets: value.targets.some((item) => item.id === target.id)
                ? value.targets.map((item) => (item.id === target.id ? target : item))
                : [target, ...value.targets],
            },
      );
      read();
    },
    [read],
  );
  // the newest ten targets of the workgroup: one row each of the shared list
  const entries = useMemo(
    () =>
      load.kind !== 'ready'
        ? []
        : load.targets.map((target): TargetEntry => ({ org, target, writer, members, onRetired: replace })),
    [load, org, writer, members, replace],
  );
  return (
    <section className={CARD_SECTION} aria-labelledby={id} data-testid="release.targets" data-status={load.kind}>
      <InfoRow
        info={
          <Info topic={t('release.targets.title')} testId="release.targets.info">
            {t('release.targets.info')}
          </Info>
        }
      >
        <h2 id={id} className={CARD_TITLE}>
          {t('release.targets.title')}
        </h2>
      </InfoRow>
      {load.kind === 'loading' && (
        <p role="status" className="m-0 text-sm text-gray-600" data-testid="release.targets.loading">
          {t('release.targets.loading')}
        </p>
      )}
      {load.kind === 'failed' && (
        <div role="alert" className="flex flex-col gap-2" data-testid="release.targets.failed" data-code={load.code}>
          <p className="m-0 text-sm text-red-800">{t('release.targets.failed')}</p>
          <button
            type="button"
            className={BUTTON}
            onClick={() => {
              setLoad({ kind: 'loading' });
              read();
            }}
            data-testid="release.targets.retry"
          >
            {t('release.targets.retry')}
          </button>
        </div>
      )}
      {load.kind === 'ready' && load.targets.length === 0 && (
        <p className="m-0 text-sm text-gray-600" data-testid="release.targets.empty">
          {t('release.targets.empty')}
        </p>
      )}
      {load.kind === 'ready' && load.targets.length > 0 && (
        <Overview
          total={load.total}
          bound={TARGETS_COUNTED}
          more={load.next !== null}
          allTo={targetsPath(org, wg)}
          testId="release.targets.first"
        >
          <OverviewList
            items={entries}
            getKey={targetKey}
            Row={TargetRow}
            label={t('release.targets.title')}
            testId="release.targets.list"
          />
        </Overview>
      )}
      {created !== null && (
        <div role="status" className="flex min-w-0 flex-col gap-2" data-testid="release.targets.created_notice">
          <p className="m-0 text-sm text-gray-800">{t('release.targets.created_notice')}</p>
          <ReaderLine target={created} />
        </div>
      )}
      {writer ? (
        <CreateForm
          org={org}
          wg={wg}
          members={members}
          onCreated={(target) => {
            setCreated(target);
            replace(target);
          }}
        />
      ) : (
        <p className="m-0 text-xs text-gray-500" data-testid="release.targets.no_write">
          {t('release.targets.no_write')}
        </p>
      )}
    </section>
  );
}
