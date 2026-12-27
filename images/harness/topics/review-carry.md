<!-- when: a new head of your pull request only took the base branch in, before you order a new review of it -->
A review record stays valid at a new head that only takes the pull request's base branch in and leaves the pull request's own change as it was reviewed (DFXswiss/agent ADR-2930).
This holds for Review 1 and Review 2 in every repository whose reviews are records, for a pull request into its working branch (`develop` or the default branch).
The hub proves it itself and carries both records over, so such a head needs no new review, only its green checks.
A conflict resolution voids the records, except one that keeps the rows of both sides in a list of test runs or response times.
So does an own commit after the reviewed head.
A pull request that ever changed its base branch keeps no review at a new head.
While the newest record of either run names a merge blocker, neither run is carried over.
The hub compares a new head within seconds; order no review of it before.
The page of the pull request names a review that was carried over, and for a core repository why one lapsed.
A row of the two lists your branch renewed before it took the base in stays renewed, also when the newer row of the base replaced it, so a take-in alone needs no new run and no new measurement.
