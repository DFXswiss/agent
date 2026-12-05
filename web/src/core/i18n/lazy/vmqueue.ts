// The texts of the area `vmqueue` (the VM start queue of a device for platform admins, VM-QUEUE): used only by the
// lazily loaded platform overview, so they are added to the catalogs when it loads, not with the first load (06-web.md
// section 12.2). Import this module for its effect from every part that shows a `vmqueue.*` text.
import { extendCatalogs } from '..';
import de from './vmqueue.de.json';
import en from './vmqueue.en.json';

extendCatalogs('vmqueue', { de, en });
