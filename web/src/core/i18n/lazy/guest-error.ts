// The texts of the area `guest-error` (the error codes of a session's guest in the chat): used only by a lazily
// loaded chat item, so they are added to the catalogs when it loads, not with the first load (06-web.md section
// 12.2). Import this module for its effect from every part that shows a `guest-error.*` text.
import { extendCatalogs } from '..';
import de from './guest-error.de.json';
import en from './guest-error.en.json';

extendCatalogs('guest-error', { de, en });
