// The login of a subscription no list holds, opened by its ID (`?login=<id>` of the notification that its address is not
// known, ADR-1892 section 6e; `core/subscriptions/unlisted.ts`): the same login a listed one has, headed by its own name
// or, without one, by the action - never by an ID. An own subscription's on "Model access" is opened there. An ID with
// nothing to log in shows nothing; a failed read says so.
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { requestErrorCode } from '../../core/requests/client';
import { type UnlistedLogin as Found, unlistedLogin } from '../../core/subscriptions/unlisted';
import { useI18n } from '../i18n';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { OrgProgramLogin } from './OrgProgramLogin';
import { SubscriptionLogin } from './SubscriptionLogin';
import '../../core/i18n/lazy/subscription-login';

type Read = { readonly found: Found | null } | { readonly code: string } | null;

export function UnlistedLogin({
  id,
  onDone,
  onClose,
}: {
  /** The record's ID; the caller mounts another ID anew (`key`). */
  readonly id: string;
  /** The login ended: the subscription has its address and is listed from now on. */
  readonly onDone: () => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const navigate = useNavigate();
  const [read, setRead] = useState<Read>(null);
  useEffect(() => {
    let live = true;
    unlistedLogin(app.tasks, id).then(
      (found) => {
        if (!live) return;
        if (found?.kind === 'page') void navigate(found.path);
        else setRead({ found });
      },
      (error: unknown) => live && setRead({ code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, id, navigate]);
  if (read === null) return null;
  if ('code' in read)
    return (
      <p role="alert" className="text-sm text-red-800" data-testid="subscriptions.login.failed" data-code={read.code}>
        {t('subscription-login.load-failed', { reason: reason(read.code) })}
      </p>
    );
  const { found } = read;
  if (found === null || found.kind === 'page') return null;
  return (
    <section
      className="flex flex-col gap-1"
      data-testid="subscriptions.login"
      data-key={id}
      data-mode={found.kind === 'link' ? found.input.mode : 'manual'}
    >
      <h2 className="font-semibold [overflow-wrap:anywhere]">{found.name ?? t('subscription-login.login-now')}</h2>
      {found.kind === 'link' ? (
        <SubscriptionLogin
          input={found.input}
          {...(found.org !== undefined && { org: found.org })}
          onDone={onDone}
          onClose={onClose}
        />
      ) : (
        <OrgProgramLogin
          target={{
            ...(found.org !== undefined && { org: found.org }),
            ...(found.subscriptionId !== undefined && { subscriptionId: found.subscriptionId }),
          }}
          onDone={onDone}
          onClose={onClose}
        />
      )}
    </section>
  );
}
