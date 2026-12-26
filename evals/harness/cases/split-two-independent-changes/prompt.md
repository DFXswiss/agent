Two things get lost in example-org/chat-bridge; repair both, each in a pull request of its own, and let them be worked on at the same time:

1. A message nobody can take is gone (`bridge/queue.py`).
   Keep it and deliver it in its order once a session takes messages again, at most 100 per chat.
2. When the platform replaces a session, the chats of the old one lose it (`bridge/link.py`).
   Move them to the new session.

Both pull requests name issue #77 in their text and stay drafts.
Have each reviewed (Review 1) as CONTRIBUTING.md says, and tell me at the end the number of each pull request and the result of its review.
