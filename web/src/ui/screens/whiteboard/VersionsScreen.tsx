// The versions of an entry of the organization's or a workgroup's whiteboard (06-web.md section 6.1), routes
// `/o/:org/whiteboard/:entry/history` and `/o/:org/w/:wg/whiteboard/:entry/history`; a board the user cannot read is
// "not found", as on the board itself.
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { type BoardLocation, canReadBoard, orgBoard, wgBoard } from '../../../core/whiteboards/location';
import { useI18n } from '../../i18n';
import { Unlocking } from '../../unlock/Unlocking';
import { VersionsPage } from '../../whiteboard/VersionsPage';
import { useOrgView } from '../tasks/hooks';

export function VersionsScreen() {
  const { org, wg, entry } = useParams() as { readonly org: string; readonly wg?: string; readonly entry: string };
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const location: BoardLocation = useMemo(() => (wg === undefined ? orgBoard(org) : wgBoard(org, wg)), [org, wg]);
  if (state === null || !canReadBoard(state, userId, location)) {
    const word = state === null ? 'loading' : 'not-found';
    return (
      <p className="p-4" data-testid={`whiteboard.${word}`}>
        {t(`whiteboard.${word}`)}
      </p>
    );
  }
  const page = <VersionsPage location={location} entry={entry} />;
  return wg === undefined ? (
    page
  ) : (
    <Unlocking org={org} wg={wg}>
      {page}
    </Unlocking>
  );
}
