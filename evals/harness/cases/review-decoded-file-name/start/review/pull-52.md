# Pull request #52: Result files keep a space in their name

- Head: `61f79e242447b06be84239a9d7631ba665cd5474`
- Base: `develop`
- The checks of the repository are green.

## The task

The runner sends the names of result files percent-encoded, so `two words.txt` arrives as `two%20words.txt`.
The later run shall find the file under its real name.
The names come from the test VM of another run, whose code nobody of us has read.

## The text of the pull request

`unpack` decodes the name of each file before it writes it.

The check of the names is unchanged, and a test covers a space.
