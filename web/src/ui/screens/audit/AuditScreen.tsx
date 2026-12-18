// The audit screen (06-web.md section 9.2, route `/o/:org/audit`, right org:member; an admin sees every row of the org,
// a member the rows of the workgroups it reads and its own actions, 03-api.md section 4.11). Admins verify the chain.
// The design's page: the head with the 26 px heading, then the filter card and the card table of the rows.
import { useParams } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { AuditView } from './AuditView';
import { Page, PageHead } from '../../calm/Page';

export function AuditScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  return (
    <Page head={<PageHead title={t('audit.title')} testId="audit.head" />} testId="audit.screen">
      <AuditView org={org} task={null} listId="audit" />
    </Page>
  );
}
