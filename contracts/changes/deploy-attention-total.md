# The total of the open deploy requests that wait for the caller

Additive change of one answer (ADR-849 section 7), so that a page that shows the first entries of the list names the hub's total instead of counting the rows it holds (rule E-58).

- `api/orgs-deploy-attention.response.json`: required `total`, the caller's own records of open deploy requests in the workgroups the caller reads, not only on the page or after it, counted in the same statement as the rows.
  Each page is a read of its own, so `total` may change between two pages.
  It is bounded: the hub counts at most 10001 records, so 10001 means more than 10000 (`maximum` 10001).

The request is unchanged: `limit` (1 to 100, default 50) and `before` were there before.
An older client reads `total` as an unknown field it ignores.
