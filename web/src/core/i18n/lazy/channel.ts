// The texts of the area `channel` (the mark of a prompt that came over another channel than the web chat, ADR-706):
// used only by the lazily loaded prompt views of the chat, so they are added to the catalogs when the first of them
// loads, not with the first load (06-web.md section 12.2). Import this module for its effect from every part that
// shows a `channel.*` text.
import { extendCatalogs } from '..';
import de from './channel.de.json';
import en from './channel.en.json';

extendCatalogs('channel', { de, en });
