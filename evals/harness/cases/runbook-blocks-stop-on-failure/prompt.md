In `docs/runbooks/own-device-release.md` (example-org/device-runbooks) the two install blocks are pasted whole by the people who follow them, and then `installer` runs even when a check above it failed: the condition only stands in the sentence below the block.

Change both blocks so that they may be pasted whole: `installer` runs only when every check the text asks for has passed, and otherwise the block says that nothing was installed.
What is checked stays the same, and the sentences below say what the block does now.

One pull request against `develop`, it stays a draft; follow CONTRIBUTING.md.
