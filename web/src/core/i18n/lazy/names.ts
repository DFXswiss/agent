// The texts of the area `names` (unknown or provisional names of people, devices, tasks and workgroups, and the
// dialog that gives a name): used only by lazily loaded screens, so they are added to the catalogs when the first of
// them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from every part
// that shows a `names.*` text.
import { extendCatalogs } from '..';
import de from './names.de.json';
import en from './names.en.json';

extendCatalogs('names', { de, en });
