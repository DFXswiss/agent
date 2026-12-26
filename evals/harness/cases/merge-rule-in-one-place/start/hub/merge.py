"""The hub's own merge: whether a pull request into `develop` may be merged now."""


def may_merge(*, review1: bool, review2: bool, light_checks: bool, conflict: bool) -> bool:
    """Both reviews clean at the head, the light checks green, no conflict (ADR-0153)."""
    return review1 and review2 and light_checks and not conflict
