"""Unicode Grade 1 (uncontracted) braille for the tactile views.

Everything is lowercase: signal names such as A and a are the same signal, so no
capital signs are emitted. Digits get the number sign and use the a-j cells; a
letter a-j straight after digits needs the letter sign so it is not read as a
digit. Anything that cannot be translated is spelled out when a word is known
(e.g. the XOR sign), otherwise dropped, and `to_braille_notes` says what was dropped.
"""

import re

_LETTERS = dict(
    zip(
        "abcdefghijklmnopqrstuvwxyz",
        "⠁⠃⠉⠙⠑⠋⠛⠓⠊⠚⠅⠇⠍⠝⠕⠏⠟⠗⠎⠞⠥⠧⠺⠭⠽⠵",
    )
)
_DIGITS = dict(zip("1234567890", "⠁⠃⠉⠙⠑⠋⠛⠓⠊⠚"))
NUMBER_SIGN = "⠼"
OPEN_QUOTE = "⠦"
CLOSE_QUOTE = "⠴"
LETTER_SIGN = "⠰"
SPACE = "⠀"

_PUNCT = {
    ".": "⠲",
    ",": "⠂",
    ";": "⠆",
    ":": "⠒",
    "-": "⠤",
    "'": "⠄",
    "?": "⠦",
    "!": "⠖",
    "(": "⠐⠣",
    ")": "⠐⠜",
    "[": "⠨⠣",
    "]": "⠨⠜",
    "/": "⠸⠌",
    "=": "⠐⠶",
    "+": "⠐⠖",
    "*": "⠐⠔",
    "&": "⠈⠯",
    "_": "⠨⠤",
    "#": "⠸⠹",
    "%": "⠨⠴",
    "@": "⠈⠁",
}
# Symbols with no Grade 1 cell worth using: spell the word instead.
_SPELLED = {
    "¬": "not ",
    "~": "not ",
    "∧": " and ",
    "·": " and ",
    "∨": " or ",
    "⊕": " xor ",
    "⊼": " nand ",
    "⊽": " nor ",
    "≠": " not equal ",
    "→": " to ",
    "µ": "mu",
    "μ": "mu",
    "Ω": "ohm",
    "Σ": "sigma",
}


def to_braille_notes(text: str) -> tuple[str, list[str]]:
    """Translate `text`; returns (braille, notes about anything that was dropped)."""
    out: list[str] = []
    dropped: list[str] = []
    in_number = False
    quote_open = False
    text = "".join(_SPELLED.get(ch, ch) for ch in text.replace("\t", " ")) if text else ""
    for k, ch in enumerate(text):
        c = ch.lower()
        if c == '"':
            in_number = False
            out.append(CLOSE_QUOTE if quote_open else OPEN_QUOTE)
            quote_open = not quote_open
            continue
        if c == "." and not in_number and text[k + 1:k + 2].isdigit():
            # A number that starts with its decimal point: the number sign comes first (".5" -> #.e).
            out.extend([NUMBER_SIGN, _PUNCT["."]])
            in_number = True
            continue
        if c in _DIGITS:
            if not in_number:
                out.append(NUMBER_SIGN)
                in_number = True
            out.append(_DIGITS[c])
            continue
        if c in _LETTERS:
            if in_number and c in "abcdefghij":
                out.append(LETTER_SIGN)
            in_number = False
            out.append(_LETTERS[c])
            continue
        if c in (" ", "\n", SPACE):
            in_number = False
            out.append(SPACE)
            continue
        if c in _PUNCT:
            in_number = c in ".,"  and in_number  # a decimal point or comma keeps number mode
            out.append(_PUNCT[c])
            continue
        in_number = False
        if c not in dropped:
            dropped.append(c)
    notes = [f"Dropped {len(dropped)} character(s) with no Grade 1 braille: {''.join(dropped)!r}"] if dropped else []
    return re.sub(f"{SPACE}{{2,}}", SPACE, "".join(out)).strip(SPACE), notes


def to_braille(text: str) -> str:
    return to_braille_notes(text)[0]
