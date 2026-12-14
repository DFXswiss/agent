// Opening a notification (06-web.md section 6.2), shared by the notification center and the header bell; a module of
// its own so the bell in the start bundle does not pull the whole screen in (06-web.md section 12.2).
import { useNavigate } from 'react-router-dom';
import { meOrgs } from '../../../core/account/session';
import { readNotification } from '../../../core/notifications/actions';
import { notificationOrg, notificationTarget, targetFeature } from '../../../core/notifications/text';
import type { NotificationRow } from '../../../core/store/slices/notifications';
import { featureOn } from '../../../core/work/features';
import { useAppEnv } from '../../shell/context';

/** Marks a row read (best effort: navigation never waits for a failure) and opens the hub's target; the viewer's
 *  membership of the row's organization is the client's own check (`notificationTarget`). A target whose feature the
 *  hub has switched off (`targetFeature`) has no route: the row is only marked read. */
export function useOpen(): (row: NotificationRow) => Promise<void> {
  const { app } = useAppEnv();
  const navigate = useNavigate();
  return async (row) => {
    if (row.read_at === null) await readNotification(app.tasks, row.notification_id).catch(() => undefined);
    const feature = targetFeature(row);
    if (feature !== null && !featureOn(app.store.getState().config.config, feature)) return;
    const member = meOrgs(app.store.getState().me.profile).some((org) => org.org_id === row.org_id);
    const org = notificationOrg(row, member);
    if (org !== null && app.store.getState().session.activeOrg !== org) {
      // a target without the organization in its path shows the active one (the settings of a failed skill source)
      app.activate(org);
      app.rememberOrg(org);
    }
    navigate(notificationTarget(row, member));
  };
}
