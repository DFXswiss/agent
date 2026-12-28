"""Recognition of the provider's sign-in pages (KOR-73, ADR-100 section 4; 05-runner.md section 11.3).

`CLASSIFY` is evaluated in the login's sandbox. It reads the page's structure and address - never the markers of the
auth-page double - and returns `{kind, url, view, code, boxes}`:

- `challenge`: a check for humans (a Cloudflare challenge or Turnstile widget, an hCaptcha or reCAPTCHA frame, the
  challenge titles "Just a moment", "Sicherheitsüberprüfung", "Verify you are human"), with `why` = `title`, `stage`,
  `heading` or `widget`. A widget already solved (a filled `cf-turnstile-response`, `g-recaptcha-response` or
  `h-captcha-response` inside that widget's own container - its widget class, else its parent, and only when that
  element holds no other widget and is not the body or the root; an answer elsewhere in the page solves no widget)
  blocks nothing on any page: the e-mail page with a solved widget is `email`, so the automation sends the address
  after one answer of the owner (2026-12-22). The frame of a widget in its invisible mode (`size=invisible` in its
  address) smaller than 16 CSS pixels blocks nothing on any page: the provider's sign-in page holds such an hCaptcha
  for the sign-in mail on every visit, which runs by itself when the address is sent and shows a sized frame only when
  it needs a person (2026-12-24). Once the address was sent (the `check_email` state below), every widget that is
  invisible (smaller than 16 CSS pixels) blocks nothing either; a challenge title, stage or heading, a visible unsolved
  widget, and another unsolved one before the address was sent stay `challenge`;
- `code`: the code page of the OAuth callback (`code` = the shown `code#state`, else built from the address);
- `authorize`: the OAuth authorize page with its allow button (marked `authorize`), or the consent page of a device-code
  login (an address that ends in `/device` or `/consent`, without an input);
- `register`: inputs of a new account - full name (`name`), date of birth (`birth`, or `birth-day`, `birth-month`,
  `birth-year`), consent boxes (`box-<n>`, each with its class `terms`, `age`, `marketing` or `other` from its label
  and whether it is required) - and its button (`submit`); `implied` when its text says, in English or
  German, that going on accepts the terms and no box asks for them (in German one sentence that names the terms, with
  no negation and no question);
- `check_email`: the "check your e-mail" state (no e-mail input; a code input, or the provider's wording in English or
  German: "click the link sent to", "Verify email address", "Link, der an folgende Adresse gesendet wurde",
  "E-Mail-Adresse bestätigen", "Verifizierungscode" and the like); with the input for a code from the mail
  (`mail-code`) and its button (`submit`) when the page offers it;
- `email`: an e-mail input (`email`) and its continue button (`continue`);
- `password`: a page that asks for the account's password and offers a code by mail instead (`use-code`, the button that
  sends it); the platform holds no password of an account;
- `device_code`: the page of a device-code login (an address that ends in `/device`; the second agent program) with its
  input for the one-time code (`device-code`, or one input per character: `device-code-0`, `device-code-1`, …) and its
  button (`submit`);
- `device_off`: that page refuses the code because the account does not allow device-code logins (a setting only its
  holder or the administrator of its workspace changes);
- `error` (an error page) or `unknown`.

The elements to act on carry `data-agent-login="<mark>"`, so the automation addresses them with `target`. `view` is
the visual viewport in CSS pixels without scrollbars - the area the owner's picture shows (a click into the picture is
scaled to it) -, `marks` the marks set. The answer
comes from a page the provider controls: `parse` checks its form and maps anything else to `unknown`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

KINDS = frozenset(
    {
        "challenge",
        "code",
        "authorize",
        "register",
        "check_email",
        "email",
        "password",
        "device_code",
        "device_off",
        "error",
        "unknown",
    }
)
BOX_CLASSES = frozenset({"terms", "age", "marketing", "other"})
WHYS = frozenset({"title", "stage", "heading", "widget"})
"""What makes a page a `challenge`: its title, a challenge stage, its heading, or a widget that waits for a person."""
CODE_RE = re.compile(r"^[!-~]{1,512}$")
MARK_RE = re.compile(r"^[a-z0-9-]{1,32}$")
URL_LIMIT = 8192
MAX_BOXES = 16

CLASSIFY = r"""(() => {
  const visible = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const all = (sel) => Array.from(document.querySelectorAll(sel)).filter(visible);
  const one = (sel) => all(sel)[0] || null;
  const text = (el) => (el ? (el.innerText || el.textContent || el.value || '') : '').replace(/\s+/g, ' ').trim();
  const marks = [];
  const mark = (el, name) => {
    if (el) {
      el.setAttribute('data-agent-login', name);
      marks.push(name);
    }
    return !!el;
  };
  const button = (re) => all('button, input[type=submit], [role=button]').find((el) => re.test(text(el))) || null;
  const body = text(document.body).slice(0, 20000);
  const title = document.title || '';
  const url = new URL(location.href);
  // the area the picture shows (`Page.captureScreenshot` of the CSS visual viewport): without the scrollbars, so a
  // click into the picture lands where it was given also on a page that scrolls
  // (every login sandbox is Chromium, which always has a visual viewport)
  const view = [visualViewport.width, visualViewport.height];
  const out = { kind: 'unknown', url: location.href, view, code: null, boxes: [], marks };
  document.querySelectorAll('[data-agent-login]').forEach((el) => el.removeAttribute('data-agent-login'));
  const email = one('input[type=email], input[name=email], input[autocomplete=email], input[autocomplete=username]');
  const mailCode = one('input[autocomplete=one-time-code], input[name*=code i], input[id*=code i]');
  const sent = new RegExp('check your (e-?mail|inbox)|we sent|we\'ve sent|link sent to|verify (your )?e-?mail|' +
    'wir haben|prüfe dein|posteingang|gesendet wurde|e-mail-adresse bestätigen|verification code|' +
    'verifizierungscode|bestätigungscode|login code|anmeldecode', 'i');
  // the pages of a device-code login (RFC 8628): the address the login program shows, after the sign-in
  const device = /\/device\/?$/.test(url.pathname);
  const waiting = !email && !device && (!!mailCode || sent.test(body));
  const challenge = /just a moment|sicherheitsüberprüfung|verify you are human|attention required/i;
  const widgetSelector = 'iframe[src*="challenges.cloudflare.com"], iframe[src*="hcaptcha.com"], ' +
    'iframe[src*="recaptcha"], .cf-turnstile, .g-recaptcha, .h-captcha';
  const widgets = all(widgetSelector);
  const sized = (el) => {
    const box = el.getBoundingClientRect();
    return box.width >= 16 && box.height >= 16;
  };
  // the frame of a widget in its invisible mode (`size=invisible` in its address: the provider's own attestation of
  // the sign-in mail, an hCaptcha `checkbox-invisible`, 2026-12-24) asks nobody while it is that small; once it needs a
  // person it shows a frame of its own, sized, which blocks like any other
  const attestation = (el) => el.tagName === 'IFRAME' &&
    /[?#&]size=invisible(&|$)/.test(el.getAttribute('src') || '') && !sized(el);
  // a widget is solved only by its own answer: a response field inside its own container, an element that holds no
  // other widget (never the body or the root element); an answer anywhere else solves nothing
  const solved = (el) => {
    const host = el.closest('.cf-turnstile, .g-recaptcha, .h-captcha') || el.parentElement;
    const other = (item) => item !== el && !item.contains(el) && !el.contains(item);
    return !!host && host !== document.body && host !== document.documentElement &&
      !Array.from(host.querySelectorAll(widgetSelector)).some(other) &&
      Array.from(host.querySelectorAll('input[name="cf-turnstile-response"], ' +
        'textarea[name="g-recaptcha-response"], textarea[name="h-captcha-response"]')).some((field) => !!field.value);
  };
  // a widget the owner already solved blocks nothing on any page: the e-mail page then is `email` and the automation
  // sends the address itself, so one answer of the owner is enough (2026-12-22: the solved widget kept the e-mail page
  // a check, every picture showed it again); after the address was sent an invisible widget blocks nothing either
  const blocks = (el) => !solved(el) && !attestation(el) && (!waiting || sized(el));
  const why = challenge.test(title) ? 'title' : one('#challenge-form, #challenge-stage') ? 'stage'
    : challenge.test(text(one('h1, h2'))) ? 'heading'
    : widgets.some(blocks) ? 'widget' : null;
  if (why) {
    out.kind = 'challenge';
    out.why = why;
    return out;
  }
  if (/\/oauth\/code\/callback|\/oauth\/code\b/.test(url.pathname)) {
    const shown = all('code, pre, input[readonly], [data-code], p, div')
      .map(text).find((value) => /^[A-Za-z0-9._~-]{8,}#[A-Za-z0-9._~-]+$/.test(value));
    const built = url.searchParams.get('code') && url.searchParams.get('state')
      ? url.searchParams.get('code') + '#' + url.searchParams.get('state') : null;
    out.kind = 'code';
    out.code = shown || built;
    return out;
  }
  const allow = /^(authori[sz]e|autorisieren|allow|zulassen|erlauben)\b/i;
  if (/\/oauth\/authorize/.test(url.pathname) && mark(button(allow), 'authorize')) {
    out.kind = 'authorize';
    return out;
  }
  if (!email && (device || /\/consent\/?$/.test(url.pathname))) {
    const cells = device
      ? all('input:not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button])') : [];
    if (cells.length) {
      if (cells.length === 1) mark(cells[0], 'device-code');
      else cells.slice(0, 16).forEach((el, i) => mark(el, 'device-code-' + i));
      mark(button(/^(continue|weiter|submit|next|verify|confirm|bestätigen)\b/i) ||
        one('button[type=submit], input[type=submit]'), 'submit');
      out.kind = 'device_code';
      return out;
    }
    if (/(enable|turn on|aktiviere\S*) device[- ]code/i.test(body) ||
        /device[- ]code \S+( \S+)? (is |are )?(disabled|not enabled|turned off)/i.test(body)) {
      out.kind = 'device_off';
      return out;
    }
    const agree = /^(authori[sz]e|autorisieren|allow|zulassen|erlauben|continue|weiter|confirm|bestätigen)\b/i;
    if (mark(button(agree), 'authorize')) {
      out.kind = 'authorize';
      return out;
    }
  }
  const byCode = /(one-time|login|sign-in|e-?mail) code|einmalcode|anmeldecode/i;
  if (one('input[type=password]') && mark(button(byCode), 'use-code')) {
    out.kind = 'password';
    return out;
  }
  const name = one('input[autocomplete=name], input[name*=name i]:not([type=email]):not([type=hidden]), ' +
    'input[id*=fullname i]');
  const birth = one('input[type=date], input[autocomplete=bday], input[name*=birth i]:not([name*=day i])');
  const parts = ['day', 'month', 'year'].map((part) => one('input[autocomplete=bday-' + part + '], ' +
    'select[autocomplete=bday-' + part + '], input[name*=birth i][name*=' + part + ' i], ' +
    'select[name*=birth i][name*=' + part + ' i]'));
  const boxes = all('input[type=checkbox]');
  const consent = (el) => {
    const named = el.id ? document.querySelector('label[for="' + el.id + '"]') : null;
    const label = text(el.closest('label')) || text(named) || text(el.parentElement);
    if (/terms|nutzungsbedingungen|bedingungen|privacy|datenschutz|acceptable use/i.test(label)) return 'terms';
    if (/marketing|promotion|newsletter|product updates|werbung/i.test(label)) return 'marketing';
    if (/\b18\b|\byears? old\b|\bjahre\b|\bage\b|\balter\b/i.test(label)) return 'age';
    return 'other';
  };
  const consentBoxes = boxes.filter((el) => consent(el) !== 'other');
  if (!email && (name || birth || parts.some(Boolean) || consentBoxes.length)) {
    out.kind = 'register';
    mark(name, 'name');
    if (birth) mark(birth, 'birth');
    ['day', 'month', 'year'].forEach((part, i) => mark(parts[i], 'birth-' + part));
    out.boxes = boxes.slice(0, 16).map((el, i) => {
      mark(el, 'box-' + i);
      return { mark: 'box-' + i, kind: consent(el), required: !!el.required, checked: !!el.checked };
    });
    out.implied = !out.boxes.some((box) => box.kind === 'terms') &&
      (/\bby (clicking|continuing|creating|signing up)\b.{0,120}\b(agree|accept)\b/i.test(body) ||
        // German: "Indem du fortfährst, stimmst du unseren Bedingungen zu", "Mit der Registrierung akzeptieren Sie
        // ...", "Mit Klick auf Weiter bist du mit ... einverstanden": one statement that names the terms
        body.split(/(?<=[.!?])\s+/).some((sentence) =>
          !/\?$/.test(sentence) && !/(^|[^a-zäöüß])(nicht|kein(e[mnrs]?)?)(?![a-zäöüß])/i.test(sentence) &&
          /bedingungen|agb(?![a-zäöüß])|richtlinie|datenschutz|terms|privacy/i.test(sentence) &&
          new RegExp('(^|[^a-zäöüß])(indem|wenn (du|sie)|' +
            'mit (dem|der|deiner|ihrer|einem|einer|(einem |dem )?klick auf)|durch) .{0,120}' +
            '((stimmst|stimmen|akzeptierst|akzeptieren|erklärst|erklären)(?![a-zäöüß])|' +
            '(bist du|sind sie) (.{0,120} )?mit .{0,200}einverstanden)', 'i').test(sentence)));
    mark(button(/continue|weiter|create|erstellen|sign up|registrieren|agree|zustimmen|submit|fertig|done/i) ||
      one('button[type=submit], input[type=submit]'), 'submit');
    return out;
  }
  if (waiting) {
    out.kind = 'check_email';
    if (mark(mailCode, 'mail-code')) {
      mark(button(/verify|continue|weiter|bestätigen|sign in|anmelden|submit/i) ||
        one('button[type=submit], input[type=submit]'), 'submit');
    }
    return out;
  }
  if (mark(email, 'email')) {
    out.kind = 'email';
    mark(button(/continue with e-?mail|mit e-?mail fortfahren|^continue$|^weiter$|send|senden|sign in|anmelden/i) ||
      one('button[type=submit], input[type=submit]'), 'continue');
    return out;
  }
  if (/error|something went wrong|fehler/i.test(title + ' ' + text(one('h1')))) out.kind = 'error';
  return out;
})()"""


@dataclass(frozen=True)
class Box:
    mark: str
    kind: str
    required: bool
    checked: bool


@dataclass(frozen=True)
class Page:
    kind: str
    url: str
    width: float
    height: float
    code: str | None
    boxes: tuple[Box, ...]
    marks: frozenset[str] = frozenset()
    why: str | None = None
    """What made a `challenge` one (`WHYS`), for the runner log; None for every other kind."""
    implied: bool = False
    """A `register` page whose button accepts the terms without a box of its own."""


UNKNOWN = Page("unknown", "", 0.0, 0.0, None, ())


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def _box(item: object) -> Box | None:
    if not isinstance(item, dict):
        return None
    mark, kind = item.get("mark"), item.get("kind")
    required, checked = item.get("required"), item.get("checked")
    if (
        isinstance(mark, str)
        and MARK_RE.fullmatch(mark)
        and kind in BOX_CLASSES
        and isinstance(required, bool)
        and isinstance(checked, bool)
    ):
        return Box(mark, str(kind), required, checked)
    return None


def _form(data: object) -> Page | None:
    if not isinstance(data, dict) or data.get("kind") not in KINDS:
        return None
    url, view, code, boxes, marks = (data.get(name) for name in ("url", "view", "code", "boxes", "marks"))
    if not (
        isinstance(url, str)
        and len(url) <= URL_LIMIT
        and isinstance(view, list)
        and len(view) == 2
        and isinstance(boxes, list)
        and len(boxes) <= MAX_BOXES
        and isinstance(marks, list)
        and len(marks) <= MAX_BOXES * 2
        and all(isinstance(item, str) and MARK_RE.fullmatch(item) for item in marks)
    ):
        return None
    width, height = _number(view[0]), _number(view[1])
    checked = [_box(item) for item in boxes]
    found = tuple(item for item in checked if item is not None)
    if width is None or height is None or len(found) != len(checked):
        return None
    shown = code if isinstance(code, str) and CODE_RE.fullmatch(code) else None
    why = str(data["why"]) if data["kind"] == "challenge" and data.get("why") in WHYS else None
    marked = frozenset(str(item) for item in marks)
    return Page(str(data["kind"]), url, width, height, shown, found, marked, why, data.get("implied") is True)


def parse(text: str) -> Page:
    """The page of a `CLASSIFY` answer; `UNKNOWN` for an answer out of form."""
    try:
        data = json.loads(text)
    except ValueError:
        return UNKNOWN
    return _form(data) or UNKNOWN
