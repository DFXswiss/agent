// Settings section "Organization skills" (06-web.md section 8.2b, ADR-433 sections 1 and 6) of the active
// organization: the source of the team's Claude Code skills (a GitHub repository, a branch or commit and the path of
// its manifest), the workgroup overrides, the source each workgroup's sessions use, and the newest starts with the
// commit they were pinned to or their error. Admins set and remove a source for the organization or one workgroup
// (`core/org-skills/skills.ts`, a sealed `settings.skills` event); members read it. There is no default.
import { type FormEvent, useCallback, useEffect, useState } from 'react';
import { formatEventTime, localTimeZone } from '../../../../core/i18n';
import {
  loadRecent,
  loadSources,
  parseSource,
  type RecentStart,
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
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useDirectory } from '../../../screens/tasks/hooks';
import { useAppEnv } from '../../../shell/context';
import { ActiveOrg } from '../../ActiveOrg';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';

const INPUT = 'min-h-11 rounded border border-gray-400 px-3 font-mono text-sm';
const EMPTY: SkillSource = { repo: '', ref: '', manifest: '' };

type Status =
  'idle' | 'saving' | 'saved' | 'removed' | { readonly field: 'repo' | 'ref' | 'manifest' } | { readonly code: string };

function SourceText({ setting, testId }: { readonly setting: SourceSetting | undefined; readonly testId: string }) {
  const { t } = useI18n();
  if (setting === undefined || setting.status === 'removed')
    return <span data-testid={testId}>{t('settings.skills.none')}</span>;
  if (setting.status !== 'set' || setting.source === null)
    return (
      <span className="text-red-800" data-testid={testId} data-status={setting.status}>
        {t('settings.skills.invalid')}
      </span>
    );
  const { repo, ref, manifest } = setting.source;
  return (
    <span className="font-mono text-sm" data-testid={testId} data-status="set">
      {t('settings.skills.source', { repo, ref, manifest })}
    </span>
  );
}

function RecentStarts({ org, wg }: { readonly org: string; readonly wg: string | null }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  // the audit time in the user's locale and zone (06-web.md section 2.5), like the other audit lists
  const when = (at: string) =>
    formatEventTime(Date.parse(at), { locale, timeZone: localTimeZone(), now: app.tasks.now() });
  const reason = useReason();
  const [rows, setRows] = useState<readonly RecentStart[] | { readonly code: string } | null>(null);
  const load = useCallback(
    () => loadRecent(app.tasks, org, wg).then(setRows, (error: unknown) => setRows({ code: requestErrorCode(error) })),
    [app, org, wg],
  );
  useEffect(() => {
    void load();
  }, [load]);
  if (rows === null) return <p data-testid="skills.recent.loading">{t('settings.skills.recent.loading')}</p>;
  if (!Array.isArray(rows))
    return (
      <p role="alert" data-testid="skills.recent.failed">
        {t('settings.skills.recent.failed', { reason: reason((rows as { code: string }).code) })}
      </p>
    );
  if (rows.length === 0) return <p data-testid="skills.recent.empty">{t('settings.skills.recent.empty')}</p>;
  return (
    <ul className="flex flex-col gap-1 text-sm" data-testid="skills.recent">
      {rows.map((row, index) => (
        <li key={index} data-testid="skills.recent.row" data-outcome={row.outcome ?? ''}>
          {row.outcome === 'loaded'
            ? t('settings.skills.recent.loaded', {
                at: when(row.at),
                sha: (row.sha ?? '').slice(0, 12),
                count: row.skills ?? 0,
              })
            : t('settings.skills.recent.failed-start', { at: when(row.at), error: row.error ?? '' })}
        </li>
      ))}
    </ul>
  );
}

export function OrgSkills({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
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
  if (log === null) return <p data-testid="skills.loading">{t('settings.skills.loading')}</p>;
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
    <div className="flex flex-col gap-3" data-testid="skills.section">
      <p className="text-sm text-gray-600">{t('settings.skills.intro')}</p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm" data-testid="skills.sources">
        <dt className="font-medium">{t('settings.skills.org')}</dt>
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
                t('settings.skills.none')
              ) : used.origin === 'wg' ? (
                <SourceText setting={used} testId="skills.wg-source" />
              ) : (
                t('settings.skills.inherited')
              )}
            </dd>,
          ];
        })}
      </dl>
      {admin ? (
        <form className="flex flex-col gap-2" onSubmit={submit} data-testid="skills.form">
          <label className="flex flex-col gap-1">
            {t('settings.skills.target')}
            <select
              className={INPUT}
              value={target}
              onChange={(event) => setTarget(event.target.value)}
              data-testid="skills.target"
            >
              <option value={org}>{t('settings.skills.org')}</option>
              {workgroups.map((wg) => (
                <option key={wg} value={wg}>
                  {name(wg)}
                </option>
              ))}
            </select>
          </label>
          {(['repo', 'ref', 'manifest'] as const).map((field) => (
            <label key={field} className="flex flex-col gap-1">
              {t(`settings.skills.${field}`)}
              <input
                className={INPUT}
                value={input[field]}
                placeholder={t(`settings.skills.${field}.placeholder`)}
                onChange={(event) => setInput({ ...input, [field]: event.target.value })}
                disabled={busy}
                data-testid={`skills.${field}`}
              />
            </label>
          ))}
          <div className="flex flex-wrap gap-2">
            <button type="submit" className={PRIMARY} disabled={busy} data-testid="skills.save">
              {t('settings.skills.save')}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={busy || sources.get(target) === undefined || sources.get(target)!.status === 'removed'}
              onClick={() => void save(null)}
              data-testid="skills.remove"
            >
              {t('settings.skills.remove')}
            </button>
          </div>
        </form>
      ) : (
        <p className="text-sm text-gray-600" data-testid="skills.read-only">
          {t('settings.skills.admins-only')}
        </p>
      )}
      {status === 'saved' && (
        <p role="status" data-testid="skills.saved">
          {t('settings.skills.saved')}
        </p>
      )}
      {status === 'removed' && (
        <p role="status" data-testid="skills.removed">
          {t('settings.skills.removed')}
        </p>
      )}
      {typeof status === 'object' && 'field' in status && (
        <p role="alert" data-testid="skills.field-invalid" data-field={status.field}>
          {t(`settings.skills.${status.field}.invalid`)}
        </p>
      )}
      {typeof status === 'object' && 'code' in status && (
        <p role="alert" data-testid="skills.save-failed" data-code={status.code}>
          {t('settings.skills.save-failed', { reason: reason(status.code) })}
        </p>
      )}
      <h3 className="font-semibold">{t('settings.skills.recent')}</h3>
      <RecentStarts org={org} wg={null} />
    </div>
  );
}

export function OrgSkillsSection() {
  const { app } = useAppEnv();
  const org = useStore((state) => state.session.activeOrg, app.store);
  return (
    <div className="flex flex-col gap-3" data-testid="skills.root">
      <ActiveOrg testId="skills.org" />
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
