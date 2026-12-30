"""Lecture slides: fetching a deck from a link, slide hashes, boxes, and matching slides after an edit.

Nothing here touches the database or Flask; `backend/jobs/lecture_decks.py` and
`backend/routes/lecture_decks.py` use these helpers.

Links are fetched with every hop checked: only http(s) on the default ports, only hosts whose
addresses are all public, and the connection goes to the address that was checked (the host name
is sent for TLS and the Host header), so a DNS answer that changes between the check and the
connection can't reach an internal service. Google Slides, Google Drive and Dropbox share links are
rewritten to their PDF download.
"""

import hashlib
import ipaddress
import logging
import re
import socket
import time
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import httpx
from PIL import Image, ImageOps

SIMILAR_SLIDE_BITS = 10  # difference-hash distance under which two slides count as "the same slide, edited"
CROP_PADDING = 15  # in 0..1000 slide units, added on each side of a box before it is read
MAX_REDIRECTS = 5

log = logging.getLogger(__name__)


class DeckError(Exception):
    """The deck could not be fetched or read; the message is shown to the person."""


# --- Hashes ----------------------------------------------------------------------------------


def content_hash(img: Image.Image) -> str:
    """Hash of how the slide looks, not of the file bytes.

    Rendered small, in grey, with values rounded, so re-exports of the same deck (new PDF metadata,
    slightly different antialiasing) hash the same, while any visible edit changes the hash.
    """
    small = ImageOps.grayscale(img).resize((256, max(1, round(256 * img.height / img.width))), Image.Resampling.BILINEAR)
    quantised = bytes(v >> 4 for v in small.tobytes())
    return hashlib.sha256(f"{small.width}x{small.height}".encode() + quantised).hexdigest()


def difference_hash(img: Image.Image) -> str:
    """64-bit difference hash as 16 hex digits: a small Hamming distance means "nearly the same slide"."""
    small = ImageOps.grayscale(img).resize((9, 8), Image.Resampling.BILINEAR)
    px = small.tobytes()
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return format(bits, "016x")


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def deck_hash(slide_hashes: list[str]) -> str:
    return hashlib.sha256("\n".join(slide_hashes).encode()).hexdigest()


# --- Boxes (0..1000 slide coordinates: [x_min, y_min, x_max, y_max]) -------------------------


def clean_box(box) -> list[int]:
    """A box from a client or the model, ordered and clamped. Raises ValueError."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValueError("A box is four numbers: x_min, y_min, x_max, y_max (0 to 1000).")
    try:
        x0, y0, x1, y1 = (int(round(float(v))) for v in box)
    except (TypeError, ValueError):
        raise ValueError("A box is four numbers: x_min, y_min, x_max, y_max (0 to 1000).")
    x0, x1 = sorted((min(max(x0, 0), 1000), min(max(x1, 0), 1000)))
    y0, y1 = sorted((min(max(y0, 0), 1000), min(max(y1, 0), 1000)))
    if x1 - x0 < 10 or y1 - y0 < 10:
        raise ValueError("A box must be at least 1% of the slide wide and tall.")
    return [x0, y0, x1, y1]


def iou(a, b) -> float:
    iw = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    ih = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = iw * ih
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union else 0.0


def crop_box(img: Image.Image, box) -> Image.Image:
    """The part of a slide inside `box`, with a little padding so edge labels are kept."""
    p = CROP_PADDING
    left = max(0, box[0] - p) * img.width / 1000
    top = max(0, box[1] - p) * img.height / 1000
    right = min(1000, box[2] + p) * img.width / 1000
    bottom = min(1000, box[3] + p) * img.height / 1000
    return img.crop((round(left), round(top), round(right), round(bottom)))


# --- Matching slides after the deck changed ----------------------------------------------------


def suggest_mapping(old: list[dict], new: list[dict], pages: list[int]) -> list[dict]:
    """For each old slide that has diagrams, guess where it is in the new deck.

    `old` and `new` are [{"page", "hash", "dhash"}]. Exact look-alikes first (preferring the same
    page, then the nearest), then near look-alikes (an edited slide), then the same page number as a
    last resort. Each suggestion is {"old", "new" (or None), "changed", "match"}.
    """
    old_by_page = {s["page"]: s for s in old}
    new_pages = {x["page"] for x in new}
    out = []
    taken: set[int] = set()
    for n in pages:
        s = old_by_page.get(n)
        if s is None:
            out.append({"old": n, "new": n if n in new_pages else None, "changed": True, "match": "none"})
            continue
        exact = [x for x in new if x["hash"] == s["hash"] and x["page"] not in taken]
        if exact:
            best = min(exact, key=lambda x: abs(x["page"] - n))
            taken.add(best["page"])
            out.append({"old": n, "new": best["page"], "changed": False, "match": "exact"})
            continue
        dist = [(hamming(s["dhash"], x["dhash"]), abs(x["page"] - n), x["page"]) for x in new if x["page"] not in taken]
        near = [d for d in dist if d[0] <= SIMILAR_SLIDE_BITS]
        if near:
            best = min(near)
            taken.add(best[2])
            out.append({"old": n, "new": best[2], "changed": True, "match": "similar"})
            continue
        same = n if n in new_pages and n not in taken else None
        if same is not None:
            taken.add(same)
        out.append({"old": n, "new": same, "changed": True, "match": "none"})
    return out


# --- Links -------------------------------------------------------------------------------------

_GOOGLE_SLIDES = re.compile(r"^https://docs\.google\.com/presentation/d/([A-Za-z0-9_-]+)")
_GOOGLE_DRIVE = re.compile(r"^https://drive\.google\.com/(?:file/d/|open\?id=)([A-Za-z0-9_-]+)")
_DROPBOX = re.compile(r"^https://(?:www\.)?dropbox\.com/")


def _download_error(e: Exception) -> DeckError:
    """A network error as a message for the person; the exception itself goes to the log."""
    log.info("Deck download failed: %r", e)
    if isinstance(e, httpx.TimeoutException):
        return DeckError("The link took too long to respond.")
    if isinstance(e, httpx.ConnectError):
        return DeckError("Could not connect to the server at that link.")
    return DeckError("Could not download the deck from that link.")


def download_url(url: str) -> str:
    """The URL that returns the deck as a PDF, for share links that point at a viewer page."""
    url = url.strip()
    if m := _GOOGLE_SLIDES.match(url):
        return f"https://docs.google.com/presentation/d/{m.group(1)}/export/pdf"
    if m := _GOOGLE_DRIVE.match(url):
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
    if _DROPBOX.match(url):
        if re.search(r"[?&]dl=0", url):
            return re.sub(r"([?&])dl=0", r"\1dl=1", url)
        if not re.search(r"[?&]dl=1", url):
            return url + ("&" if "?" in url else "?") + "dl=1"
    return url


def _public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


def _resolve(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise DeckError(f"Could not find the server {host}.") from e
    return [info[4][0] for info in infos]


@dataclass
class Fetched:
    data: bytes
    filename: str
    content_type: str
    final_url: str


def check_url(url: str, resolve=_resolve) -> tuple[str, str, int, str]:
    """(scheme, host, port, address to connect to) for a link that may be fetched. Raises DeckError."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as e:
        raise DeckError("That link is not a valid web address.") from e
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise DeckError("Links must start with https:// (or http://).")
    if parts.username or parts.password:
        raise DeckError("Links can't contain a user name or password.")
    default = 443 if parts.scheme == "https" else 80
    if port not in (None, default):
        raise DeckError("Links must use the standard web port.")
    host = parts.hostname
    addresses = resolve(host, default)
    if not addresses or not all(_public(a) for a in addresses):
        raise DeckError("That link points at a private network address, which is not allowed.")
    return parts.scheme, host, default, addresses[0]


