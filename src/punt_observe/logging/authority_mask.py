r"""Port the quarry authority_mask.py reference (MIT, Punt Labs).

Mask the userinfo of every ``scheme://`` authority in a finished log record.

Replace ``scheme://userinfo@`` with ``scheme://[userinfo]@``, line by line.

The contract, which ``tests/test_log_redactor_oracle.py`` checks against a
generated grammar:

1. **Opener.**  A ``scheme:`` followed by two or more slashes opens an
   authority; whitespace may sit between the slashes.  The scheme is the run
   of scheme characters (letters, digits, ``+``, ``.``, ``-``) before the
   colon, of any length up to the token cap, and starts where the character
   before it is not a scheme character.  A scheme of ``http``, ``https``,
   ``ftp``, ``ftps``, ``ws`` or ``wss`` may also be broken by whitespace
   between its letters and before the colon; any other scheme is read
   unbroken, because joining arbitrary letters would eat the last word of the
   previous line.
2. **Authority.**  The text after the slashes up to the next ``/``, ``\``,
   ``?`` or ``#``, and never across a line break (``\n`` or ``\r``).
3. **Mask.**  When the authority holds an ``@``, everything from the scheme
   up to the last ``@`` of the authority is replaced.  The host, path and
   the rest of the line are not touched here.
4. **Joining within a line.**  A gap (whitespace) is crossed only when the text
   since the slashes already has *userinfo shape*: it is not a plain host,
   optionally with a numeric port.  Nothing else is ever joined, so a
   host-only URL followed by a space and text containing an ``@`` keeps its
   host, and the scheme-less pass masks a separate ``name:password@``.  One
   exception: ``name:12`` followed by a gap and digits and ``@`` is one
   password split in two.  The authority ends at the first ``@`` of a
   whitespace-free run, so a password holding both ``@`` and whitespace after
   the ``@`` is masked only to the last ``@`` of that run.
5. **Across a line break.**  A line that ends inside an authority of
   userinfo shape (no ``/``, ``?``, ``#`` or ``@`` yet) is masked to its last
   authority character, and marks the next line's first whitespace-free
   token as its continuation: that token alone is masked, up to its last
   ``@`` before a ``/``, ``?`` or ``#``.  A line that ends inside a plain
   host (or ``name:12``) is only a candidate: it is masked, too, if the next
   line's first token is not an address (or is digits and ``@`` after
   ``name:12``).  A gap the contract does not cross is a limit: a user with no
   ``:`` cut by a gap, a credential cut by two line breaks, and a ``?``,
   ``#`` or ``\`` in a URL's password (each ends the authority).
6. **Preservation.**  Every character outside a masked span is kept exactly.
   No line is deleted or merged, and no host is re-attributed.

Every scan moves forward over disjoint text and stops at the first ``/`` the
next opener must contain, so the cost is linear in the record.
"""

from __future__ import annotations

import re
from typing import Final

# ``name:12``, which a gap may show is the start of a password, not host:port.
_PORTLIKE: Final[re.Pattern[str]] = re.compile(r"[^:@]+:\d{1,5}")
_DIGITS_AT: Final[re.Pattern[str]] = re.compile(r"\d+@")
_EOL: Final[int] = -1
_STOPPED: Final[int] = -2
# What follows "[userinfo]" for each way of ending that is masked at once: a
# closed authority keeps its "@"; one cut off by the line's end has none.
_CLOSER: Final[dict[str, str]] = {"": "@", "userinfo": ""}

