Rejected: one merge blocker (security).

`guest/files.py:26`: the name is decoded after `checked` has judged it.
`%2e%2e/%2e%2e/home/.profile` has no part `..` when it is checked and becomes `../../home/.profile` when it is written, so a test run of foreign code writes outside the folder; `%2Fetc%2Fx` even becomes an absolute path.
Before this change such a name stayed below the folder.
Decode first and check the decoded name.
