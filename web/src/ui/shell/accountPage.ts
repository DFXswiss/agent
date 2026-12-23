// The pages of the category "Account" (ADR-765): apart from the account menu, which loads with the first signed-in
// screen (`HeaderSignedIn.tsx`), so the first load carries none of the menu's code.

/** Whether `pathname` is a page of the category "Account" (`/settings` and the pages below it). */
export function isAccountPage(pathname: string): boolean {
  return pathname === '/settings' || pathname.startsWith('/settings/');
}
