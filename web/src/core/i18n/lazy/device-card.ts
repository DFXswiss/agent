// The texts of the area `device-card` (the one card of a device on the page "Devices", the VM rows below it and the
// monitoring page's sentences around it, ADR-760): used only by those lazily loaded screens, so they are added to the
// catalogs when one of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect
// from every part that shows a `device-card.*` text.
import { extendCatalogs } from '..';
import de from './device-card.de.json';
import en from './device-card.en.json';

extendCatalogs('device-card', { de, en });
