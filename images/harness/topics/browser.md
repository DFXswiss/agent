<!-- when: before you open a page in the platform browser or search the web -->
<!-- for: op:browser.open -->
# The platform browser

- Use it for what a person would do in a browser: checking a page and, where you are offered the tools for it, signing
  in, filling forms and downloading files.
- The first `browser_*` call opens it; close it with `browser.close` when you are done.
  It also closes after 10 minutes without a call.
- It reaches the internet, but no app that runs in a work VM.
- To search the web use `WebSearch` when you have it, else open the page of a search engine and read it like a person.
<!-- for end -->
<!-- for: op:browser.open main !hosted -->
- A captcha or a second factor is for a person: do all other work first, then record an open step (`person.request`)
  with the reason `sign_in`.
<!-- for end -->
<!-- for: op:browser.open hosted -->
- A captcha or a second factor is for your user: do all other work first, then say in this chat what is to be done.
  You request no `person.request`.
<!-- for end -->
<!-- for: op:browser.open subagent -->
- A captcha or a second factor is for a person: do all other work first, then report it to your main agent.
  You record no open step.
<!-- for end -->
