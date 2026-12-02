// The texts of the area `deviceload` (the admin page "Device load" and the status badge of a VM, 08-monitoring.md
// section 6): used only by the lazily loaded monitoring screen, so they are added to the catalogs when it loads, not
// with the first load (06-web.md section 12.2). Import this module for its effect from every part that shows a
// `deviceload.*` text.
import { extendCatalogs } from '..';
import de from './deviceload.de.json';
import en from './deviceload.en.json';

extendCatalogs('deviceload', { de, en });
