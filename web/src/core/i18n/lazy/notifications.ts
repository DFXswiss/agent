// The texts of the area `notifications` (the notification center, the bell and the texts of every notification kind): used only by parts that load with the first signed-in
// screen, so they are added to the catalogs when the first of them loads, not with the first load (06-web.md
// section 12.2). Import this module for its effect from every part that shows a `notifications.*` text.
import { extendCatalogs } from '..';
import de from './notifications.de.json';
import en from './notifications.en.json';

extendCatalogs('notifications', { de, en });
