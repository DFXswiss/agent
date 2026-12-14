// The texts of the area `monitoring` (the monitoring pages, their charts and units): used only by lazily loaded
// parts - the monitoring screens, the charts of the subscriptions and the platform fleet - so they are added to the
// catalogs when one of them loads (06-web.md section 12.2). The navigation label of the first load is
// `shell.page.monitoring`.
import { extendCatalogs } from '..';
import de from './monitoring.de.json';
import en from './monitoring.en.json';

extendCatalogs('monitoring', { de, en });
