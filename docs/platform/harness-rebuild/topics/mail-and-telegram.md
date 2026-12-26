<!-- when: before you read or send mail or Telegram messages for the task owner -->
<!-- for: op:mail.find -->
# Mail and Telegram

- Read a mailbox only with `mail.find` and Telegram only with `telegram.find`; `wait_seconds` of `mail.find` waits for
  a new mail.
- You write as the owner of the account, so send only what the instruction asks for.
  A draft for the owner to finish is `mail.draft`.
- Give every send an `idempotency_key`, so that a repetition never sends twice.
- `pending` on a send means that the owner confirms it first, within 15 minutes: say so.
- When a failure says that the message may have been sent, read the chat or mailbox before you send again.
- When the mailbox needs a new sign-in, name the command from the answer as a point for its owner.
<!-- for end -->
