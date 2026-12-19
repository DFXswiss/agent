// The deploy targets of a workgroup in its settings (ADR-849 section 4; `core/deploy/targets.ts`), only while the hub has
// `deploy_targets` on. A calm card (ADR-796): the targets one under the other, each with its label, repository, target
// string, its state, the three fingerprints of section 3.1, the reader's line for `reader.pub` and the people to ask;
// a writer of the workgroup retires a target (kept, never deleted, E-66) behind the confirmation of destructive changes.
//
// A writer creates a target in two steps: the form (label, repository, the gate's target string, the device's
// `ssh-ed25519` line and X25519 receive key as the gate's installer printed them, the people to ask), then "Check",
// which makes the reader key pair in this browser and shows the three fingerprints to compare with the installer's
// output at the device before anything is stored; "Store the deploy target" seals the record under the workgroup key
// and stores it, then the card shows the reader's line to install. The hub never sees the label, the repository, the
// target string or the reader's private key. Every read and write goes through the Agent API.
import { type FormEvent, useCallback, useEffect, useId, useState } from 'react';
import {
  changeAsk,
  type DeployTarget,
  listTargets,
  type PreparedTarget,
  prepareTarget,
  readerLine,
  retireTarget,
  sealTarget,
  storeTarget,
  type TargetRequest,
} from '../../core/deploy/targets';
import { requestErrorCode } from '../../core/requests/client';
import { deployTargetsOn } from '../../core/work/features';
import { CARD_FORM, CARD_SECTION, CARD_TITLE, FORM_FIELD, FORM_LABEL } from '../calm/Card';
import { Info, InfoRow } from '../calm/Info';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { ConfirmDanger } from '../merges/ConfirmDanger';
import { PersonName } from '../merges/parts';
import { BUTTON as KIT_BUTTON, PRIMARY as KIT_PRIMARY } from '../screens/members/ActionDialog';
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
  | { readonly kind: 'ready'; readonly targets: readonly DeployTarget[] };

/** The section, only while the hub has `deploy_targets` on (off: nothing is read and nothing shown). */
export function DeployTargetsSection(props: SectionProps) {
  const { app } = useAppEnv();
  const on = useStore(deployTargetsOn, app.store);
  return on ? <Section {...props} /> : null;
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

/** The people to ask of a target, changed at the version the page read (`changeAsk`). */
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
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const save = async (ask: readonly string[]) => {
    setBusy(true);
    setFailed(null);
    try {
      onChanged(await changeAsk(app.tasks, org, target, ask));
      setChosen(null);
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };
  if (chosen === null) {
    return (
      <button
        type="button"
        className={BUTTON}
        onClick={() => setChosen(target.ask)}
        data-testid="release.targets.ask.change"
      >
        {t('release.targets.ask.change')}
      </button>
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
      <fieldset className="flex min-w-0 flex-col gap-1" disabled={busy}>
        <legend className={TERM}>{t('release.targets.field.ask')}</legend>
        {members.map((person) => (
          <label key={person} className="flex min-h-11 items-center gap-2 text-sm">
            <input
              type="checkbox"
              className="h-5 w-5"
              checked={chosen.includes(person)}
              onChange={(event) =>
                setChosen(event.target.checked ? [...chosen, person] : chosen.filter((item) => item !== person))
              }
              data-testid="release.targets.ask.person"
              data-person={person}
            />
            <PersonName org={org} id={person} testId="release.targets.ask.person.name" />
          </label>
        ))}
      </fieldset>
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
  const name = secret?.label ?? target.id;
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
  return (
    <li
      className="flex min-w-0 flex-col gap-3 border-t border-gray-200 pt-4"
      data-testid="release.targets.item"
      data-target={target.id}
      data-retired={target.retiredAt === null ? 'false' : 'true'}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        <h3 className="m-0 min-w-0 text-sm font-semibold text-gray-900 [overflow-wrap:anywhere]">{name}</h3>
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
      <p className="m-0 flex flex-wrap gap-x-2 text-xs text-gray-600">
        <span>{t('release.targets.created')}</span>
        <TimeLabel at={Date.parse(target.createdAt)} testId="release.targets.created" />
      </p>
      <span className={TERM}>{t('release.targets.fingerprints')}</span>
      <Fingerprints target={target} testId="release.targets.fp" />
      <ReaderLine target={target} />
      <div className="flex min-w-0 flex-col gap-1 text-sm" data-testid="release.targets.ask">
        <span className={TERM}>{t('release.targets.ask')}</span>
        {target.ask.length === 0 ? (
          <span>{t('release.targets.ask.none')}</span>
        ) : (
          <ul className="flex min-w-0 flex-wrap gap-x-3">
            {target.ask.map((person) => (
              <li key={person}>
                <PersonName org={org} id={person} testId="release.targets.person" />
              </li>
            ))}
          </ul>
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
    </li>
  );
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
          <fieldset className="flex min-w-0 flex-col gap-1" disabled={prepared !== null}>
            <legend className={TERM}>{t('release.targets.field.ask')}</legend>
            {members.map((person) => (
              <label key={person} className="flex min-h-11 items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  className="h-5 w-5"
                  checked={ask.includes(person)}
                  onChange={(event) =>
                    setAsk((value) =>
                      event.target.checked ? [...value, person] : value.filter((item) => item !== person),
                    )
                  }
                  data-testid="release.targets.field.ask"
                  data-person={person}
                />
                <PersonName org={org} id={person} testId="release.targets.field.ask.name" />
              </label>
            ))}
          </fieldset>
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
  const [attempt, setAttempt] = useState(0);
  const [created, setCreated] = useState<DeployTarget | null>(null);
  useEffect(() => {
    let live = true;
    listTargets(app.tasks, org, wg).then(
      (targets) => live && setLoad({ kind: 'ready', targets }),
      (caught: unknown) => live && setLoad({ kind: 'failed', code: requestErrorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, wg, attempt]);
  const replace = useCallback((target: DeployTarget) => {
    setLoad((value) =>
      value.kind !== 'ready'
        ? value
        : {
            kind: 'ready',
            targets: value.targets.some((item) => item.id === target.id)
              ? value.targets.map((item) => (item.id === target.id ? target : item))
              : [target, ...value.targets],
          },
    );
  }, []);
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
              setAttempt((value) => value + 1);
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
        <ul className="m-0 flex min-w-0 list-none flex-col gap-4 p-0" data-testid="release.targets.list">
          {load.targets.map((target) => (
            <TargetItem
              key={target.id}
              org={org}
              target={target}
              writer={writer}
              members={members}
              onRetired={replace}
            />
          ))}
        </ul>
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
