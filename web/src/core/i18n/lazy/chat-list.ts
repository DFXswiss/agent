// The texts of the area `chat-list` (the file changes of the chat timeline): used only by lazily loaded screens, so they are added to the catalogs when
// the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `chat-list.*` text.
import { extendCatalogs } from '..';
import de from './chat-list.de.json';
import en from './chat-list.en.json';

extendCatalogs('chat-list', { de, en });
