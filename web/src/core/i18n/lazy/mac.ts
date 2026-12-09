// The texts of the area `mac` (the dedicated Mac of a session: its states and reasons in the chat and the text
// protocol): used only by lazily loaded chat items, so they are added to the catalogs when the first of them loads,
// not with the first load (06-web.md section 12.2). Import this module for its effect from every part that shows a
// `mac.*` text.
import { extendCatalogs } from '..';
import de from './mac.de.json';
import en from './mac.en.json';

extendCatalogs('mac', { de, en });
