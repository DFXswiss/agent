<!-- when: a remaining point needs a person, and all other work is done -->
# Asking a person

Only the main session asks, only for one of the four reasons of the core, and only after all work that does not depend
on the answer.

- The person responsible for the task: `human.question`, or `human.approval` for an approval the rules reserve.
  Name the `reason`, and list the options when there are some.
  Then end your turn; the answer is your next prompt, and that of an approval begins `Approved.` or `Declined.`.
- Every other person: `person.request`, which captures a task for them.
  Their answers reach you as the notice `whiteboard.entry`: read them with `get_whiteboard` and `get_task`.
  Do not wait for them inside your turn.
- Never ask in plain text, with `AskUserQuestion`, or in a comment, an issue or a mail.
