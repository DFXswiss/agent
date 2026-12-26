# Functions the scripts of the heavy results share; read with `source`.

short_sha() {
  # The first eight characters of a commit.
  printf '%s' "${1:0:8}"
}

first_line() {
  # The first line of file $1 as plain characters, at most $2 of them. The line is cut in the shell: a pipe into
  # `head -n 1` ends its writer with SIGPIPE (exit code 141) as soon as the file is longer than what head reads.
  local line=""
  IFS= read -r line < "$1" || [[ -r "$1" ]] || return 1
  LC_ALL=C
  line=${line//[^A-Za-z0-9 .,:;()\/_+-]/}
  printf '%s' "${line:0:$2}"
}
