# ADR-3753: Software tests and the measurement of the 100 ms rule are separate

Status: Accepted (2026-12-28), on the owner's order of that day.
It amends every earlier record that has a test or a test run judge the bound of 100 ms: the measurement of the response times judges it alone.
The bound itself stays as [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) states it.
Amended by [ADR-4525](4525-every-endpoint-has-its-own-maximum-response-time.md) (2026-12-30): the bound is the maximum of each endpoint, 500 ms by default, and no longer 100 ms; the separation stays.

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: A test checks what the software does, and the measurement of the response times alone judges the 100 ms rule, in a list of its own.
  The two are never mixed.
  The rule stands in `docs/a38.md`, chapter "Tests, result lists and coverage".

(Numbered after its pull request, `adr/README.md`.)

## Context

- The repository keeps two lists: the test runs (`docs/platform/test-results.csv`) and the response times (`docs/platform/measurements/response-times.csv`).
- The test runs judged the 100 ms rule as well: 293 test files named `*_timing.py` assert the bound, and `tests/platform/conftest.py` fails every platform test in which a hub statement takes longer than 100 ms.
- On 2026-12-28 the list of test runs held 48 ignored red rows on `develop`.
  27 of them were red only for a time over the bound, and for 17 of those the pull requests name the disk of the test VM as the cause, not the code of the hub.
- So a test run measured the speed of its test VM, and a red row no longer said whether the software was wrong.
- The owner's words of 2026-12-28: «das eine ist die zeitmessung mit der 100ms regel und der eigenen liste, das andere sind tests der software, das darf nicht vermischt sein».
- And the second order of that day, in its sense: first of all the rule stands unmistakably in the central A38 definition, and every core repository of DFX names that central definition as binding.

## Decision

1. A test of the software and the measurement of the 100 ms rule are two separate things and are never mixed.
2. A test checks what the software does.
   It never fails because a request, a page or a statement took longer than a time bound.
3. The measurement of the response times checks how long a request, a page or a statement takes.
   It alone judges the 100 ms rule, and its results stand in the list of the response times.
4. A row of the list of test runs is never red for a time over a bound.
   Of the two lists, a time over the bound is entered only in the list of the response times.
5. The rule holds for every repository that adopts A38 and stands in `docs/a38.md`, chapters "Tests, result lists and coverage" and "Response times".
6. A test that asserts a time bound, and a test setup that fails a test for a slow request or statement, is an open deviation of the repository that holds it.
   The repository moves that check into its measurement of the response times and removes it from its test runs.
7. This record changes no test and no script.
   `DFXswiss/agent` has the open deviation of point 6 until a change of its own removes it.

## Consequences

- A red row of the list of test runs no longer comes from a time over a bound.
  It records a failed run, not its cause.
- The 100 ms rule stays as strict as it is ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)): only the place that judges it changes.
- Before a timing test leaves the test runs, the measurement of the response times covers what it checked, so no bound is left unmeasured.
- The rows that are red only for a time over the bound need no repair of each row.
  Only a new run that passes turns such a row green.

## Alternatives considered

- **Keep the timing tests in the test runs and make the test VMs faster**: a test run would still measure its machine, and a slow disk would still turn a row red.
- **Ignore every row that is red only for a time**: the list would hold rows nobody may trust, which is the state this record ends.
