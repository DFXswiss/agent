// The open pull request overview of an organization (ADR-1516), route `/o/:org/open-pulls`: by the owner's order the
// page's whole content is one table with the two columns "Repository" and "Open PRs" - no heading, figure, note,
// control or other text (the narrow exceptions of ADR-1516 section 4 to C3, C14 and E-61). Its rows are the
// repositories of the organization's setting (`/o/:org/settings/pull-overview`) in their order, as the hub answers them
// (`GET /v1/orgs/{org}/pulls/open-counts`, read with every visit and again on every live frame `pulls` of the org); a
// count the hub does not hold shows a dash, never a zero. The page computes nothing and keeps nothing across loads
// (owner rule 2026-12-10). Before the first answer and after a failed read the table has no row.
import { useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import '../../../core/i18n/lazy/repos';
import { loadOpenCounts, type OpenCount } from '../../../core/repos/openCounts';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useChanges } from '../repos/hooks';

/** The most rows the setting holds (`MAX_REPOS` of `agent_hub.pulls.overview`): the table shows every one. */
export const MAX_ROWS = 50;

/** The counts of `org`, read again on every live frame; an answer a newer read replaced is dropped. */
export function useOpenCounts(org: string): readonly OpenCount[] {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  const [rows, setRows] = useState<{ readonly org: string; readonly rows: readonly OpenCount[] } | null>(null);
  const read = useCallback(() => {
    let current = true;
    loadOpenCounts(app.tasks, org).then(
      (found) => {
        if (current) setRows({ org, rows: found });
      },
      () => {
        if (current) setRows({ org, rows: [] });
      },
    );
    return () => {
      current = false;
    };
  }, [app, org]);
  useEffect(() => read(), [read, changes]);
  return rows?.org === org ? rows.rows : [];
}

export function OpenPullsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const rows = useOpenCounts(org);
  const columns: Column<OpenCount>[] = [
    { id: 'repo', header: t('repos.open.column.repo'), cell: (row) => row.repo },
    {
      id: 'open',
      header: t('repos.open.column.open'),
      align: 'end',
      cell: (row) =>
        row.open === null ? (
          <span data-testid="open-pulls.absent">{t('repos.ci.absent')}</span>
        ) : (
          formatNumber(row.open, locale)
        ),
    },
  ];
  return (
    <main className="mx-auto flex w-full min-w-0 max-w-3xl flex-col p-4" data-testid="open-pulls">
      <ResponsiveTable<OpenCount>
        label={t('repos.open.label')}
        columns={columns}
        rows={rows}
        getKey={(row) => row.repo}
        limit={MAX_ROWS}
        rowAttributes={(row) => ({ 'data-repo': row.repo })}
        testId="open-pulls.table"
      />
    </main>
  );
}
