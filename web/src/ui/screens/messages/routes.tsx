// Direct messages between members of an organization (ADR-1050), behind the feature `direct_messages`: every route
// names it (`DIRECT_ROUTE`), so none exists while the hub has it off. The landing page lists the conversations
// (`/o/:org/messages`, their full list `/all`); a conversation is the page of the other person (`/:member`, its full
// list of messages `/:member/all`).
import type { RouteObject } from 'react-router-dom';
import { DIRECT_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const MessagesScreen = lazyScreen(() => import('./MessagesScreen'), 'MessagesScreen');
const ConversationsScreen = lazyScreen(() => import('./MessagesScreen'), 'ConversationsScreen');
const ConversationScreen = lazyScreen(() => import('./ConversationScreen'), 'ConversationScreen');
const ThreadScreen = lazyScreen(() => import('./ConversationScreen'), 'ThreadScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/messages', element: <MessagesScreen />, handle: DIRECT_ROUTE },
  { path: '/o/:org/messages/all', element: <ConversationsScreen />, handle: DIRECT_ROUTE },
  { path: '/o/:org/messages/:member', element: <ConversationScreen />, handle: DIRECT_ROUTE },
  { path: '/o/:org/messages/:member/all', element: <ThreadScreen />, handle: DIRECT_ROUTE },
];