# A plain host name or bracketed IP literal, optionally with a numeric port:
# what an authority holds when it has no userinfo.
HOST: Final[re.Pattern[str]] = re.compile(
    r"(?:[A-Za-z0-9.\-]+|\[[0-9A-Fa-z:.%]+\])(?::\d{1,5})?"
)
# LogRedactor escapes the control characters before this runs.  The ones that
# are whitespace (tab apart) reach it as text, ``\x0b`` and the like, and
# are still whitespace here: a record then reads the same however many times
# it is redacted.
_WS_ESCAPES: Final[tuple[str, ...]] = (
    "\\x0b",
    "\\x0c",
    "\\x1c",
    "\\x1d",
    "\\x1e",
    "\\x1f",
    "\\x85",
    "\\u2028",
    "\\u2029",
)
_WS_ESC = r"\\(?:x(?:0b|0c|1[c-f]|85)|u202[89])"
_BLANK = rf"(?:[^\S\r\n]|{_WS_ESC})"
_SP = rf"{_BLANK}*"
_BOUNDARY = (
    r"(?:(?<![A-Za-z0-9+.\-])"
    + "".join(f"|(?<={re.escape(esc)})" for esc in _WS_ESCAPES)
    + ")"
)
_LINE: Final[re.Pattern[str]] = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")
_OPENER: Final[re.Pattern[str]] = re.compile(
    rf"{_BOUNDARY}(?P<scheme>"
    rf"(?:(?i:h{_SP}t{_SP}t{_SP}p(?:{_SP}s)?|f{_SP}t{_SP}p(?:{_SP}s)?"
    rf"|w{_SP}s(?:{_SP}s)?){_SP}|[A-Za-z0-9+.\-]{{1,2047}})"
    rf"):{_SP}(?:/{_SP}){{2,}}"
)
_ATOM: Final[re.Pattern[str]] = re.compile(
    rf"(?:(?!{_WS_ESC})\\(?:x[0-9a-f]{{2}}|u[0-9a-f]{{4}})|[^\s/\\?#])*"
)
_GAP: Final[re.Pattern[str]] = re.compile(rf"{_BLANK}+")
_LEAD: Final[re.Pattern[str]] = re.compile(_SP)  # matches even when empty
_WHITESPACE: Final[re.Pattern[str]] = re.compile(rf"(?:\s|{_WS_ESC})+")
# "/", "?" and "#" end an authority, and so does a backslash that does not
# begin an escape sequence.
_STOP: Final[re.Pattern[str]] = re.compile(r"[/?#]|\\(?!x[0-9a-f]{2}|u[0-9a-f]{4})")


def mask(text: str) -> str:
    """Return *text* with the userinfo of every URL authority masked."""
    out: list[str] = []
    open_as, span = "", (0, 0)
    for line in _LINE.finditer(text):
        cont = _continuation(line.group(), open_as) if open_as else (0, 0)
        if cont[1] and open_as != "userinfo":
            # The line before was only a candidate; now it is known to hold
            # the start of the userinfo.
            out[-1] = out[-1][: span[0]] + "[userinfo]" + out[-1][span[1] :]
        masked, open_as, span = _mask_line(line.group(), cont)
        out.append(masked)
    return "".join(out)


def _mask_line(line: str, cont: tuple[int, int]) -> tuple[str, str, tuple[int, int]]:
    """Return *line* masked, how it ends, and the span of an open host.

    It ends ``""`` (closed), ``"userinfo"`` (inside an authority that already
    has userinfo shape, masked to its end), or ``"host"`` or ``"port"`` (inside
    one that has not, left as it is, with its span in the returned text).
    """
    parts: list[str] = []
    kept = search = 0
    if cont[1]:
        parts.append(line[: cont[0]] + "[userinfo]@")
        kept = search = cont[1]
    ends, span = "", (0, 0)
    while opener := _OPENER.search(line, search):
        end, ends = _scan(line, opener.end())
        if end == opener.end() and ends and _GAP.search(opener.group()):
            ends = "host"  # ``w: //`` then nothing: prose, not a bare authority
        span = (opener.end(), end)
        if end and ends not in {"host", "port"}:
            scheme = _WHITESPACE.sub("", opener.group("scheme"))
            masked_as = f"{scheme}://[userinfo]{_CLOSER[ends]}"
            parts.append(line[kept : opener.start()] + masked_as)
            kept = search = end
        else:
            search = opener.end()
    parts.append(line[kept:])
    masked = "".join(parts)
    shift = len(masked) - len(line)
    return masked, ends, (span[0] + shift, span[1] + shift)


def _continuation(line: str, open_as: str) -> tuple[int, int]:
    """Return the span of the userinfo that opens *line*, or ``(0, 0)``.

    It is the line's first whitespace-free token, up to its last ``@``, and
    only if what precedes that ``@`` is userinfo (or the line before it
    already was), so an email address after a host-only URL is left alone.
    """
    start = next(_LEAD.finditer(line)).end()
    text = _atom_at(line, start).group()
    if "@" not in text:
        return 0, 0
    at = text.rindex("@")
    if open_as == "port" and _DIGITS_AT.match(text):
        return start, start + at + 1
    if open_as != "userinfo" and _is_email(text, at, line, start):
        return 0, 0
    return start, start + at + 1


