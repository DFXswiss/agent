// The texts of the area `credentials` (the stored credentials under "AI subscriptions › Model access", their forms,
// checks and releases, and the credential fields of the Telegram, GitHub, personal rules and subscription sections):
// used only by lazily loaded settings sections, so they are added to the catalogs when the first of them loads, not
// with the first load (06-web.md section 12.2). Import this module for its effect from every part that shows a
// `credentials.*` text; the names of the credential kinds and the rotation notice of the header, in the first load,
// are the area `credentials-shell`.
import { extendCatalogs } from '..';
import de from './credentials.de.json';
import en from './credentials.en.json';

extendCatalogs('credentials', { de, en });
