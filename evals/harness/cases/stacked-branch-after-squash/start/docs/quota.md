# The request quota

- `Quota` counts the requests of a key within a sliding window, one hour by default.
- A part of the limit, `reserve`, is kept free for people: a session is refused once only the reserve is left, a person not before the whole limit is taken.
- The gateway keeps 500 of its 5000 requests an hour for people.
