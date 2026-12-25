"""Making text from files and websites safe to show."""

import re

# Control characters and direction overrides could disguise what the user is approving.
_UNSAFE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")


def clean(text: str) -> str:
    return _UNSAFE.sub(lambda m: f"<U+{ord(m[0]):04X}>", text)
