"""U-RUN-login (KOR-73, ADR-100 section 4): the page recognition `pages.CLASSIFY` in headless Chromium against fixtures
of the provider's "check your e-mail" page (English and German, `fixtures/check-email-*.html`): the page after the
address was sent is `check_email` also while a check widget that blocks nothing is left in the page (invisible, or
already solved); a check that still waits for a person stays `challenge`. Every request of the page is aborted, so no
fixture reaches a service."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from playwright.async_api import Route, async_playwright  # the login extra; the RUN-13 suites need it

from agent_runner.login import pages
from agent_runner.login.pages import Page

FIXTURES = Path(__file__).parent / "fixtures"
FRAME = "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/turnstile/if/ov2/av0/rcv0/0/widget"
"""Address of a Turnstile frame; the test aborts every request, the address only names the widget."""
WIDGETS = {
    "none": "",
    "invisible container": (
        '<div class="cf-turnstile" style="width:0;height:0;overflow:hidden">'
        '<input type="hidden" name="cf-turnstile-response" value=""></div>'
    ),
    "invisible frame": f'<iframe src="{FRAME}" style="width:0;height:0;border:0"></iframe>',
    "solved turnstile": (
        '<div class="cf-turnstile" style="width:300px;height:65px">'
        f'<iframe src="{FRAME}" style="width:300px;height:65px;border:0"></iframe>'
        '<input type="hidden" name="cf-turnstile-response" value="0.solved-by-the-owner"></div>'
    ),
    "solved recaptcha": (
        '<div class="g-recaptcha" style="width:304px;height:78px">'
        '<textarea name="g-recaptcha-response" style="display:none">solved-by-the-owner</textarea></div>'
    ),
    "solved hcaptcha": (
        '<div class="h-captcha" style="width:304px;height:78px">'
        '<textarea name="h-captcha-response" style="display:none">solved-by-the-owner</textarea></div>'
    ),
    "solved frame": (
        f'<div id="explicit"><iframe src="{FRAME}" style="width:300px;height:65px;border:0"></iframe>'
        '<input type="hidden" name="cf-turnstile-response" value="0.solved-by-the-owner"></div>'
    ),
}
"""Check widgets that block nothing: none, an invisible one, one the owner already solved (its answer inside it)."""
OPEN_WIDGET = (
    '<div class="cf-turnstile" style="width:300px;height:65px">'
    f'<iframe src="{FRAME}" style="width:300px;height:65px;border:0"></iframe>'
    '<input type="hidden" name="cf-turnstile-response" value=""></div>'
)
"""A visible Turnstile that still waits for a person."""
OPEN_BESIDE_AN_ANSWER = {
    "solved and open": WIDGETS["solved turnstile"] + '<div class="g-recaptcha" style="width:304px;height:78px"></div>',
    "answer elsewhere": (
        '<textarea name="g-recaptcha-response" style="display:none">filled-without-a-person</textarea>'
        '<div class="g-recaptcha" style="width:304px;height:78px"></div>'
    ),
    "frame beside an answer": (
        f'<div><iframe src="{FRAME}" style="width:300px;height:65px;border:0"></iframe></div>'
        '<input type="hidden" name="cf-turnstile-response" value="0.filled-elsewhere">'
    ),
    "bare frame beside a solved widget": (
        WIDGETS["solved turnstile"] + '<iframe src="https://newassets.hcaptcha.com/captcha/v1/static/hcaptcha.html" '
        'style="width:300px;height:65px;border:0"></iframe>'
    ),
}
"""A visible unsolved widget next to an answer that is not its own: an old solved widget, a filled response field
outside it (reCAPTCHA v3 fills one without a person), a frame whose own container holds no answer, or a frame without
a container that shares its parent with a solved widget (that parent holds another widget: it is no container)."""
EMAIL_PAGE = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Claude</title></head><body><main>'
    '<form><input type="email" name="email" autocomplete="email" value="subscriber@example.test">'
    '<button type="submit">Continue with email</button></form><!--WIDGET--></main></body></html>'
)


def fixture(lang: str, widget: str = "") -> str:
    return (FIXTURES / f"check-email-{lang}.html").read_text().replace("<!--WIDGET-->", widget)


def classify(markup: str, prepare: str | None = None, url: str | None = None) -> Page:
    """`CLASSIFY` of `markup` in a fresh headless Chromium (every request aborted); `prepare` runs first. With `url` the
    page has that address (the one request answered, with `markup`)."""

    async def main() -> Page:
        async def abort(route: Route) -> None:
            if route.request.url == url:
                await route.fulfill(body=markup, content_type="text/html; charset=utf-8")
            else:
                await route.abort()

        async with async_playwright() as driver:
            browser = await driver.chromium.launch()
            try:
                tab = await browser.new_page(viewport={"width": 1280, "height": 800})
                await tab.route("**/*", abort)
                if url is None:
                    await tab.set_content(markup)
                else:
                    await tab.goto(url)
                if prepare is not None:
                    await tab.evaluate(prepare)
                return pages.parse(json.dumps(await tab.evaluate(pages.CLASSIFY)))
            finally:
                await browser.close()

    return asyncio.run(main())


@pytest.mark.parametrize("widget", sorted(WIDGETS))
@pytest.mark.parametrize("lang", ["en", "de"])
def test_the_page_after_the_address_was_sent_is_check_email_with_a_widget_that_blocks_nothing(
    lang: str, widget: str
) -> None:
    found = classify(fixture(lang, WIDGETS[widget]))
    assert found.kind == "check_email"
    assert found.marks == frozenset()  # the code input is still folded away: the mail's link is read


@pytest.mark.parametrize("lang", ["en", "de"])
def test_the_opened_code_input_of_the_page_is_marked_with_its_button(lang: str) -> None:
    show = "document.getElementById('code-form').style.display = 'block'"
    found = classify(fixture(lang, WIDGETS["solved turnstile"]), show)
    assert (found.kind, found.marks) == ("check_email", frozenset({"mail-code", "submit"}))


@pytest.mark.parametrize("lang", ["en", "de"])
def test_a_visible_check_that_waits_for_a_person_stays_a_challenge(lang: str) -> None:
    def why(markup: str) -> tuple[str, str | None]:
        found = classify(markup)
        return found.kind, found.why

    assert why(fixture(lang, OPEN_WIDGET)) == ("challenge", "widget")
    interstitial = fixture(lang).replace("<title>Claude</title>", "<title>Just a moment...</title>")
    assert why(interstitial) == ("challenge", "title")
    assert why(fixture(lang, '<div id="challenge-stage">Checking your browser</div>')) == ("challenge", "stage")
    heading = fixture(lang).replace('<div class="brand">Claude</div>', "<h1>Verify you are human</h1>")
    assert why(heading) == ("challenge", "heading")


@pytest.mark.parametrize("case", sorted(OPEN_BESIDE_AN_ANSWER))
def test_an_answer_that_is_not_its_own_solves_no_widget(case: str) -> None:
    found = classify(fixture("en", OPEN_BESIDE_AN_ANSWER[case]))
    assert (found.kind, found.why) == ("challenge", "widget")


@pytest.mark.parametrize("parent", ["document.body", "document.documentElement"])
def test_a_frame_right_in_the_body_or_the_root_has_no_container_of_its_own(parent: str) -> None:
    """Neither the body nor the root element is a widget's container: a filled field anywhere in them solves no
    frame."""
    build = (
        "const frame = document.createElement('iframe');"
        f"frame.src = '{FRAME}'; frame.style.cssText = 'width:300px;height:65px;border:0';"
        "const field = document.createElement('input');"
        "field.type = 'hidden'; field.name = 'cf-turnstile-response'; field.value = '0.filled-elsewhere';"
        f"{parent}.append(frame, field);"
    )
    found = classify(fixture("en"), build)
    assert (found.kind, found.why) == ("challenge", "widget")


def test_the_email_page_keeps_its_challenge_until_the_owner_solved_it() -> None:
    """On the e-mail page an unsolved widget is the owner's, also an invisible one; a widget the owner solved blocks
    nothing, so the automation sends the address after that one answer (2026-12-22: the solved widget kept the page a
    check, and every picture showed it again)."""
    assert classify(EMAIL_PAGE.replace("<!--WIDGET-->", "")).kind == "email"
    assert classify(EMAIL_PAGE.replace("<!--WIDGET-->", OPEN_WIDGET)).kind == "challenge"
    assert classify(EMAIL_PAGE.replace("<!--WIDGET-->", WIDGETS["invisible container"])).kind == "challenge"
    for solved in ("solved turnstile", "solved recaptcha", "solved hcaptcha", "solved frame"):
        found = classify(EMAIL_PAGE.replace("<!--WIDGET-->", WIDGETS[solved]))
        assert (found.kind, found.marks) == ("email", frozenset({"email", "continue"})), solved


HCAPTCHA = "https://newassets.hcaptcha.com/captcha/v1/0000/static/hcaptcha.html"
ATTESTATION = (
    '<div aria-hidden="true" data-client-attestation="hcaptcha-invisible" '
    'data-client-attestation-channel="send_magic_link" style="position:absolute;width:0px" inert>'
    f'<iframe src="{HCAPTCHA}#frame=checkbox-invisible&amp;theme=light&amp;size=invisible" aria-hidden="true" '
    'data-hcaptcha-widget-id="0" data-hcaptcha-response="" style="width:0;height:0;border:0"></iframe></div>'
    '<div style="visibility:hidden;position:absolute;top:-9999px"><div style="position:relative;z-index:1">'
    f'<iframe src="{HCAPTCHA}#frame=challenge&amp;theme=light&amp;size=invisible" title="hCaptcha challenge" '
    'style="width:300px;height:150px;border:0"></iframe></div></div>'
)
"""The provider's sign-in page as the login container's browser read it on 2026-12-24 (`claude.ai/login`): an hCaptcha
in its invisible mode for the sign-in mail - its anchor frame of 0 x 0 pixels, its challenge frame hidden far above the
page -, present on every visit before anyone asked for anything."""
SHOWN_CHALLENGE = (
    '<div style="position:relative;z-index:1">'
    f'<iframe src="{HCAPTCHA}#frame=challenge&amp;theme=light&amp;size=invisible" title="hCaptcha challenge" '
    'style="width:400px;height:600px;border:0"></iframe></div>'
)
"""The same hCaptcha once it needs a person: its challenge frame shown, sized, on the page."""


def test_the_invisible_attestation_of_the_sign_in_mail_is_no_check_for_a_person() -> None:
    """2026-12-24: the e-mail page of the provider holds an invisible hCaptcha for the sign-in mail on every visit; it
    made that page a `challenge` before the address was sent, so the automation never sent it and every picture showed
    the same page. It blocks nothing; once it shows its challenge, sized, the page is the owner's again."""
    found = classify(EMAIL_PAGE.replace("<!--WIDGET-->", ATTESTATION))
    assert (found.kind, found.marks) == ("email", frozenset({"email", "continue"}))
    assert classify(fixture("en", ATTESTATION)).kind == "check_email"
    shown = classify(EMAIL_PAGE.replace("<!--WIDGET-->", ATTESTATION + SHOWN_CHALLENGE))
    assert (shown.kind, shown.why) == ("challenge", "widget")
    # only a frame that names its invisible mode: an invisible Turnstile of the e-mail page stays the owner's
    assert classify(EMAIL_PAGE.replace("<!--WIDGET-->", WIDGETS["invisible frame"])).kind == "challenge"


