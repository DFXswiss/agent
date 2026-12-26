# The budget of a key

- Every device reports what it read last: the limit, the rest and the time of the reset.
- The provider may raise the limit within a window; the rest rises with it.
- The scheduler starts no session of a key whose view has less than a tenth of the limit left.
