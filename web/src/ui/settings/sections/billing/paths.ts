// The addresses of the billing of an organization (12-billing.md section 9): the page with the first ten rows of each
// list, and the list pages it leads to.
export type BillingList = 'credits' | 'days' | 'workgroups' | 'people' | 'prices' | 'market-prices';

export const billingPath = (org: string): string => `/o/${encodeURIComponent(org)}/billing`;
export const billingListPath = (org: string, list: BillingList): string => `${billingPath(org)}/${list}`;