def test_the_view_is_the_area_of_the_picture_without_the_scrollbar() -> None:
    """A click into the owner's picture is scaled to `view`: the visual viewport the picture shows, never the window
    with its scrollbar (a page that scrolls has one)."""
    # the headless test browser draws no scrollbar, so the window is made wider than the visual viewport by hand: the
    # window's size (with a scrollbar, the headful login VM's) is never the view
    wider = (
        "Object.defineProperty(window, 'innerWidth', {value: 1295});"
        "Object.defineProperty(window, 'innerHeight', {value: 815});"
    )
    found = classify(EMAIL_PAGE.replace("<!--WIDGET-->", OPEN_WIDGET), wider)
    assert (found.kind, found.width, found.height) == ("challenge", 1280, 800)


# --- the pages of the second provider's device-code login ------------------------------------------------------------

DEVICE = "https://auth.example.test/codex/device"
CONSENT = "https://auth.example.test/sign-in/codex/consent"


def of(body: str, url: str = DEVICE, lang: str = "en") -> Page:
    return classify(f'<!doctype html><html lang="{lang}"><title>Sign in</title><body>{body}</body></html>', None, url)


@pytest.mark.parametrize(
    ("body", "marks"),
    [
        ('<input name="user_code"><button>Continue</button>', {"device-code", "submit"}),
        ('<input name="user_code"><input type="submit" value="Go">', {"device-code", "submit"}),
        (
            '<input maxlength="1">' * 4 + "<button>Weiter</button>",
            {"device-code-0", "device-code-1", "device-code-2", "device-code-3", "submit"},
        ),
    ],
)
def test_the_page_for_the_one_time_code_is_found_by_its_address(body: str, marks: set[str]) -> None:
    found = of(body)
    assert (found.kind, found.marks) == ("device_code", frozenset(marks))
    assert of(body, "https://auth.example.test/elsewhere").kind != "device_code"


