// The texts of the area `handling` (how a task is handled, ADR-1012, 06-web.md section 8.6): used only by lazily
// loaded parts – the composer, the capture form, the task page, the task overview and the page "Task handling" – so
// they are added to the catalogs when the first of them loads (06-web.md section 12.2). Import this module for its
// effect from every part that shows a `handling.*` text.
import { extendCatalogs } from '..';
import de from './handling.de.json';
import en from './handling.en.json';

extendCatalogs('handling', { de, en });
