// The to-dos of origin `order` of the form "New task" (docs/platform/pull-request-records.md, "How the to-do list is
// built"; the hub part is DFXswiss/agent#2402): the person may list the task's first to-dos with its order. Only while
// the hub has the switch `task_todos` on (`core/work/features.ts` `taskTodosOn`, read from the hub's configuration
// through the Agent API) does the form show the list and send it; off, the request is exactly the one without it.
//
// Each text is sealed here, in the browser, as the event `task.todo` of the new task in its workgroup (`sealTodo`, the
// sealing of a person's to-do), under a new UUIDv7 as its `ref`, the to-do's ID. The sealed events go as `todos` in the
// one `POST /v1/tasks` that creates the task (`contracts/api/tasks-create.request.json`); the hub reads only their clear
// headers and stores the to-dos with the task. A retry sends the prepared request again unchanged: the same IDs and
// bytes, which the hub answers as a repetition.
//
// A creation carries at most `MAX_ORDER_TODOS` to-dos (the hub's `records.lists.MAX_ORDER_TODOS`); more are added on the
// task's page once it exists. Each text follows the limits of every to-do (`todoValid`: not empty, at most `TODO_MAX`
// characters), and is sent without its surrounding whitespace, as the form of a person's to-do sends it.
import { uuid7 } from '../encoding/ids';
import { sealTodo, todoValid } from '../records/sealed';
import type { TasksContext } from './pull';
import { type PreparedTask, SendError } from './send';
import type { PreparedCapture } from './tickets';

/** The most to-dos one creation carries (`agent_hub.records.lists.MAX_ORDER_TODOS`, `maxItems` of the contract). */
export const MAX_ORDER_TODOS = 20;

/** Why a list of to-do texts cannot go with a new task: a text is empty or too long, or the list too long. */
export type OrderTodosProblem = 'empty' | 'too_long' | 'too_many';

/** The first problem of the list `texts`, or null when it may be sent. */
export function orderTodosProblem(texts: readonly string[]): OrderTodosProblem | null {
  if (texts.length > MAX_ORDER_TODOS) return 'too_many';
  for (const text of texts) {
    if (text.trim() === '') return 'empty';
    if (!todoValid(text)) return 'too_long';
  }
  return null;
}

/** Whether two lists of to-do texts are the same, in the same order. */
export const sameTodos = (a: readonly string[], b: readonly string[]): boolean =>
  a.length === b.length && a.every((text, index) => text === b[index]);

/**
 * `prepared` with the sealed to-dos `texts` as its `todos` (module comment); `prepared` unchanged for an empty list, so
 * the request is the one without the list. A list with a problem (`orderTodosProblem`) is refused with
 * `request_invalid` before anything is sealed.
 */
export async function withOrderTodos<T extends PreparedTask | PreparedCapture>(
  context: TasksContext,
  prepared: T,
  texts: readonly string[],
): Promise<T> {
  if (texts.length === 0) return prepared;
  if (orderTodosProblem(texts) !== null) throw new SendError('request_invalid');
  const todos: unknown[] = [];
  for (const text of texts) {
    const todo = uuid7(context.now());
    todos.push(await sealTodo(context, prepared.org, prepared.wg, prepared.taskId, todo, text.trim()));
  }
  return { ...prepared, body: { ...prepared.body, todos } };
}
