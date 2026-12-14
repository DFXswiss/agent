// The texts of the area `glance` (the head of the task page with the task at a glance, contracts/changes/TASK-GLANCE.md):
// added to the catalogs when the task page loads, not with the first load (06-web.md section 12.2). Import this module
// for its effect from every part that shows a `glance.*` text.
import { extendCatalogs } from '..';
import de from './glance.de.json';
import en from './glance.en.json';

extendCatalogs('glance', { de, en });
