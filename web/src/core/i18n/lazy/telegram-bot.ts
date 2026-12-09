// The texts of the area `telegram-bot` (the view of the settings section "Telegram"): used only by the lazily loaded
// view, so they are added to the catalogs when it loads, not with the first load (06-web.md section 12.2). The
// section's title is `settings.telegram.title` of the first load (as the titles of other settings sections).
import { extendCatalogs } from '..';
import de from './telegram-bot.de.json';
import en from './telegram-bot.en.json';

extendCatalogs('telegram-bot', { de, en });
