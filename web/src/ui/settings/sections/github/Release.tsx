// The release of the own GitHub connection to workgroups (KONZEPT E-72 point 1B, ADR-636) with the shared release
// control of the mailboxes (`settings/ReleaseChoice.tsx`): the agents of the user's tasks act with the user's own
// GitHub accounts only in the checked workgroups. Saved sealed in the primary record (`releaseGithub`); nothing checked
// = they act for no task. Its own texts load with the settings section (the mailbox texts load lazily with theirs).
import '../../../../core/i18n/lazy/github';
import { releaseGithub } from '../../../../core/github/release';
import { Info } from '../../../calm/Info';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { ReleaseChoice } from '../../ReleaseChoice';

export function GithubRelease({ wgs }: { readonly wgs: readonly string[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  return (
    <ReleaseChoice
      wgs={wgs}
      save={(chosen) => releaseGithub(app.tasks, chosen)}
      testId="github.release"
      info={
        <Info topic={t('github.release.label')} testId="github.release.info">
          {t('github.release.label.info')}
        </Info>
      }
      texts={{
        label: t('github.release.label'),
        intro: t('github.release.intro'),
        none: t('github.release.none'),
        save: t('github.release.save'),
        saved: t('github.release.saved'),
        failed: (reason) => t('github.release.failed', { reason }),
        workgroup: (workgroup, org) => t('github.release.workgroup', { workgroup, org }),
      }}
    />
  );
}
