// The texts of the area `workgroups` (the workgroups of an organization and the line shown while they are unlocked):
// used only by lazily loaded screens, so they are added to the catalogs when the first of them loads, not with the
// first load (06-web.md section 12.2). Import this module for its effect from every part that shows a `workgroups.*`
// text; the navigation label of the first load is the area `workgroupnav`.
import { extendCatalogs } from '..';
import de from './workgroups.de.json';
import en from './workgroups.en.json';

extendCatalogs('workgroups', { de, en });
