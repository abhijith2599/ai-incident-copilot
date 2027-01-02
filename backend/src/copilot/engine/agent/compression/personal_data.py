"""E-mail addresses and public IP addresses become placeholders, the same one for the same value.

Private addresses stay, and so does everything that has a port: `host:port` names a connection, which a
diagnosis must be able to cite. There is no pattern for phone numbers, because it hits dates and metrics.
"""

import hashlib
import ipaddress
import re
from typing import Final

# The local part starts with a letter or digit, so that "+@router.get" of a diff is no address. A slash behind
# it makes it the password and host of a URL.
_EMAIL: Final = re.compile(
    r"(?<![\w.%+-])[A-Za-z0-9][A-Za-z0-9._%+-]*@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?!\.?[\w-]|:\d|/)"
)
_IPV4: Final = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d|:\d)")
# Wider than an address; `ipaddress` decides, so that a time such as 10:02:00 stays.
_IPV6: Final = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:]|\.\d|\]:\d)")


def masked(text: str) -> str:
    """`text` with its placeholders."""
    text = _EMAIL.sub(lambda match: _placeholder("email", match[0].lower()), text)
    return _IPV6.sub(_ip, _IPV4.sub(_ip, text))


def _ip(match: re.Match[str]) -> str:
    text, end = match[0], ""
    if text.endswith(":") and not text.endswith("::"):  # "connect to <address>: refused"
        text, end = text[:-1], ":"
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return match[0]
    return _placeholder("ip", address.compressed) + end if address.is_global else match[0]


def _placeholder(kind: str, value: str) -> str:
    # From the value and not from a counter, so that no state has to travel through the renderers.
    return f"<{kind}-{hashlib.sha256(value.encode('utf-8', 'surrogatepass')).hexdigest()[:4]}>"
