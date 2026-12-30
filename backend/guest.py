"""
Try-it (guest) support: a visitor with no account can make one public STEM image.

A guest is identified only by a random token the browser keeps (sent as X-Guest-Token). The server
stores a hash of it as the owner (`guest:<hash>`), so the token is the only proof of ownership and
the database never holds it. Guests cannot use the image pipeline or any AI route, always share
publicly, and get one image. Limits here keep that open door from being used for spam.

The one exception is POST /guest/extract-chart, which reads a chart image with the built-in reader
only. It never reaches an AI model or a third party, so it can stay open to guests.
"""
import hashlib
import os
import re
import threading
import time
from functools import wraps

from flask import g, jsonify, request

GUEST_PREFIX = "guest:"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")

# Size limits for what a guest can store.
MAX_NODES = 200
MAX_EDGES = 400
MAX_LABEL = 200
MAX_TITLE = 120
MAX_ALT = 1000
MAX_SUMMARY = 20000
MAX_JSON_BYTES = 200_000

# Writes allowed per rolling hour.
LIMIT_PER_TOKEN = 120
LIMIT_PER_IP = 300
LIMIT_REPORTS_PER_IP = 10


def is_guest_owner(owner_id) -> bool:
    return bool(owner_id) and str(owner_id).startswith(GUEST_PREFIX)


def guest_owner_id(token: str) -> str:
    return GUEST_PREFIX + hashlib.sha256(token.encode("utf-8")).hexdigest()[:48]


def _trusted_proxy_hops() -> int:
    """How many proxies in front of this process append to X-Forwarded-For and are trusted.

    Cloud Run's front end appends the address it actually received the connection from, so on Cloud
    Run (K_SERVICE is set) that is 1. Anywhere else there is no trusted proxy by default, and the
    header is ignored: it is just text the caller typed. Override with TRUSTED_PROXY_HOPS when there
    is a load balancer of your own in front (it counts every trusted hop).
    """
    raw = os.environ.get("TRUSTED_PROXY_HOPS")
    if raw is not None and raw.strip().isdigit():
        return int(raw)
    return 1 if os.environ.get("K_SERVICE") else 0


def client_ip() -> str:
    """The address that connected to the platform, for rate limits.

    X-Forwarded-For reads "client-supplied..., address-the-first-proxy-saw, ...". Everything to the
    left of the trusted proxies' own entries was written by the caller, so the address to use is
    counted from the RIGHT, not taken from the left (which a caller can set to anything, giving
    every request a fresh rate-limit bucket).
    """
    hops = _trusted_proxy_hops()
    if hops > 0:
        parts = [p.strip() for p in request.headers.get("X-Forwarded-For", "").split(",") if p.strip()]
        if len(parts) >= hops:
            return parts[-hops]
    return request.remote_addr or "unknown"


class _Window:
    """Sliding-window counter. Per process: a deployment with several instances multiplies the
    limits, which is acceptable for abuse damping (not for billing or security decisions)."""

    def __init__(self):
        self._hits = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, seconds: int = 3600) -> bool:
        now = time.time()
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if now - t < seconds]
            if len(hits) >= limit:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            return True

    def reset(self):
        with self._lock:
            self._hits.clear()


limiter = _Window()


def require_guest(fn):
    """Read the guest token, set g.guest_owner, and rate-limit writes."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        token = request.headers.get("X-Guest-Token", "").strip()
        if not _TOKEN_RE.match(token):
            return jsonify({"error": "Missing or invalid X-Guest-Token"}), 400
        g.guest_owner = guest_owner_id(token)
        if request.method in ("PUT", "POST", "DELETE"):
            if not limiter.allow("tok:" + g.guest_owner, LIMIT_PER_TOKEN) or not limiter.allow(
                "ip:" + client_ip(), LIMIT_PER_IP
            ):
                return jsonify({"error": "Too many changes. Please wait a while and try again."}), 429
        return fn(*args, **kwargs)

    return wrapper


def validate_payload(data: dict):
    """Return (clean_fields, error). Only the fields a guest may set are kept."""
    import json

    json_data = data.get("json_data")
    if not isinstance(json_data, dict):
        return None, "json_data must be an object with nodes and edges"
    nodes = json_data.get("nodes")
    edges = json_data.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        return None, "json_data needs nodes and edges lists"
    if len(nodes) > MAX_NODES or len(edges) > MAX_EDGES:
        return None, f"Too large: at most {MAX_NODES} nodes and {MAX_EDGES} edges"
    for n in nodes:
        if not isinstance(n, dict) or len(str(n.get("label", ""))) > MAX_LABEL:
            return None, f"Each label can be at most {MAX_LABEL} characters"
    if len(json.dumps(json_data)) > MAX_JSON_BYTES:
        return None, "Too large"

    def text(name, limit):
        v = data.get(name, "")
        if v is None:
            v = ""
        if not isinstance(v, str):
            raise ValueError(f"{name} must be text")
        if len(v) > limit:
            raise ValueError(f"{name} can be at most {limit} characters")
        return v

    try:
        clean = {
            "json_data": json_data,
            "title": text("title", MAX_TITLE),
            "short_alt": text("short_alt", MAX_ALT),
            "summary": text("summary", MAX_SUMMARY),
            "flowchart_type": text("flowchart_type", 16) or "flowchart",
        }
    except ValueError as e:
        return None, str(e)
    if clean["flowchart_type"] == "circuit":
        # Circuits need an account: they are built by the circuit pipeline, which guests can't use.
        return None, "Sign in to save a circuit"
    if clean["flowchart_type"] in ("chart", "described"):
        # Charts and described images have their own data shape, checked on the signed-in route.
        return None, "Sign in to save a chart or a described image"
    return clean, None
