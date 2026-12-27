<!-- when: before you open a page in the platform browser or search the web -->
<!-- for: op:browser.open -->
# The platform browser

- Use it for what a person would do in a browser: checking a page and, where you are offered the tools for it, signing
  in, filling forms and downloading files.
- The first `browser_*` call opens it; close it with `browser.close` when you are done.
  It also closes after 10 minutes without a call.
- It reaches the internet, but no app that runs in a work VM.
- A captcha or a second factor is for a person: that is the reason `sign_in`.
  Go on once it is done.
- To search the web use `WebSearch` when you have it, else open the page of a search engine and read it like a person.
<!-- for end -->
