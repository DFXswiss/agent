// Settings section "Organization skills" (06-web.md section 8.2b, ADR-433 sections 1 and 6) of the active
// organization: the source of the team's Claude Code skills (a GitHub repository, a branch or commit and the path of
// its manifest), the workgroup overrides and the source each workgroup's sessions use. Admins set and remove a source
// for the organization or one workgroup (`core/org-skills/skills.ts`, a sealed `settings.skills` event); members read
// it. There is no default. The starts with the commit they were pinned to or their error are the org audit's
// `session.skills` rows: their one place is the audit of the organization, linked here (E-61, ADR-642). Its texts are
// the lazy area `orgskills`, loaded with the settings screen, not with the first load (06-web.md section 12.2).
import { type FormEvent, useEffect, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import '../../../../core/i18n/lazy/orgskills';
import {
  AUDIT_ACTION,
  loadSources,
  parseSource,
  saveSource,
  selectSources,
  SkillsError,
  type SkillSource,
  type SourceSetting,
  usedSource,
} from '../../../../core/org-skills/skills';
import { requestErrorCode } from '../../../../core/requests/client';
import { orgEntry } from '../../../../core/store/slices/orgs';
import type { SettingsSection } from '../../../registries/settings-sections';
import { Info, InfoRow } from '../../../calm/Info';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { PickerSelect } from '../../../lists/PickerSelect';
import { useDirectory } from '../../../screens/tasks/hooks';
import { useAppEnv } from '../../../shell/context';
import { ActiveOrg } from '../../ActiveOrg';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';

const INPUT = 'min-h-11 rounded border border-gray-400 px-4 font-mono text-sm';
const EMPTY: SkillSource = { repo: '', ref: '', manifest: '' };

type Status =
  'idle' | 'saving' | 'saved' | 'removed' | { readonly field: 'repo' | 'ref' | 'manifest' } | { readonly code: string };

function SourceText({ setting, testId }: { readonly setting: SourceSetting | undefined; readonly testId: string }) {
  const { t } = useI18n();
  if (setting === undefined || setting.status === 'removed')
    return <span data-testid={testId}>{t('orgskills.none')}</span>;
  if (setting.status !== 'set' || setting.source === null)
    return (
      <span className="text-red-800" data-testid={testId} data-status={setting.status}>
        {t('orgskills.invalid')}
      </span>
    );
  const { repo, ref, manifest } = setting.source;
  return (
    <span className="font-mono text-sm" data-testid={testId} data-status="set">
      {t('orgskills.source', { repo, ref, manifest })}
    </span>
  );
}

export function OrgSkills({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const id = useId();
  const log = useStore((state) => orgEntry(state.orgs, org).log, app.store);
  const userId = useStore((state) => state.me.userId, app.store);
  const sources = useStore(selectSources(org), app.store);
  const directory = useDirectory(org, log !== null);
  const [target, setTarget] = useState(org);
  const [input, setInput] = useState<SkillSource>(EMPTY);
  const [status, setStatus] = useState<Status>('idle');
  useEffect(() => {
    if (log !== null) loadSources(app.tasks, org).catch(() => 0);
  }, [app, org, log]);
  if (log === null) return <p data-testid="skills.loading">{t('orgskills.loading')}</p>;
  const admin = userId !== null && log.state.isAdmin(userId);
  const workgroups = [...log.state.workgroups.keys()];
  const name = (wg: string) => directory.workgroups.get(wg) ?? wg;
  const busy = status === 'saving';
  const save = async (source: SkillSource | null) => {
    setStatus('saving');
    try {
      await saveSource(app.tasks, { org, target, source });
      setStatus(source === null ? 'removed' : 'saved');
    } catch (error) {
      // a refusal of the save itself (no current org key, a blocked org, a workgroup that is gone) names its own code
      setStatus({ code: error instanceof SkillsError ? error.code : requestErrorCode(error) });
    }
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const parsed = parseSource(input);
    if ('error' in parsed) setStatus({ field: parsed.error });
    else void save(parsed.source);
  };
  return (
    <div className="flex flex-col gap-4" data-testid="skills.section">
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm" data-testid="skills.sources">
        <dt className="font-medium">{t('orgskills.org')}</dt>
        <dd>
          <SourceText setting={sources.get(org)} testId="skills.org-source" />
        </dd>
        {workgroups.map((wg) => {
          const used = usedSource(sources, org, wg);
          return [
            <dt key={`${wg}-name`} className="font-medium">
              {name(wg)}
            </dt>,
            <dd key={`${wg}-used`} data-testid="skills.wg" data-wg={wg} data-origin={used?.origin ?? 'none'}>
              {used === null ? (
                t('orgskills.none')
              ) : used.origin === 'wg' ? (
                <SourceText setting={used} testId="skills.wg-source" />
              ) : (
                t('orgskills.inherited')
              )}
            </dd>,
          ];
        })}
      </dl>
      {/* who reads what the source holds is a consent: it stays in the open (C15) */}
      <p className="text-sm text-gray-700" data-testid="skills.readers">
        {t('orgskills.readers')}
      </p>
      {admin ? (
        <form className="flex flex-col gap-2" onSubmit={submit} data-testid="skills.form">
          <div className="flex flex-col gap-1">
            <label htmlFor={id}>{t('orgskills.target')}</label>
            <PickerSelect
              id={id}
              className={INPUT}
              options={[
                { value: org, label: t('orgskills.org') },
                ...workgroups.map((wg) => ({ value: wg, label: name(wg) })),
              ]}
              value={target}
              onChange={setTarget}
              testId="skills.target"
            />
          </div>
          {(['repo', 'ref', 'manifest'] as const).map((field) => (
            <label key={field} className="flex flex-col gap-1">
              {t(`orgskills.${field}`)}
              <input
                className={INPUT}
                value={input[field]}
                placeholder={t(`orgskills.${field}.placeholder`)}
                onChange={(event) => setInput({ ...input, [field]: event.target.value })}
                disabled={busy}
                data-testid={`skills.${field}`}
              />
            </label>
          ))}
          <div className="flex flex-wrap gap-2">
            <button type="submit" className={PRIMARY} disabled={busy} data-testid="skills.save">
              {t('orgskills.save')}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={busy || sources.get(target) === undefined || sources.get(target)!.status === 'removed'}
              onClick={() => void save(null)}
              data-testid="skills.remove"
            >
              {t('orgskills.remove')}
            </button>
          </div>
        </form>
      ) : (
        <p className="text-sm text-gray-600" data-testid="skills.read-only">
          {t('orgskills.admins-only')}
        </p>
      )}
      {status === 'saved' && (
        <p role="status" data-testid="skills.saved">
          {t('orgskills.saved')}
        </p>
      )}
      {status === 'removed' && (
        <p role="status" data-testid="skills.removed">
          {t('orgskills.removed')}
        </p>
      )}
      {typeof status === 'object' && 'field' in status && (
        <p role="alert" data-testid="skills.field-invalid" data-field={status.field}>
          {t(`orgskills.${status.field}.invalid`)}
        </p>
      )}
      {typeof status === 'object' && 'code' in status && (
        <p role="alert" data-testid="skills.save-failed" data-code={status.code}>
          {t('orgskills.save-failed', { reason: reason(status.code) })}
        </p>
      )}
      <p className="text-sm" data-testid="skills.audit">
        <Link
          className="inline-flex min-h-11 items-center underline"
          to={`/o/${encodeURIComponent(org)}/audit?action=${AUDIT_ACTION}`}
          data-testid="skills.audit-link"
        >
          {t('orgskills.audit.link')}
        </Link>
      </p>
    </div>
  );
}

export function OrgSkillsSection() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const org = useStore((state) => state.session.activeOrg, app.store);
  return (
    <div className="flex flex-col gap-4" data-testid="skills.root">
      <InfoRow
        info={
          <Info topic={t('settings.skills.title')} testId="skills.info">
            {t('orgskills.source.info')}
          </Info>
        }
      >
        <ActiveOrg testId="skills.org" />
      </InfoRow>
      {org !== null && <OrgSkills key={org} org={org} />}
    </div>
  );
}

export const section: SettingsSection = {
  id: 'org-skills',
  order: 32,
  titleKey: 'settings.skills.title',
  page: 'skills',
  Component: OrgSkillsSection,
};
