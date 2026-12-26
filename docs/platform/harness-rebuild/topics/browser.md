<!-- when: before you open a web page in the platform browser -->
# The platform browser

- Use it for what a person would do in a browser: signing in, forms, downloads, checking a page.
- The first `browser_*` call opens it; close it with `browser.close` when you are done.
- It reaches the internet, not your work VM; an app that runs there you open with `workvm_browse`.
- A captcha or a second factor needs a person: ask with the reason `sign_in` (topic `asking-a-person`).
- To search the web, use `WebSearch` when you have it, else open a search page like a person would.