@pytest.mark.parametrize("url", [DEVICE, CONSENT])
@pytest.mark.parametrize("button", ["Continue", "Weiter", "Authorize", "Allow access"])
def test_the_consent_after_the_code_is_the_allow_page(url: str, button: str) -> None:
    found = of(f"<p>Sign in to the program</p><button>{button}</button>", url)
    assert (found.kind, found.marks) == ("authorize", frozenset({"authorize"}))


@pytest.mark.parametrize(
    "text",
    [
        "Enable device code authorization in your security settings.",
        "Device code authorization is disabled for this workspace.",
        "Device code login is not enabled for your account.",
    ],
)
def test_an_account_that_allows_no_one_time_code_is_told_apart(text: str) -> None:
    assert of(f"<p>{text}</p><button>Continue</button>").kind == "device_off"


def test_the_sign_in_before_the_code_is_every_providers() -> None:
    """At the address of the device page the provider first asks for the account: the same `email` page, and the same
    `challenge`."""
    form = '<input type="email" name="email"><button>Continue</button>'
    assert (of(form).kind, of(form).marks) == ("email", frozenset({"email", "continue"}))
    assert of(form + OPEN_WIDGET).kind == "challenge"


@pytest.mark.parametrize("button", ["Log in with a one-time code", "Email code", "Einmalcode senden"])
def test_a_password_page_offers_the_code_by_mail(button: str) -> None:
    body = f'<input type="password" name="password"><button>Continue</button><button>{button}</button>'
    found = of(body, "https://auth.example.test/log-in/password")
    assert (found.kind, found.marks) == ("password", frozenset({"use-code"}))
    without = of('<input type="password" name="password"><button>Continue</button>', "https://auth.example.test/log-in")
    assert without.kind == "unknown"  # nothing types a password


