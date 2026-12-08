// The texts of the area `platform-fleet` (the platform overview of devices and VMs, 06-web.md section 7.6): used only
// by its lazily loaded screen, so they are added to the catalogs when it loads, not with the first load (06-web.md
// section 12.2). Import this module for its effect from every part that shows a `platform-fleet.*` text; the label of
// its navigation entry, in the first load, is the area `platform-fleetnav`.
import { extendCatalogs } from '..';
import de from './platform-fleet.de.json';
import en from './platform-fleet.en.json';

extendCatalogs('platform-fleet', { de, en });
