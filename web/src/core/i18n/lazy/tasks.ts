// The texts of the area `tasks` (the task overview and list, their table, grouping and counters, the task lines of the
// start page, the task page and its tab "Details"): used only by lazily loaded parts, so they are added to the catalogs
// when the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `tasks.*` text.
import { extendCatalogs } from '..';
import de from './tasks.de.json';
import en from './tasks.en.json';

extendCatalogs('tasks', { de, en });