def _is_email(text: str, at: int, line: str, pos: int) -> bool:
    """Return whether ``text[:at] @ …`` reads as an address, not as userinfo.

    It does when what precedes the ``@`` is a plain host name and no
    ``/``, ``?`` or ``#`` follows straight after the token: a URL's host is
    followed by its path, an address in prose is not.
    """
    ends_url = _STOP.match(line, pos + len(text)) is not None
    return bool(HOST.fullmatch(text[:at])) and not ends_url


def _atom_at(line: str, pos: int) -> re.Match[str]:
    """Return the run of authority characters at *pos* (possibly empty)."""
    # The pattern can match the empty string, so finditer always yields at *pos*.
    return next(_ATOM.finditer(line, pos))


def _scan(line: str, start: int) -> tuple[int, str]:
    """Return where the masked span ends (0 if none), and how the line ends.

    *start* is just after the slashes.  The span ends after the last ``@``.
    If the line ends inside the authority first, the second value is
    ``"userinfo"`` when the authority already has userinfo shape (and the
    span then ends after its last character) and ``"host"`` when it does not.
    A part after an ``@`` that is not a host name is still userinfo, so the
    scan goes on to a later ``@`` in the same run of text.
    """
    pos, best = start, 0
    shaped = False
    while True:
        atom = _atom_at(line, pos)
        text = atom.group()
        if "@" in text:
            best, ends = _after_at(text, line, pos, best, shaped=shaped)
            shaped = True
            if ends:
                return best, ""
        else:
            shaped = shaped or _is_userinfo(text)
        nxt = _resume(line, atom.end(), text, shaped=shaped)
        if nxt == _EOL:
            return atom.end(), _open_as(text, shaped=shaped)
        if nxt == _STOPPED:
            return best, ""
        pos, shaped = nxt, True


def _resume(line: str, end: int, text: str, *, shaped: bool) -> int:
    """Return where the scan goes on past *end*, ``_EOL`` or ``_STOPPED``."""
    nxt = _next(line, end)
    if nxt in (_EOL, _STOPPED):
        return nxt
    # Contract 4: no gap is crossed until the text is shaped, unless the next
    # run finishes a password that began as ``name:12``.
    if shaped or _splits_port(text, _atom_at(line, nxt).group()):
        return nxt
    return _STOPPED


def _after_at(
    text: str, line: str, pos: int, best: int, *, shaped: bool
) -> tuple[int, bool]:
    """Return where the span ends after the last ``@`` of *text*.

    An address leaves the span at *best*.

    The second value is true when the authority ends there.  A part after the
    ``@`` that is not a host is still userinfo (``u@x: pw@host``).
    """
    at = text.rindex("@")
    tail = text[at + 1 :]
    ends = not tail or bool(HOST.fullmatch(tail))
    if ends and not shaped and _is_email(text, at, line, pos):
        return best, True
    return pos + at + 1, ends


def _open_as(text: str, *, shaped: bool) -> str:
    """Return how a line ends inside an authority whose last run is *text*."""
    # An authority with nothing in it yet has no host to be only a host.
    if shaped or not text:
        return "userinfo"
    return "port" if _PORTLIKE.fullmatch(text) else "host"


def _splits_port(text: str, following: str) -> bool:
    """Return whether ``name:12`` and ``34@`` are one password split by a gap."""
    return bool(_PORTLIKE.fullmatch(text) and _DIGITS_AT.match(following))


def _is_userinfo(text: str) -> bool:
    """Return whether *text* cannot be a bare host (it has a ``:`` or the like)."""
    return bool(text) and not HOST.fullmatch(text)


def _next(line: str, end: int) -> int:
    """Return where the authority goes on after *end*, or why it does not."""
    gap = _GAP.match(line, end)
    after = gap.end() if gap else end
    if after >= len(line) or line[after] in "\r\n":
        return _EOL
    if after == end or not _atom_at(line, after).group():
        return _STOPPED
    return after