@pytest.mark.parametrize(
    ("text", "box", "implied"),
    [
        ("By clicking Continue you agree to our Terms.", "", True),
        ("Indem du auf „Weiter“ klickst, stimmst du unseren Nutzungsbedingungen zu.", "", True),
        ("Wenn Sie fortfahren, akzeptieren Sie die Nutzungsbedingungen.", "", True),
        ("Mit der Registrierung erklären Sie sich mit den Bedingungen einverstanden.", "", True),
        ("Mit Klick auf „Weiter“ stimmst du unseren Nutzungsbedingungen zu.", "", True),
        ("Mit einem Klick auf Weiter akzeptieren Sie unsere AGB.", "", True),
        ("Mit Klick auf Weiter sind Sie mit unseren Bedingungen einverstanden.", "", True),
        ("Wenn du fortfährst, bist du mit unseren Nutzungsbedingungen einverstanden.", "", True),
        ("Mit einem Konto kannst du Dateien hochladen.", "", False),
        # the same words in a sentence that is no consent to the terms
        ("Wenn Sie mit den Bedingungen nicht einverstanden sind, schließen Sie die Seite.", "", False),
        ("Wenn du fortfährst, stimmst du den Bedingungen nicht zu.", "", False),
        ("Wenn du weitermachst, bist du mit den Bedingungen einverstanden?", "", False),
        ("Mit Klick auf den Link öffnest du die Nutzungsbedingungen.", "", False),
        ("Mit Klick auf Weiter stimmst du dem Newsletter zu.", "", False),
        ("Mit Klick auf Weiter geht es los. Später stimmst du den Bedingungen zu.", "", False),
        ("Indem du fortfährst, stimmst du zu.", '<label><input type="checkbox"> Nutzungsbedingungen</label>', False),
        ("", "", False),
        ("By continuing, you agree.", '<label><input type="checkbox"> I accept the Terms</label>', False),
    ],
)
def test_a_registration_whose_button_accepts_the_terms_says_so(text: str, box: str, implied: bool) -> None:
    body = f'<input name="name" autocomplete="name">{box}<p>{text}</p><button>Continue</button>'
    found = of(body, "https://auth.example.test/about-you")
    assert (found.kind, found.implied) == ("register", implied)
