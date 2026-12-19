// What a view of a topic reads of its topic (ADR-906 section 10; work package WM-18): the topic shell
// (`TopicShell.tsx`) finds the topic of the route among the organization's topics and hands it to the view it renders
// as the outlet's context, so no view reads the topic list again. This is part of the extension point of the views
// (`ui/work/topicViews.tsx`): a view's screen calls `useTopicView()`.
import { useOutletContext } from 'react-router-dom';

/** The open topic, as the shell found it. */
export interface TopicViewContext {
  readonly org: string;
  /** The topic's ID. */
  readonly topic: string;
  /** The topic's sealed name, as the reader opened it. */
  readonly name: string;
  /** The topic's key prefix (`PAY`), null where its keys are not started or the reader cannot open them. */
  readonly prefix: string | null;
}

/** The open topic of the view this hook is called in (module comment). */
export function useTopicView(): TopicViewContext {
  return useOutletContext<TopicViewContext>();
}
