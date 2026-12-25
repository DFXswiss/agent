// The texts of the area `backlog` (the backlog and the sprints of a topic's board, a sprint's health on the board, the
// sprint and the story points of a task; ADR-906 sections 4 and 10, WM-21): shown only while the hub has work management
// on, so they are added to the catalogs when the first part that shows one loads (06-web.md section 12.2). Import this
// module for its effect from every part that shows a `backlog.*` text.
import { extendCatalogs } from '..';
import de from './backlog.de.json';
import en from './backlog.en.json';

extendCatalogs('backlog', { de, en });
