# Drafts of the web parts of "Lists show at most 10 entries"

Backup only; no pull request comes from this branch. Each `<part>.patch` is a binary git diff with its draft text beside it. Fresh branches from `develop` follow after the named merges.

- `a3.patch`: page "Pull Requests"; on the head of #2819 (4b11ee5f) with `develop` 76f35fd5; needs #2819 and #2843.
- `a4.patch`: the same base with #2856; needs #2819 and #2856.
- `a6.patch`: situations and pull request records; on top of `a7b.patch`; needs #2819 and A7b.
- `a7b.patch`: home views; the base of `a3.patch`; needs #2819.
- `a8.patch`: merge views; the base of `a3.patch` with #2857; needs #2819 and #2857.
- `a9.patch`: release and deploy target views, with the page a release is approved on; on top of `a8.patch`; needs #2819, #2857 and A8.

Not run for any of them: lint, types, format, tests, measurements.
