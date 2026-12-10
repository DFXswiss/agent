// The texts of the area `vm-memory` (the memory of VMs on the devices, monitoring and fleet pages): used only by lazily loaded screens, so they are added to the catalogs when
// the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `vm-memory.*` text.
import { extendCatalogs } from '..';
import de from './vm-memory.de.json';
import en from './vm-memory.en.json';

extendCatalogs('vm-memory', { de, en });
