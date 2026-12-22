"""Validate HTTP links without fetching, rewriting, or logging them."""

import ipaddress
import re
import unicodedata
from urllib.parse import urlsplit

import idna


def validate_url(value: str) -> str:
    url = value.strip(" \t\r\n")
    if not url:
        raise ValueError("Enter an HTTP or HTTPS link.")
    if any(c.isspace() or unicodedata.category(c) in {"Cc", "Cs", "Cf"} for c in url):
        raise ValueError("The link contains whitespace or an invisible character. Copy the encoded link again.")
    if re.search(r'[<>"{}|\\^`]|%(?![0-9a-fA-F]{2})', url):
        raise ValueError("The link contains an invalid character or percent escape.")

    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError
        authority = parts.netloc.rsplit("@", 1)[-1]
        if parts.netloc.count("@") > 1 or authority.endswith(":") or parts.port == 0:
            raise ValueError
        if authority.startswith("["):
            ipaddress.IPv6Address(parts.hostname)
            if not re.fullmatch(r"\[[^\]]+\](?::[0-9]+)?", authority):
                raise ValueError
        else:
            try:
                ipaddress.IPv4Address(parts.hostname)
            except ValueError:
                if re.fullmatch(r"[0-9.]+", parts.hostname):
                    raise ValueError
                idna.encode(parts.hostname, uts46=True)
    except (ValueError, UnicodeError):
        raise ValueError("Enter a valid link beginning with http:// or https://.") from None
    return url
