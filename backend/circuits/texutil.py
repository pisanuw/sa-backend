"""Turning signal names into safe LaTeX."""

import re

_SPECIAL = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def escape_text(s: str) -> str:
    return "".join(_SPECIAL.get(c, c) for c in s)


def math_name(name: str) -> str:
    """'A' -> 'A', 'A0' or 'A_0' -> 'A_{0}', 'Cin' -> '\\mathrm{Cin}'."""
    m = re.fullmatch(r"([A-Za-z]+)_?(\d+)", name)
    if m:
        letters, digits = m.groups()
        base = letters if len(letters) == 1 else rf"\mathrm{{{letters}}}"
        return f"{base}_{{{digits}}}"
    if re.fullmatch(r"[A-Za-z]", name):
        return name
    return rf"\mathrm{{{escape_text(name)}}}"
