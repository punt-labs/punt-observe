"""Port the quarry log_redactor.py reference (MIT, Punt Labs).

Mask URL secrets, bearer credentials and control characters in a finished log line.
These are the rules alone: they read nothing from the process or the machine.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from typing import ClassVar, Self
from urllib.parse import SplitResult

import punt_observe.logging.authority_mask as authority_mask

_UNSAFE = frozenset({"Cc", "Cf", "Zl", "Zp"})


def _shortened(scheme: str, netloc: str, path: str) -> str:
    """Return the log form ``scheme://host[:port]/…(segments=N)`` of a URL.

    A secret can live in any path segment and no heuristic recognizes every token
    (a JWT, padded base64, a short code), so a log shows how many segments a path
    had and nothing of what they said.
    """
    count = len([part for part in path.split("/") if part])
    return f"{_safe(scheme)}://{_safe(netloc)}/…(segments={count})"


def _safe(text: str) -> str:
    """Escape the control, format and separator characters in *text*.

    ``UrlSyntax`` refuses them, so only the tolerant reading of a refused URL
    can carry one here; they must not reorder or forge a log line.
    """
    return "".join(_escaped(ch) for ch in text)


def _escaped(ch: str) -> str:
    r"""Return *ch*, or its ``\xNN`` / ``\uNNNN`` escape when it is unsafe."""
    if unicodedata.category(ch) not in _UNSAFE:
        return ch
    return f"\\x{ord(ch):02x}" if ord(ch) <= 0xFF else f"\\u{ord(ch):04x}"


class Redaction:
    r"""Strip credentials and control characters from a log line.

    The last line of defence, applied to the finished text (message, arguments and
    traceback alike) at the one place every record is written.  The types that
    carry a URL are the guarantee; this catches whatever a library quotes
    regardless: ``scheme://user:pw@host/path?query#fragment`` becomes
    ``scheme://host/…(segments=1)``; bare ``user:pw@`` and path queries are masked.
    A control character is escaped so it cannot forge or hide a log line.
    ``Bearer <token>`` keeps the scheme but replaces the token with ``[bearer]``.

    The contract, in the order it is applied:

    1. Input is prebounded at :attr:`MAX_RECORD` characters, with a visible marker.
    2. Home prefixes become ``~``; control characters are escaped (``\x1b``),
       so every later step reads the
       text that is written.  Newlines are kept; :meth:`one_line` escapes them.
    3. The userinfo of every ``scheme://`` authority is masked as
       :mod:`~punt_observe.logging.authority_mask` specifies: to the last ``@``,
       never across a line break except for the one continuation it names, and
       with everything outside the masked span kept exactly.
    4. Bearer credentials are masked wherever they occur on a line.
    5. Each whitespace-free token is then worked alone.  A token longer than
       :attr:`MAX_TOKEN` is replaced; a URL becomes its log form; a bare
       ``user:password@`` and URL/path queries are masked.

    Steps 2 to 5 repeat until a pass changes nothing (the mask one pass leaves can
    read differently to the next), so redacting a record twice gives the record
    redacted once.  After :attr:`PASSES` passes without a fixed point the record is
    withheld: :meth:`settle` says so with ``None``, for a caller that has the
    record and can say what was withheld. Final UTF-8 output, including the marker,
    is capped at :attr:`MAX_RECORD` bytes. Redaction never logs.

    A line with no control character, no ``scheme://``, no
    ``user:password@``, no URL/path query, no text shaped like a bearer credential,
    no token over :attr:`MAX_TOKEN` and no home prefix comes back unchanged.

    It runs under the handler lock and holds the GIL, so its cost must be linear
    in the record: every pattern is bounded, a token is worked once, and a
    pattern runs only on a token that holds the character it needs.
    """

    _mask_home: Callable[[str], str]

    MAX_TOKEN: ClassVar[int] = 2048
    MAX_RECORD: ClassVar[int] = 64 * 1024
    PASSES: ClassVar[int] = 8

    # Each closing bracket and the opener it pairs with.
    _OPENERS: ClassVar[dict[str, str]] = {")": "(", "]": "["}

    _TOKEN: ClassVar[re.Pattern[str]] = re.compile(r"\S+")
    # The authority's userinfo runs to its last "@" before the first "/", "?" or "#"
    # whatever it holds (a quote or an angle bracket included), so a password never
    # ends a match early.  The host is the rest of the authority, and is shown only
    # if it is a plain host name or bracketed IP literal with a numeric port.
    _SCHEME_URL: ClassVar[re.Pattern[str]] = re.compile(
        r"(?<![A-Za-z0-9+.\-])(?P<scheme>[A-Za-z0-9+.\-]{1,2047})://"
        r"(?:[^\s/\\?#]*@)?(?P<host>[^\s/\\?#'\"<>@]*)"
        r"(?P<path>(?:[^\s?#'\"<>][^\s?#\"<>]*)?)(?:[?#]\S*)?"
    )
    _FORM: ClassVar[re.Pattern[str]] = re.compile(r"/…\(segments=\d+\)[).,;:\]}]*")
    # Scheme-less "user:password@": tried only where a run of user characters
    # begins, so each run is scanned once however long the token is.
    _USERINFO: ClassVar[re.Pattern[str]] = re.compile(
        r"(?<![^\s/@:'\"<>])[^\s/@:'\"<>]{0,2048}:[^\s/@'\"<>]{0,2048}@"
    )
    _QUERY: ClassVar[re.Pattern[str]] = re.compile(r"\?(?![,.;:)\]}!]+$)\S{1,2048}")
    _BEARER_QUERY: ClassVar[re.Pattern[str]] = re.compile(r"(?<=\[bearer\])\?\S+")
    _FRAGMENT: ClassVar[re.Pattern[str]] = re.compile(r"#\S{1,2048}")
    # Detect overlapping "bearer Bearer TOKEN" without joining matches.
    # Leave scheme URLs intact for the URL redactor.
    _BEARER: ClassVar[re.Pattern[str]] = re.compile(
        r"(?:(?<![\w-])|(?<=\\[nrt])|(?<=\\x[0-9a-fA-F]{2})"
        r"|(?<=\\u[0-9a-fA-F]{4})|(?<=\\U[0-9a-fA-F]{8})"
        r"|(?:\\x1b\[|\\x9b)[0-9;:]*m)"
        r"(?i:bearer)(?:[ \t]|\\(?:t|x(?:09|0[bB]|20)))++[\"'<`]?"
        r"(?=([A-Za-z0-9._~+/%-][A-Za-z0-9._~+/=%-]*+)(?!://))"
    )
    _CONTROL: ClassVar[re.Pattern[str]] = re.compile(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]"
    )
    # Line breaks and the bidi marks that reorder or hide what follows.
    _MARKS = r"\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069"
    _LINE_BREAKS: ClassVar[re.Pattern[str]] = re.compile(f"[\r\n{_MARKS}]")
    _BIDI: ClassVar[re.Pattern[str]] = re.compile(f"[\r{_MARKS}]")

    def __new__(cls, mask_home: Callable[[str], str]) -> Self:
        """Redact with *mask_home*, which alone knows where home is."""
        self = super().__new__(cls)
        self._mask_home = mask_home
        return self

    def __getnewargs__(self) -> tuple[Callable[[str], str]]:
        """Let ``copy`` and ``pickle`` rebuild through ``__new__``."""
        return (self._mask_home,)

    def settle(self, text: str) -> str | None:
        """Return *text* with secrets masked, or ``None`` on failure.

        ``None`` means the passes did not settle, so nothing of *text* may be shown.

        It logs nothing: a log call from inside a handler's ``format`` would
        reach that same handler.
        """
        text, marker = self._bounded(text)
        # A mask can leave text the next pass reads differently (a placeholder
        # beside a ``:`` or a ``/``), so the passes repeat until one changes
        # nothing.  That is what makes redacting a second time a no-op.
        for _ in range(self.PASSES):
            masked = self._once(text)
            if masked == text:
                return self._finish(text, marker)
            text = masked
        # No fixed point: what is left may still hold what a pass would mask.
        return None

    @classmethod
    def _bounded(cls, text: str) -> tuple[str, str]:
        """Prebound work, retaining quarry's separate truncation marker."""
        if len(text) <= cls.MAX_RECORD:
            return text, ""
        discarded = len(text) - cls.MAX_RECORD
        if discarded <= cls.MAX_RECORD:
            dropped = len(
                text[cls.MAX_RECORD :].encode("utf-8", errors="backslashreplace")
            )
            marker = f" […truncated {dropped} bytes]"
        else:
            marker = f" […truncated at least {discarded} bytes]"
        return text[: cls.MAX_RECORD], marker

    @classmethod
    def _finish(cls, text: str, marker: str) -> str:
        """Apply the final byte cap after redaction, keeping its marker intact."""
        raw = text.encode("utf-8", errors="backslashreplace")
        if len(raw) + len(marker.encode()) > cls.MAX_RECORD:
            marker = marker or " [truncated]"
            raw = raw[: cls.MAX_RECORD - len(marker.encode())]
        return raw.decode("utf-8", errors="ignore") + marker

    def _once(self, text: str) -> str:
        """Escape controls and mask credentials, then redact each token."""
        # Escaped first, so the text every later step sees is the text that is
        # written.
        text = self._mask_home(text)
        text = self._CONTROL.sub(self._escape, text)
        if ":" in text and "@" in text:
            text = authority_mask.mask(text)
        if "bearer" in text.lower():
            text = self._mask_bearers(text)
        return self._TOKEN.sub(self._mask_token, text)

    @classmethod
    def _mask_bearers(cls, text: str) -> str:
        """Mask bearer tokens without joining separate log lines."""
        parts: list[str] = []
        end = 0
        for match in cls._BEARER.finditer(text):
            start, stop = match.span(1)
            parts.extend((text[end:start], "[bearer]"))
            end = stop
        if not parts:
            return text
        return cls._BEARER_QUERY.sub("?[query]", "".join((*parts, text[end:])))

    @staticmethod
    def url_form(url: SplitResult) -> str:
        """Return ``scheme://host[:port]/…(segments=N)``, the log form of a URL."""
        host = url.netloc.rpartition("@")[2]
        return _shortened(url.scheme, host, url.path)

    @classmethod
    def one_line(cls, message: str) -> str:
        """Return *message* with line breaks and bidi controls escaped.

        Applied to a record's message alone, so a name or a URL carrying a newline
        cannot forge a log line, while a traceback keeps its own.
        """
        return cls._LINE_BREAKS.sub(cls._escape, message)

    @classmethod
    def quoted(cls, value: str) -> str:
        """Return *value* as one quoted line: ``repr`` with line breaks escaped.

        For text that is shown to a reader, human or model, but that an outside
        party chose (a directory name, say): quoting marks where it begins and
        ends, and no character in it can start a new line or hide the rest of
        this one.
        """
        return cls.one_line(repr(value))

    @classmethod
    def continuation(cls, block: str) -> str:
        """Return a multi-line *block* with every line indented by a tab.

        For a traceback or a stack, whose own newlines are kept but must never
        let a line begin a record: an exception message can hold anything,
        including a forged timestamp.  Carriage returns and bidi marks are
        escaped.
        """
        escaped = cls._BIDI.sub(cls._escape, block.rstrip("\n"))
        return "\t" + escaped.replace("\n", "\n\t")

    @classmethod
    def _mask_token(cls, match: re.Match[str]) -> str:
        """Return one whitespace-free token, masked or replaced when too long.

        Every pattern excludes whitespace, so working a token at a time finds what
        a pass over the whole line would, and the length test is one comparison
        per token rather than a quantifier retried at every offset.
        """
        token = match.group()
        if len(token) > cls.MAX_TOKEN:
            return "[…]"
        if "://" in token:
            token = cls._SCHEME_URL.sub(cls._bare_url, token)
            # A character the path stops at (a quote, say) leaves a later
            # fragment outside the URL match, and a fragment can carry a token.
            token = cls._FRAGMENT.sub("#[fragment]", token)
        elif cls._is_host_query(token):
            return cls._mask_host_query(token)
        elif "?" in token and "/" in token.partition("?")[0]:
            return cls._mask_path_query(token)
        # A password may hold "?" and "#", so userinfo goes before the query.
        if "@" in token:
            token = cls._USERINFO.sub("[userinfo]@", token)
        return cls._QUERY.sub("?[query]", token) if "?" in token else token

    @classmethod
    def _mask_host_query(cls, token: str) -> str:
        """Mask ``host:port?...``.

        The query starts at "?", so an ``@`` inside it is no userinfo boundary
        and none of it may show.  If one follows, the text may instead be
        ``user:digits?...@host``, so the head is masked too.
        """
        head, _, query = token.partition("?")
        return ("[userinfo]" if "@" in query else head) + "?[query]"

    @classmethod
    def _mask_path_query(cls, token: str) -> str:
        """Mask a scheme-less path followed by a query."""
        head, _, query = token.partition("?")
        if ":" in head.rsplit("/", 1)[-1] and "@" in query:
            return "[userinfo]"
        return cls._USERINFO.sub("[userinfo]@", head) + "?[query]"

    @classmethod
    def _is_host_query(cls, token: str) -> bool:
        """Return whether *token* is a bare host (and port) followed by a query."""
        head, _, _ = token.partition("?")
        return bool(cls._QUERY.search(token)) and bool(
            authority_mask.HOST.fullmatch(head)
        )

    @staticmethod
    def _escape(match: re.Match[str]) -> str:
        char = match.group()
        code = ord(char)
        if char in "\r\n":
            return repr(char)[1:-1]
        if code <= 0xFF:
            return f"\\x{code:02x}"
        return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"

    @classmethod
    def _bare_url(cls, match: re.Match[str]) -> str:
        """Return a URL match as ``scheme://host[:port]/…(segments=N)``.

        Delimiters that end the match but are no part of a URL's meaning stay
        outside it and follow the log form unchanged.  A URL already in that form
        is returned as it stands, so redacting twice changes nothing.
        """
        core, tail = cls._split_tail(match.group(), match.string[: match.start()])
        inner = cls._SCHEME_URL.fullmatch(core)
        return cls._log_form(inner or match) + (tail if inner else "")

    @classmethod
    def _split_tail(cls, url: str, outside: str) -> tuple[str, str]:
        """Return *url* without its trailing delimiters, and what is kept of them.

        *outside* is the text of the token before the URL.  Prose after a query or
        a fragment is not kept as it stands, since it may be the end of a secret:
        only as many closers survive as *outside* has unmatched openers.  A ``:``
        after a bare host stays in the URL, where the host position is masked.
        """
        core, tail = cls._peel(url)
        rest = core.partition("://")[2]
        if ":" in tail and not any(char in rest for char in "/?#"):
            return url, ""
        if "?" in core or "#" in core:
            return core, cls._closers(tail, outside)
        return core, tail

    @classmethod
    def _closers(cls, tail: str, outside: str) -> str:
        """Return the closers of *tail* that close an opener left open in *outside*."""
        open_count = {
            closer: outside.count(opener) - outside.count(closer)
            for closer, opener in cls._OPENERS.items()
        }
        kept: list[str] = []
        for char in tail:
            if open_count.get(char, 0) > 0:
                open_count[char] -= 1
                kept.append(char)
        return "".join(kept)

    @classmethod
    def _peel(cls, url: str) -> tuple[str, str]:
        """Split off the usual linkify tail: ``, . : ;`` and any unmatched closer.

        A ``)`` or ``]`` is prose when it closes nothing opened inside the URL.
        """
        counts = Counter(url)
        end = len(url)
        while end:
            last = url[end - 1]
            opener = cls._OPENERS.get(last)
            if opener is not None:
                if counts[last] <= counts[opener]:
                    break
            elif last not in ".,:;'":
                break
            counts[last] -= 1
            end -= 1
        return url[:end], url[end:]

    @classmethod
    def _log_form(cls, match: re.Match[str]) -> str:
        """Return the log form of a URL match."""
        host = match.group("host")
        if not authority_mask.HOST.fullmatch(host):
            host = "[host]"
        path = match.group("path")
        if cls._FORM.fullmatch(path):
            return f"{match.group('scheme')}://{host}{path}"
        return _shortened(match.group("scheme"), host, path)
