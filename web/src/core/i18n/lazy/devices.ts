// The texts of the area `devices` (the devices of an organization): used only by lazily loaded screens - the device
// list and its dialogs, and the open device invitations of the members page - so they are added to the catalogs when
// one of them loads (06-web.md section 12.2). The navigation label of the first load is `shell.page.devices`.
import { extendCatalogs } from '..';
import de from './devices.de.json';
import en from './devices.en.json';

extendCatalogs('devices', { de, en });
