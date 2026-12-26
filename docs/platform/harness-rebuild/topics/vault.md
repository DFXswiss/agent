<!-- when: a command or request needs a password, token, API key or SSH key -->
<!-- for: op:workvm.request -->
# Credentials from the agent vault

- The owner of an item releases it for this task and a tool; you name it by its ID and never see its value.
- One HTTPS request: `web.request`, only to the address stored with the item.
- A command: `vault` of `workvm_exec` and `test.run` puts the value into a variable, or with `as: file` into a file that
  is removed when the command ends.
- SSH and Git over SSH: `ssh_keys` of `workvm_exec` gives the command an agent connection; the key never enters the VM.
  Reach production hosts only through the bastion and its rules.
- Never print, copy or transform a value: the output is masked, a file you write is not.
- A missing release is a point for a person with the reason `missing_access`; the owner releases it with
  `agent-platform vault`.
- Everything a session needs is stored centrally on the platform.
  When something is missing on a device, that is a defect of the platform: say so, and ask nobody to copy it there.
<!-- for end -->
