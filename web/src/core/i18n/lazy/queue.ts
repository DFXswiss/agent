// The texts of the area `queue` (the prompt queue of a shared session): used only by lazily loaded screens, so they are added to the catalogs when
// the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `queue.*` text.
import { extendCatalogs } from '..';
import de from './queue.de.json';
import en from './queue.en.json';

extendCatalogs('queue', { de, en });
