// Why the session runs on its model access (KONZEPT E-73, ADR-818 section 8; 06-web.md section 5.5): one line below
// the subscriptions that served it, from the hub's newest decision (`subscriptions.decision` of
// `GET /v1/sessions/{id}`): "Runs on <name> – 72.5% free, the most of the subscriptions it may use." The figure is the
// figure "net free" of "My subscriptions" the decision was made with, written as that page writes it (`freeText`);
// that it was the most is the hub's statement (`mostFree`) - nothing is computed or compared here (E-58). So is
// `inFlight`: another subscription had the higher figure and the sessions started on it since its reading put it
// behind the chosen one - then the line says that instead of "the most". A session that keeps its subscription, one
// on its owner's own access or on DFX access, one that waits on a subscription it cannot use now and one without any
// access say so with the hub's reason - for a session without an access with the text of the error catalog for that
// reason, not a second wording. A session that waits never says that it runs on the access it waits on: also not
// on its owner's own subscription or on DFX access. The other subscriptions are only counted: their list is the page
// "My subscriptions", which the line links to with the link the home screen and the settings already have
// (`shell.link.subscriptions`; E-61: no second view). A subscription is named as "My subscriptions" names it: a token
// file by its label, every subscription by its e-mail address with its second line in brackets (`fullName`, owner
// order of 2026-12-23), one no longer in the reader's list by that fact and its ID, one the hub sent without an ID by
// none.
// Nothing is shown for a session the hub never decided for (an older hub).
import { logTime } from '../../../core/calm/time';
import { Link } from 'react-router-dom';
import type { AccessCandidate, AccessDecision } from '../../../core/consumption/consumption';
import { localTimeZone } from '../../../core/i18n';
import '../../../core/i18n/lazy/consumption';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useOwnProgram, useSubscriptionRows } from '../../subscriptions/served';
import { useTexts } from '../../subscriptions/texts';

/** The reasons a session waits on the subscription its order names that have a sentence of their own (the hub's
 *  reasons of an excluded candidate, ADR-818 section 3); any other one is "cannot be used right now". */
const WAITS_ON: readonly string[] = ['used_up', 'refuses_model'];

type Texts = ReturnType<typeof useTexts>;
type ErrorOf = ReturnType<typeof useI18n>['error'];

/** The sentence of the ordered access (module comment). A session that waits does not run on the subscription its
 *  order names: it says why it waits on it. When the starts in flight decided (`inFlight`, the hub's statement) the
 *  chosen one is not called the freest. A session without an access says the text the error catalog has for the
 *  hub's reason (`model_access_unavailable`, `model_quota_exhausted`: the texts of the session's failure). */
function accessText(
  texts: Texts,
  error: ErrorOf,
  found: AccessDecision,
  name: (chosen: AccessCandidate) => string | null,
): string | null {
  const { t, freeText } = texts;
  const { chosen, kind } = found;
  if (chosen !== null) {
    const named = name(chosen);
    // a subscription without an address is not shown, with no text in its place (ADR-1892 section 6e)
    if (named === null) return null;
    if (found.wait !== null) {
      const why = chosen.reason !== null && WAITS_ON.includes(chosen.reason) ? chosen.reason : 'other';
      return t(`consumption.decision.chosen.waits.${why}`, { name: named });
    }
    if (chosen.freePercent === null) return t('consumption.decision.chosen.unread', { name: named });
    const key = found.inFlight ? 'flight' : found.mostFree ? 'most' : 'kept';
    return t(`consumption.decision.chosen.${key}`, { name: named, free: freeText(chosen.freePercent) });
  }
  // the hub orders a wait only on an access with a release time - the owner's own subscription (used up, or it
  // refused the session's model for a time: the decision names no cause for an own access, so its sentence says
  // both) or DFX access (used up); an API key never is -, and the session does not run on it
  if (found.wait !== null && (kind === 'subscription' || kind === 'platform'))
    return t(`consumption.decision.waits.${kind}`);
  if (kind === 'platform') return t('consumption.decision.platform');
  if (kind === 'subscription' || kind === 'api_key') return t(`consumption.decision.own.${kind}`);
  const reason = found.reason === null ? null : error(found.reason);
  return reason?.known === true ? reason.body : t('consumption.decision.none');
}

export function SessionAccess({ session }: { readonly session: string }) {
  const { app } = useAppEnv();
  const texts = useTexts();
  const { error } = useI18n();
  const { t, locale, fullName, titleById } = texts;
  const found = useStore((state) => state.sessions.details[session]?.subscriptions?.decision ?? null, app.store);
  // a subscription is named as "My subscriptions" names it (its address, `fullName`): its rows - the own and those of
  // other owners the reader's sessions may use - are read once, only when the chosen one is a subscription
  const chosenId = found?.chosen?.subscriptionId ?? null;
  const rows = useSubscriptionRows(chosenId !== null);
  const unlisted = useOwnProgram(rows !== null && chosenId !== null && !rows.has(chosenId));
  const now = useNow(true, 60_000);
  if (found === null) return null;
  const when = (at: number) => logTime(at, { locale, timeZone: localTimeZone(), now });
  const name = (chosen: AccessCandidate): string | null => {
    if (chosen.label !== null) return chosen.label;
    if (chosen.subscriptionId === null) return t('consumption.decision.unnamed');
    // while the list is not known by its ID; one it does not hold is the own login of the second program or not shown
    if (rows === null) return titleById(chosen.subscriptionId, null);
    const row = rows.get(chosen.subscriptionId);
    return row === undefined ? unlisted(chosen.subscriptionId) : fullName(row);
  };
  const eligible = found.candidates.filter((candidate) => candidate.eligible).length;
  const access = accessText(texts, error, found, name);
  const lines = access === null ? [] : [access];
  if (found.wait !== null)
    lines.push(t(`consumption.decision.wait${found.wait.dfxChoice ? '.dfx' : ''}`, { at: when(found.wait.until) }));
  if (found.candidates.length > 0)
    lines.push(t('consumption.decision.others', { eligible, excluded: found.candidates.length - eligible }));
  if (!found.applied) lines.push(t('consumption.decision.unapplied'));
  lines.push(t('consumption.decision.decided', { at: when(found.decidedAt) }));
  return (
    <p
      className="text-sm text-gray-700"
      data-testid="session.access"
      data-kind={found.kind ?? ''}
      data-most-free={String(found.mostFree)}
    >
      {lines.join(' ')}{' '}
      {/* a link at the end of the sentence, inside running text: an inline target (WCAG 2.5.8 exception, WEB-13) */}
      <Link
        className="text-blue-800 underline"
        to="/subscriptions/all"
        data-testid="session.access.link"
        data-inline-link=""
      >
        {t('shell.link.subscriptions')}
      </Link>
    </p>
  );
}
