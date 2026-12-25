"""What never leaves an e-mail in readable form: bank account numbers, Aadhaar numbers,
OTPs and passwords. Applied to everything the reader keeps from a mail's text — the
interaction's summary and notes, the extracted fields, the review queue's excerpt.

Amounts survive: Indian amounts are written with commas or in lakh/crore, and a bare
run of 9–10 digits is masked only when an account word stands just before it.
"""

from __future__ import annotations

import re
from typing import Any, overload

_ACCOUNT_WORDS = r"(?:a/?c|acct|account|ac)\s*(?:no\.?|number|num|#)?\s*[:.\-]?\s*"
# 9–18 digits after an account word (spaces or dashes allowed inside)
_ACCOUNT_RX = re.compile(r"(?i)(" + _ACCOUNT_WORDS + r")(\d[\d \-]{7,22}\d)")
# any bare run of 11–18 digits: no amount is written that way
_LONG_RX = re.compile(r"(?<!\d)(?<!\d[.,])(\d{11,18})(?!\d)(?![.,]\d)")
# Aadhaar: 1234 5678 9012
_AADHAAR_RX = re.compile(r"(?<!\d)(\d{4})[ \-](\d{4})[ \-](\d{4})(?!\d)")
_OTP_RX = re.compile(r"(?i)(\b(?:otp|one[- ]time password|verification code|passcode)\b\D{0,20})(\d{4,8})")
_PASSWORD_RX = re.compile(r"(?i)(\b(?:password|passwd|pwd|pin)\b\s*(?:is|:|-)\s*)(\S+)")


def _keep_last4(digits: str) -> str:
    only = re.sub(r"\D", "", digits)
    return "XXXX" + only[-4:] if len(only) > 4 else "XXXX"


@overload
def mask(text: str) -> str: ...
@overload
def mask(text: None) -> None: ...
def mask(text: str | None) -> str | None:
    if not text:
        return text
    t = _ACCOUNT_RX.sub(lambda m: m.group(1) + _keep_last4(m.group(2)), text)
    t = _AADHAAR_RX.sub(lambda m: "XXXX XXXX " + m.group(3), t)
    t = _LONG_RX.sub(lambda m: _keep_last4(m.group(1)), t)
    t = _OTP_RX.sub(lambda m: m.group(1) + "[withheld]", t)
    t = _PASSWORD_RX.sub(lambda m: m.group(1) + "[withheld]", t)
    return t


def mask_deep(value: Any) -> Any:
    """Every string in a dict / list, masked."""
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, list):
        return [mask_deep(v) for v in value]
    if isinstance(value, dict):
        return {k: mask_deep(v) for k, v in value.items()}
    return value
