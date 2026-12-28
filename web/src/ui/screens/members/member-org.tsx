// What the pages of the members of an organization share (06-web.md section 7.1): the verified log with the viewer's
// rights, the member rows, the hub's counts and accesses beside them, the dialogs of the actions of a row, and what
// stands in place of a page while the log is not read or the viewer is no member.
import '../../../core/i18n/lazy/members';
import { useCallback, useId, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { OrgState } from '../../../core/log/state';
import { loadAccess } from '../../../core/org/access';
import { type Planner, submitBatch, type SubmitProgress } from '../../../core/org/batch';
import {
  type Access,
  canManage,
  grantable,
  grantPlan,
  leavePlan,
  type MemberRow,
  memberRows,
  removePlan,
  rolePlan,
  ungrantPlan,
} from '../../../core/org/members';
import type { Directory } from '../../../core/tasks/directory';
import { directMessagesOn, workManagementOn } from '../../../core/work/features';
import { CLOCK_MS } from '../../calm/TimeLabel';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import { useAppEnv } from '../../shell/context';
import { APP_START } from '../login/StartRedirect';
import { conversationPath } from '../messages/paths';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { ASSIGNEE } from '../tasks/listAddress';
import { usePeopleCounts } from '../tasks/usePeopleCounts';
import { AccessDialog, type AccessReader, useAccess } from './AccessParts';
import { ActionDialog, FIELD, LABEL } from './ActionDialog';
import { type MemberColumnProps, memberName, type Open } from './MemberTable';
import { NameDialog } from './NameDialog';

const NO_ROWS: readonly MemberRow[] = [];
const NONE: readonly string[] = [];

/** The organization of a page of the members as the verified log and the viewer's rights show it. `everyone` reads the
 *  access of every member (the list page); without it the page reads that of the members its table shows
 *  (`setShown`). */
export function useMemberOrg(org: string, everyone: AccessReader | null = null) {
  const { app } = useAppEnv();
  const navigate = useNavigate();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const messages = useStore(directMessagesOn, app.store);
  const counted = useStore(workManagementOn, app.store);
  const [open, setOpen] = useState<Open | null>(null);
  // rebuilt only when the verified log, the user or the names change, not on every render
  const rows = useMemo(
    () => (state === null || userId === null ? NO_ROWS : memberRows(state, userId, directory)),
    [state, userId, directory],
  );
  const wgs = useMemo(() => (state === null ? NONE : [...state.workgroups.keys()].sort()), [state]);
  const orgs = useMemo(() => [org], [org]);
  const people = usePeopleCounts(counted && state !== null, orgs, null, NONE, wgs, NONE);
  // a member's name opens the task list filtered by the person (the list's `assignee`)
  const tasksOf = useCallback(
    (member: string) => `/o/${encodeURIComponent(org)}/tasks/all?${ASSIGNEE}=${encodeURIComponent(member)}`,
    [org],
  );
  const onWrite = useCallback((member: string) => void navigate(conversationPath(org, member)), [navigate, org]);
  // the accounts and access of the members, for an admin only (ADR-1811): read again whenever the log changes
  const member = state !== null && userId !== null && state.member(userId) !== null;
  const admin = member && canManage(state, userId);
  const [shown, setShown] = useState<readonly string[]>(NONE);
  // the member whose access is open is asked for as well once the table no longer shows them, so the dialog never shows
  // what an earlier read said
  const opened = open?.kind === 'access' ? open.member.id : null;
  const asked = useMemo(
    () => (opened === null || shown.includes(opened) ? shown : [...shown, opened]),
    [shown, opened],
  );
  const ofShown = useMemo<AccessReader | null>(
    () => (asked.length === 0 ? null : (context, id) => loadAccess(context, id, asked)),
    [asked],
  );
  const access = useAccess(org, admin ? (everyone ?? ofShown) : null, state);
  const now = useNow(admin, CLOCK_MS);
  const columns: MemberColumnProps = {
    admin,
    access: admin ? access.value : null,
    accessOrdered: everyone !== null,
    directory,
    onOpen: setOpen,
    messagesOrg: messages ? org : null,
    people: counted ? people.people : null,
    onWrite,
    tasksOf,
  };
  return {
    org,
    state,
    directory,
    member,
    admin,
    rows,
    access,
    setShown,
    now,
    columns,
    // while the hub counts the tasks per person (KEPT-COUNTS) the columns stay out and the page says so calmly
    counting: counted && people.counting !== undefined,
    open,
    setOpen,
  };
}

export type MemberOrg = ReturnType<typeof useMemberOrg>;

/** What stands in place of a page of the members: the log is not read yet, or the viewer is no member. */
export function MembersClosed({ view }: { readonly view: MemberOrg }) {
  const { t } = useI18n();
  return view.state === null ? (
    <p className="p-4" data-testid="members.loading">
      {t('members.loading')}
    </p>
  ) : (
    <p className="p-4" data-testid="members.not-found">
      {t('members.not-found')}
    </p>
  );
}

interface GrantDialogProps {
  readonly org: string;
  readonly member: MemberRow;
  readonly state: OrgState;
  readonly directory: Directory;
  readonly onClose: () => void;
}

function GrantDialog({ member, state, directory, onClose, org }: GrantDialogProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = useId();
  const choices = grantable(state, member.id);
  const [wg, setWg] = useState(choices[0]?.wg ?? '');
  const [access, setAccess] = useState<Access>('read');
  const [history, setHistory] = useState(false);
  return (
    <ActionDialog
      title={t('members.grant.title', { name: memberName(t, member) })}
      testId="members.grant"
      confirmLabel={t('members.grant.confirm')}
      ready={wg !== ''}
      run={(progress) => submitBatch(app.tasks, org, grantPlan(member.id, wg, access, history), progress)}
      onDone={onClose}
      onClose={onClose}
    >
      {choices.length === 0 ? (
        <p data-testid="members.grant.none">{t('members.grant.none')}</p>
      ) : (
        <div className="flex flex-col gap-4">
          <div className={LABEL}>
            <label htmlFor={id}>{t('members.grant.workgroup')}</label>
            <PickerSelect
              id={id}
              className={FIELD}
              options={choices.map((choice) => ({
                value: choice.wg,
                label: directory.workgroups.get(choice.wg) ?? t('members.wg.unnamed'),
              }))}
              value={wg}
              onChange={setWg}
              testId="members.grant.wg"
            />
          </div>
          <label className={LABEL}>
            {t('members.grant.access')}
            <select
              className={FIELD}
              value={access}
              onChange={(event) => setAccess(event.target.value as Access)}
              data-testid="members.grant.access"
            >
              <option value="read">{t('members.access.read')}</option>
              <option value="write">{t('members.access.write')}</option>
            </select>
          </label>
          <label className="flex min-h-11 items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={history}
              onChange={(event) => setHistory(event.target.checked)}
              data-testid="members.grant.history"
            />
            <span>{t('members.grant.history')}</span>
          </label>
        </div>
      )}
    </ActionDialog>
  );
}

/** The dialog of the action a row or the page opened (`view.setOpen`), none while nothing is open. */
export function MemberDialogs({ view }: { readonly view: MemberOrg }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const navigate = useNavigate();
  const { org, directory, open, now } = view;
  const close = () => view.setOpen(null);
  const run = (planner: Planner) => (progress: (step: SubmitProgress) => void) =>
    submitBatch(app.tasks, org, planner, progress);
  if (open === null || view.state === null) return null;
  const { state } = view;
  // the hub's newest figures of the member whose access is open
  const info = view.access.value?.members.get(open.kind === 'access' ? open.member.id : '');
  return (
    <>
      {open.kind === 'role' && (
        <ActionDialog
          title={t('members.role.title', { name: memberName(t, open.member) })}
          testId="members.role"
          confirmLabel={open.member.role === 'admin' ? t('members.role.to-member') : t('members.role.to-admin')}
          run={run(rolePlan(open.member.id, open.member.role === 'admin' ? 'member' : 'admin'))}
          onDone={close}
          onClose={close}
        >
          {open.member.role === 'admin' && <p data-testid="members.role.demote">{t('members.role.demote')}</p>}
        </ActionDialog>
      )}
      {open.kind === 'remove' && (
        <ActionDialog
          title={t('members.remove.title', { name: memberName(t, open.member) })}
          testId="members.remove"
          confirmLabel={t('members.remove.confirm')}
          danger
          run={run(removePlan(open.member.id))}
          onDone={close}
          onClose={close}
        >
          <p>{t('members.remove.body')}</p>
        </ActionDialog>
      )}
      {open.kind === 'ungrant' && (
        <ActionDialog
          title={t('members.ungrant.title', {
            name: memberName(t, open.member),
            wg: directory.workgroups.get(open.wg) ?? t('members.wg.unnamed'),
          })}
          testId="members.ungrant"
          confirmLabel={t('members.ungrant.confirm')}
          danger
          run={run(ungrantPlan(open.member.id, open.wg))}
          onDone={close}
          onClose={close}
        >
          <p>{open.member.role === 'admin' ? t('members.ungrant.admin-body') : t('members.remove.body')}</p>
        </ActionDialog>
      )}
      {open.kind === 'name' && (
        <NameDialog org={org} subject={open.member.id} current={open.member.name ?? ''} onClose={close} />
      )}
      {open.kind === 'grant' && (
        <GrantDialog org={org} member={open.member} state={state} directory={directory} onClose={close} />
      )}
      {/* after a failed read the page shows no figures, so none here either */}
      {info !== undefined && open.kind === 'access' && state.member(open.member.id) !== null && (
        <AccessDialog org={org} info={info} name={memberName(t, open.member)} now={now} onClose={close} />
      )}
      {open.kind === 'leave' && (
        <ActionDialog
          title={t('members.leave.title')}
          testId="members.leave-dialog"
          confirmLabel={t('members.leave.confirm')}
          danger
          run={run(leavePlan())}
          onDone={() => {
            close();
            void app.loadMe().finally(() => navigate(APP_START));
          }}
          onClose={close}
        >
          <p>{t('members.leave.body')}</p>
        </ActionDialog>
      )}
    </>
  );
}
