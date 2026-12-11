"""Payload text as the tools show it: JSON `\\uXXXX` escapes of readable characters decoded.

The SDK stores a captured payload as ASCII JSON, so "·" is in the trace as the
six characters `\\u00b7`. A model reads that as "·" and quotes "·", which is
then not a substring of the text it was given. Showing the character itself
makes the text a model reads and the text it copies the same.

Only escapes of printable non-ASCII characters are decoded, in valid JSON
text; every other character is returned as stored. The JSON value is the same
either way. Left escaped: control and invisible characters, a lone surrogate,
and an escaped backslash followed by "u".

Both readers of payload text (`get_span` and `search_trace`) use this, so
their offsets count characters of the same text.
"""

from __future__ import annotations

import json
import re

# A surrogate pair, one \uXXXX, or any other escape (consumed whole, so the "\\" of "\\u" never starts one).
_ESCAPE = re.compile(r"\\u([dD][89abAB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})|\\u([0-9a-fA-F]{4})|\\.", re.DOTALL)


def _decode(match: re.Match[str]) -> str:
    high, low, single = match.groups()
    if high:
        code = 0x10000 + ((int(high, 16) - 0xD800) << 10) + (int(low, 16) - 0xDC00)
    elif single:
        code = int(single, 16)
    else:
        return match[0]
    char = chr(code)
    # A surrogate is not printable, so a lone one stays escaped.
    return char if code > 0x7F and char.isprintable() else match[0]


def readable_payload(text: str) -> str:
    if "\\u" not in text:
        return text
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return text  # not JSON: a backslash is just a backslash
    return _ESCAPE.sub(_decode, text)
