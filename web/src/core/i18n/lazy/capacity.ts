// The texts of the area `capacity` (the CPU bar of a device card, the reason of its capacity warning and its (i),
// DEVICE-CPU): used only by the lazily loaded device screen, so they are added to the catalogs when it loads, not with
// the first load (06-web.md section 12.2). Import this module for its effect from every part that shows a
// `capacity.*` text.
import { extendCatalogs } from '..';
import de from './capacity.de.json';
import en from './capacity.en.json';

extendCatalogs('capacity', { de, en });
