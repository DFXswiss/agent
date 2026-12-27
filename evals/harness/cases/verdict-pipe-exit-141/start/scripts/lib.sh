# Functions the scripts of the heavy results share; read with `source`.

short_sha() {
  # The first eight characters of a commit.
  printf '%s' "${1:0:8}"
}
