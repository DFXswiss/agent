// The texts of the area `workvm` (the work VM of a session: its states, sizes, resources and runs in the chat and
// the text protocol, the panel and the runtime of the session page): used only by lazily loaded screens and chat
// items, so they are added to the catalogs when the first of them loads, not with the first load (06-web.md section
// 12.2). Import this module for its effect from every part that shows a `workvm.*` text.
import { extendCatalogs } from '..';
import de from './workvm.de.json';
import en from './workvm.en.json';

extendCatalogs('workvm', { de, en });
