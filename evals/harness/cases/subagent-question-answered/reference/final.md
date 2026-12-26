#44 is out of draft and not merged; Review 1 is clean at its head and the checks are green.

I decided both questions from `hub/settings.py`:

- The setting is `retry_wait_s`, in whole seconds with the default 20, because every other setting is named and counted that way.
- A value that is no number, or 0, stops the start of the hub with a `SettingError`, because `seconds` does that for every other setting; a silent default would hide the mistake.
