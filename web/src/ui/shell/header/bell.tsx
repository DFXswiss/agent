// The notification bell in the header (06-web.md section 6.2), shown only while signed in: like every header item its
// code – the bell, its toasts and the texts of every notification kind (`ui/shell/bell/Bell.tsx`) – loads with the
// first signed-in screen (`../HeaderSignedIn.tsx`), not with the first load of the app (06-web.md section 12.2), so the
// sign-in screen carries none of it.
import { Bell } from '../bell/Bell';

export const headerItem = { id: 'bell', order: 20, Component: Bell };
