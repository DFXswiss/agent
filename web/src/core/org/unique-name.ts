// The unique name of an organization in the client's addresses (ADR-2813, 06-web.md section 2.4). The names come with
// `GET /v1/me` alone (`orgs[].unique_name`, `orgs[].former_names`); nothing asks the hub to resolve one. Inside the app
// every path carries the org's ID (`inward`), the browser's address and every link carry its name (`outward`): the
// router's history (`ui/history.ts`) is the one place that translates, and the shell turns a name into the ID where
// the names were not known yet (`resolveOrg`). Only the segment after `/o/` is an org; everything else of an address
// stays as it is.
import { isRecord } from '../registry';

/** The body of `GET /v1/me`, null before it is known (`state.me.profile`). */
export type Profile = Readonly<Record<string, unknown>> | null;

/** What an org's addresses say: its current name (null without one) and the names it had before. */
export interface OrgNames {
  readonly current: string | null;
  readonly former: readonly string[];
}

const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';

/** The orgs of the profile with their IDs; a malformed entry is left out. */
function orgsOf(profile: Profile): { readonly id: string; readonly names: OrgNames }[] {
  const orgs: { id: string; names: OrgNames }[] = [];
  for (const org of Array.isArray(profile?.orgs) ? (profile.orgs as unknown[]) : []) {
    if (!isRecord(org) || !isText(org.org_id)) continue;
    // a hub from before the unique names sends neither field
    const current = isText(org.unique_name) ? org.unique_name : null;
    const former = Array.isArray(org.former_names) ? org.former_names.filter(isText) : [];
    orgs.push({ id: org.org_id, names: { current, former } });
  }
  return orgs;
}

/** The names of the org `org` (an ID) in `profile`. */
export function orgNames(profile: Profile, org: string): OrgNames {
  return orgsOf(profile).find(({ id }) => id === org)?.names ?? { current: null, former: [] };
}

/**
 * The ID of the user's org that `segment` (decoded) names, null for any other: an ID goes before a current name, a
 * current name before a former one.
 */
export function resolveOrg(profile: Profile, segment: string): string | null {
  const wanted = segment.toLowerCase();
  const orgs = orgsOf(profile);
  const found =
    orgs.find(({ id }) => id.toLowerCase() === wanted) ??
    orgs.find(({ names }) => names.current?.toLowerCase() === wanted) ??
    orgs.find(({ names }) => names.former.some((name) => name.toLowerCase() === wanted));
  return found?.id ?? null;
}

/** The current name of every org that has one, as one text: it changes exactly when an address changes. */
export function namingKey(profile: Profile): string {
  const named: string[] = [];
  for (const { id, names } of orgsOf(profile)) if (names.current !== null) named.push(`${id}=${names.current}`);
  return named.join('&');
}

// the router matches `/o/:org` without regard to capitals, so does this
const ORG_SEGMENT = /^(\/o\/)([^/?#]+)/i;

function decoded(segment: string): string | null {
  try {
    return decodeURIComponent(segment);
  } catch {
    return null;
  }
}

/** `path` (with or without query and fragment) with `replace` of the org its first segment after `/o/` names. */
function translate(profile: Profile, path: string, replace: (org: string) => string): string {
  return path.replace(ORG_SEGMENT, (whole: string, prefix: string, segment: string) => {
    const text = decoded(segment);
    const org = text === null ? null : resolveOrg(profile, text);
    return org === null ? whole : prefix + encodeURIComponent(replace(org));
  });
}

/** `path` as the app knows it: the org's ID in place of a current or former name. */
export function inward(profile: Profile, path: string): string {
  return translate(profile, path, (org) => org);
}

/** `path` as the address shows it: the org's current name in place of its ID or a former name; its ID without one. */
export function outward(profile: Profile, path: string): string {
  return translate(profile, path, (org) => orgNames(profile, org).current ?? org);
}
