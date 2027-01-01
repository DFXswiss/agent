// Workgroup settings (06-web.md sections 2.4 and 8.1, route `/o/:org/w/:wg/settings`, right `wg:read`, edit
// `wg:write`): the repository allow-list (`owner/name`, the regex of 03-api.md section 9), the protected branch
// patterns (defaults prefilled) and the PR draft default, saved as a `settings.workgroup` event (the newest wins).
//
// The form starts from the newest verified settings event and follows newer ones while it is unchanged. Once the
// user edited it, a newer event shows the concurrent-edit warning: show the newer settings, or save the own ones
// anyway. A save counts as saved only once the hub also holds its merge rules; whether it holds those of the newest
// settings is said when the page opens (`Constraints.tsx`). Readers see the values without any control (06-web.md
// section 1). A workgroup the user cannot read is "not
// found" (existence is not revealed). Below the form: the workgroup's default GitHub identity (`GithubDefault.tsx`,
// ADR-078), editable by the organization's admins and the writers of the workgroup; while the hub has `multi_agent` on,
// the workgroup's default agent (`AgentDefaultSection.tsx`, ADR-1027), edited by the admins and shown to every other
// reader; and for the same users as the GitHub default the release
// of the workgroup to DFX support (`SupportSection.tsx`, ADR-096). For every reader the auto-merge switch and merge
// account of the workgroup (`AutoMergeSection.tsx`, ADR-695), set by the organization's admins, and beside it whether
// the hub leads the workgroup's pull requests (`HubLeadsSection.tsx`, owner order of 2026-12-28); while the hub has
// `mac_booking` on, the workgroup's booking of a dedicated Mac (`MacBookingSection.tsx`, ADR-1106), booked, given to an
// agent and ended by the writers of the workgroup. Last, for every reader:
// the release of the
// workgroup for production logs and the record of its log queries (`ProductionLogsSection.tsx`, ADR-775), switched by
// the organization's admins. The workgroup's deploy targets
// (`release/DeployTargetsSection.tsx`, ADR-849 section 4), created and retired by its writers.
import { type FormEvent, useEffect, useId, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { USER, WG } from '../../../core/log/state';
import { mergeRequestsOn } from '../../../core/work/features';
import { MergeGrantsSection } from '../../merges/MergeGrantsSection';
import { DeployTargetsSection, readersOf } from '../../release/DeployTargetsSection';
import { pullOnce } from '../../../core/tasks/pull';
import {
  type FieldError,
  KIND,
  parseSettings,
  orderOf,
  saveSettings,
  selectCurrent,
  SettingsError,
  type SettingsInput,
  settingsOf,
  toInput,
  type WorkgroupSettings,
} from '../../../core/wg-settings/settings';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { AgentDefaultSection } from './AgentDefaultSection';
import { AutoMergeSection } from './AutoMergeSection';
import { type Constraints, ConstraintsNotice, useConstraints } from './Constraints';
import { GithubDefault } from './GithubDefault';
import { HubLeadsSection } from './HubLeadsSection';
import { MacBookingSection } from './MacBookingSection';
import { MergeFields } from './MergeFields';
import { ProductionLogsSection } from './ProductionLogsSection';
import { ProfilesSection } from './ProfilesSection';
import { SupportSection } from './SupportSection';
import '../../../core/i18n/lazy/wg-settings';
import { CARD_FORM, CARD_SECTION, CARD_TITLE, FORM_AREA, FORM_LABEL } from '../../calm/Card';
import { Info, InfoRow } from '../../calm/Info';
import { Page, PageHead } from '../../calm/Page';
import { BUTTON, PRIMARY } from '../members/ActionDialog';
import { WorkgroupTabs } from '../workgroups/WorkgroupTabs';

interface Draft {
  readonly input: SettingsInput;
  /** The signed order (`orderOf`) of the settings the draft started from (or that saving it produced). */
  readonly from: string;
  readonly edited: boolean;
}

type Status =
  | { readonly kind: 'idle' }
  | { readonly kind: 'saving' }
  | { readonly kind: 'saved' }
  | { readonly kind: 'invalid'; readonly errors: readonly FieldError[] }
  | { readonly kind: 'conflict' }
  | { readonly kind: 'failed'; readonly code: string };

function ReadOnly({ settings }: { readonly settings: WorkgroupSettings }) {
  const { t } = useI18n();
  return (
    <dl className="flex flex-col gap-4" data-testid="wg-settings.view">
      <dt className="font-medium">{t('wg-settings.repositories.label')}</dt>
      <dd data-testid="wg-settings.view.repositories">
        {settings.repositories.length === 0 ? (
          t('wg-settings.repositories.none')
        ) : (
          <ul className="font-mono text-sm">
            {settings.repositories.map((repo) => (
              <li key={repo}>{repo}</li>
            ))}
          </ul>
        )}
      </dd>
      <dt className="font-medium">{t('wg-settings.protected.label')}</dt>
      <dd data-testid="wg-settings.view.protected">
        {settings.protected_branches.length === 0 ? (
          t('wg-settings.protected.none')
        ) : (
          <ul className="font-mono text-sm">
            {settings.protected_branches.map((pattern) => (
              <li key={pattern}>{pattern}</li>
            ))}
          </ul>
        )}
      </dd>
      <dd data-testid="wg-settings.view.draft">
        {settings.pr_draft_default ? t('wg-settings.draft.yes') : t('wg-settings.draft.no')}
      </dd>
    </dl>
  );
}

function Form({
  org,
  wg,
  constraints,
}: {
  readonly org: string;
  readonly wg: string;
  readonly constraints: Constraints;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const ids = { repos: useId(), patterns: useId(), draft: useId() };
  const current = useStore(
    useMemo(() => selectCurrent(wg), [wg]),
    app.store,
  );
  // the form's own values once edited or saved; without them (or once a newer event than an unedited draft
  // arrived) the form shows the newest settings – an edited draft warns instead (module comment)
  const [draft, setDraft] = useState<Draft | null>(null);
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const latest = orderOf(current);
  const own = draft !== null && (draft.edited || draft.from >= latest);
  const input = own ? draft.input : toInput(settingsOf(current));
  const from = own ? draft.from : latest;
  const edit = (next: Partial<SettingsInput>) => {
    setDraft({ input: { ...input, ...next }, from, edited: true });
    if (status.kind === 'saved') setStatus({ kind: 'idle' });
  };
  const showNewer = () => {
    setDraft(null);
    setStatus({ kind: 'idle' });
  };
  const save = async (overwrite: boolean) => {
    const parsed = parseSettings(input);
    if (!parsed.ok) {
      setStatus({ kind: 'invalid', errors: parsed.errors });
      return;
    }
    setStatus({ kind: 'saving' });
    try {
      const saved = await constraints.during(() =>
        saveSettings(app.tasks, { org, wg, settings: parsed.settings, base: from, overwrite }),
      );
      // what was typed while the save ran stays, now on top of the saved settings
      setDraft((last) =>
        last === null || last === draft
          ? { input: toInput(parsed.settings), from: saved.order, edited: false }
          : { ...last, from: saved.order },
      );
      // stored without published merge rules is not saved: the notice below the form says what holds and what to do
      setStatus({ kind: saved.publication.published ? 'saved' : 'idle' });
      await constraints.settled(saved);
    } catch (caught) {
      if (caught instanceof SettingsError && caught.code === 'settings_conflict') setStatus({ kind: 'conflict' });
      else setStatus({ kind: 'failed', code: caught instanceof SettingsError ? caught.code : errorCode(caught) });
    }
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void save(false);
  };
  // while a save runs, the newer event may be the own one: the hub streams it before its merge rules are published
  const conflict =
    status.kind === 'conflict' || (status.kind !== 'saving' && draft?.edited === true && latest > draft.from);
  return (
    <form className={CARD_FORM} onSubmit={submit} data-testid="wg-settings.form" noValidate>
      <div className={FORM_LABEL}>
        <InfoRow
          info={
            <Info topic={t('wg-settings.repositories.label')} testId="wg-settings.repositories.info">
              {t('wg-settings.repositories.hint')}
            </Info>
          }
        >
          <label htmlFor={ids.repos}>{t('wg-settings.repositories.label')}</label>
        </InfoRow>
        <textarea
          id={ids.repos}
          className={FORM_AREA}
          value={input.repositories}
          onChange={(event) => edit({ repositories: event.target.value })}
          spellCheck={false}
          data-testid="wg-settings.repositories"
        />
      </div>
      <div className={FORM_LABEL}>
        <InfoRow
          info={
            <Info topic={t('wg-settings.protected.label')} testId="wg-settings.protected.info">
              {t('wg-settings.protected.hint')}
            </Info>
          }
        >
          <label htmlFor={ids.patterns}>{t('wg-settings.protected.label')}</label>
        </InfoRow>
        <textarea
          id={ids.patterns}
          className={FORM_AREA}
          value={input.protectedBranches}
          onChange={(event) => edit({ protectedBranches: event.target.value })}
          spellCheck={false}
          data-testid="wg-settings.protected"
        />
      </div>
      <div className="flex min-h-11 items-center gap-2 text-sm">
        <input
          id={ids.draft}
          type="checkbox"
          className="h-5 w-5"
          checked={input.prDraftDefault}
          onChange={(event) => edit({ prDraftDefault: event.target.checked })}
          data-testid="wg-settings.draft"
        />
        <label htmlFor={ids.draft} className="flex min-h-11 items-center">
          {t('wg-settings.draft.label')}
        </label>
      </div>
      <MergeFields input={input} edit={edit} />
      {status.kind === 'invalid' && (
        <ul role="alert" className="text-red-800" data-testid="wg-settings.errors">
          {status.errors.map((item) => (
            <li key={`${item.field} ${item.line} ${item.code}`} data-testid="wg-settings.error" data-field={item.field}>
              {t(`wg-settings.error.${item.code}`, { line: item.line, value: item.value })}
            </li>
          ))}
        </ul>
      )}
      {conflict && (
        <div
          role="alert"
          className="flex flex-col gap-2 rounded-lg border border-amber-400 p-4"
          data-testid="wg-settings.conflict"
        >
          <p>{t('wg-settings.conflict')}</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={BUTTON} onClick={showNewer} data-testid="wg-settings.conflict.reload">
              {t('wg-settings.conflict.reload')}
            </button>
            <button
              type="button"
              className={BUTTON}
              onClick={() => void save(true)}
              data-testid="wg-settings.conflict.overwrite"
            >
              {t('wg-settings.conflict.overwrite')}
            </button>
          </div>
        </div>
      )}
      {status.kind === 'failed' && (
        <p role="alert" className="text-red-800" data-testid="wg-settings.failed">
          {t('wg-settings.failed', { reason: error(status.code).title })}
        </p>
      )}
      {status.kind === 'saved' && (
        <p role="status" data-testid="wg-settings.saved">
          {t('wg-settings.saved')}
        </p>
      )}
      <ConstraintsNotice constraints={constraints} at="save" writer />
      <button
        type="submit"
        className={`${PRIMARY} self-start`}
        disabled={status.kind === 'saving'}
        data-testid="wg-settings.save"
      >
        {status.kind === 'saving' ? t('wg-settings.saving') : t('wg-settings.save')}
      </button>
    </form>
  );
}

function Settings({ org, wg, writer }: { readonly org: string; readonly wg: string; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const [pulled, setPulled] = useState<'loading' | 'ready' | { readonly code: string }>('loading');
  const current = useStore(
    useMemo(() => selectCurrent(wg), [wg]),
    app.store,
  );
  useEffect(() => {
    let live = true;
    pullOnce(app.tasks, org, wg, { kinds: [KIND] }).then(
      () => live && setPulled('ready'),
      (caught: unknown) => live && setPulled({ code: errorCode(caught) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, wg]);
  const { state, userId } = useOrgView(org);
  // Another person's settings: signed by a principal the organization's log knows, whose rights are not this person's
  // (an agent signs with the rights of its person). A signer the log does not know says nothing, so the page asks.
  // The event's `scope_seq` goes along: only the hub's newest event is the one a publication would be for.
  const foreign =
    current.status === 'set' &&
    state !== null &&
    userId !== null &&
    state.principals.has(current.author) &&
    state.acting(current.author) !== userId
      ? current.seq
      : null;
  const constraints = useConstraints(org, wg, pulled === 'ready' ? orderOf(current) : null, writer, foreign);
  if (pulled === 'loading') return <p data-testid="wg-settings.loading">{t('wg-settings.loading')}</p>;
  if (pulled !== 'ready')
    return (
      <p role="alert" data-testid="wg-settings.load-failed">
        {error(pulled.code).title}
      </p>
    );
  return (
    <>
      <ConstraintsNotice constraints={constraints} at="top" writer={writer} />
      {current.status === 'none' && <p data-testid="wg-settings.defaults">{t('wg-settings.defaults')}</p>}
      {current.status === 'invalid' && (
        <p role="alert" data-testid="wg-settings.invalid">
          {t('wg-settings.invalid')}
        </p>
      )}
      {writer ? (
        <Form org={org} wg={wg} constraints={constraints} />
      ) : (
        <>
          <p data-testid="wg-settings.read-only">{t('wg-settings.read-only')}</p>
          <ReadOnly settings={settingsOf(current)} />
        </>
      )}
    </>
  );
}

export function WgSettingsScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const titleId = useId();
  const { app } = useAppEnv();
  const mergesOn = useStore(mergeRequestsOn, app.store);
  if (state === null)
    return (
      <p className="p-4" data-testid="wg-settings.unverified">
        {t('wg-settings.unverified')}
      </p>
    );
  if (userId === null || !state.canRead(userId, WG, wg))
    return (
      <p className="p-4" data-testid="wg-settings.not-found">
        {t('wg-settings.not-found')}
      </p>
    );
  // the design's page of the workgroup's settings (the prototype's `renderSettings`): its name as the heading (the page's
  // word where it has none yet) without a tool - the workgroup's tab bar is the way to its other pages -, each setting a card
  const name = directory.workgroups.get(wg);
  return (
    <Page head={<PageHead title={name ?? t('wg-settings.title')} testId="wg-settings" />} testId="wg-settings.screen">
      {/* the workgroup's own tab bar (the prototype's `wgTabs`), Settings current */}
      <WorkgroupTabs org={org} wg={wg} current="settings" />
      <section className={CARD_SECTION} aria-labelledby={`${titleId}-repos`} data-testid="wg-settings.repos">
        <h2 id={`${titleId}-repos`} className={CARD_TITLE}>
          {t('wg-settings.repositories.title')}
        </h2>
        <Settings key={wg} org={org} wg={wg} writer={state.canWriteWg(userId, wg)} />
      </section>
      {/* the prototype's order: repositories, default agent, rights profiles, auto-merge, GitHub account, production
          logs, DFX support; the Mac booking (no card of the prototype) between the GitHub account and the logs */}
      <AgentDefaultSection org={org} wg={wg} admin={state.isAdmin(userId)} />
      <ProfilesSection org={org} wg={wg} writer={state.canWriteWg(userId, wg)} admin={state.isAdmin(userId)} />
      <AutoMergeSection wg={wg} orgName={directory.orgName} admin={state.isAdmin(userId)} />
      {/* keyed by the workgroup, as Settings: its state, an error or a late answer of one workgroup never shows under
          another */}
      <HubLeadsSection key={wg} wg={wg} admin={state.isAdmin(userId)} />
      <GithubDefault
        org={org}
        wg={wg}
        orgName={directory.orgName}
        editable={state.isAdmin(userId) || state.canWriteWg(userId, wg)}
      />
      <MacBookingSection wg={wg} writer={state.canWriteWg(userId, wg)} />
      <ProductionLogsSection org={org} wg={wg} admin={state.isAdmin(userId)} />
      <DeployTargetsSection org={org} wg={wg} writer={state.canWriteWg(userId, wg)} members={readersOf(state, wg)} />
      {state.canRelease(userId, wg) && <SupportSection org={org} wg={wg} state={state} directory={directory} />}
      {mergesOn && (
        <MergeGrantsSection
          org={org}
          wg={wg}
          admin={state.isAdmin(userId)}
          candidates={[...state.principals.values()]
            .filter(
              (principal) =>
                principal.kind === USER && state.member(principal.id) !== null && state.canWriteWg(principal.id, wg),
            )
            .map((principal) => principal.id)
            .sort()}
          members={[...state.principals.values()]
            .filter((principal) => principal.kind === USER && state.member(principal.id) !== null)
            .map((principal) => principal.id)
            .sort()}
        />
      )}
    </Page>
  );
}
