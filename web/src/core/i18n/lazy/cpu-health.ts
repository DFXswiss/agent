// The texts of the area `cpu-health` (the CPU health of VMs and work VMs and the memory inside VMs as charts on the
// monitoring page, CPU-HEALTH): used only by the lazily loaded monitoring screen, so they are added to the catalogs
// when it loads, not with the first load (06-web.md section 12.2). Import this module for its effect from every part
// that shows a `cpu-health.*` text.
import { extendCatalogs } from '..';
import de from './cpu-health.de.json';
import en from './cpu-health.en.json';

extendCatalogs('cpu-health', { de, en });
