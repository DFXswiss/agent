"""The mirror of GitHub's state on the hub, written from the stored webhook deliveries (ADR-2032, package S3a).

`facts` reads what one delivery says, `store` writes it under the order rules, `projector` is the job that walks the
stored deliveries, `compare` compares the mirror with the pull reader's tables, and `figures` shows both to an
operator. Everything runs only while the switch `github_mirror` is on; nothing reads the mirror yet. `anchor` compares
the mirror with each page of the pull reader's reconciliation (package S7), only while `github_mirror_reader` is on too.
"""