def _pinned(url: str, address: str) -> str:
    """`url` with its host replaced by the checked address."""
    parts = urlsplit(url)
    host = f"[{address}]" if ":" in address else address
    return urlunsplit((parts.scheme, host, parts.path or "/", parts.query, ""))


def fetch_link(url: str, max_bytes: int, timeout: float, resolve=_resolve, transport=None) -> Fetched:
    """Download a deck from a link, checking every redirect. Raises DeckError.

    `resolve` and `transport` exist for tests.
    """
    current = download_url(url)
    deadline = time.monotonic() + timeout * 2
    # trust_env=False: connect to the checked address directly, never through a proxy that would
    # resolve the name again.
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False, transport=transport,
                      headers={"User-Agent": "StemAccess-lecture-decks/1.0"}) as client:
        for _ in range(MAX_REDIRECTS + 1):
            scheme, host, _port, address = check_url(current, resolve)
            request = client.build_request(
                "GET", _pinned(current, address), headers={"Host": host},
                extensions={"sni_hostname": host} if scheme == "https" else {},
            )
            try:
                r = client.send(request, stream=True)
            except httpx.HTTPError as e:
                raise _download_error(e) from e
            try:
                if r.is_redirect:
                    location = r.headers.get("location")
                    if not location:
                        raise DeckError("The link redirected without saying where to.")
                    current = str(httpx.URL(current).join(location))
                    continue
                if r.status_code in (401, 403):
                    raise DeckError("The link needs a sign-in. Share the deck so anyone with the link can view it.")
                if r.status_code >= 400:
                    raise DeckError(f"The link returned an error ({r.status_code}).")
                declared = r.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise DeckError(f"The deck at that link is larger than {max_bytes // (1024 * 1024)} MB.")
                chunks, size = [], 0
                for chunk in r.iter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise DeckError(f"The deck at that link is larger than {max_bytes // (1024 * 1024)} MB.")
                    if time.monotonic() > deadline:
                        raise DeckError("The link took too long to download.")
                    chunks.append(chunk)
            except httpx.HTTPError as e:
                raise _download_error(e) from e
            finally:
                r.close()
            data = b"".join(chunks)
            if data[:5] != b"%PDF-":
                if b"<html" in data[:2000].lower():
                    raise DeckError(
                        "The link returned a web page, not a PDF. Make sure the deck is shared so anyone with "
                        "the link can view it, or link to the PDF directly."
                    )
                raise DeckError("The link did not return a PDF.")
            disposition = r.headers.get("content-disposition", "")
            m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', disposition)
            name = m.group(1) if m else (urlsplit(current).path.rsplit("/", 1)[-1] or "slides.pdf")
            return Fetched(data, name[:255], r.headers.get("content-type", ""), current)
        raise DeckError("The link redirected too many times.")
