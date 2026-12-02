"""Strict normalized capability policy. No live resolver/HTTP adapter is provided.

The trusted transport boundary accepts a pinned numeric endpoint and explicit headers.
A real adapter must establish verified TLS for host, connect only to ip, enforce
deadlines and never follow redirects; the synthetic adapter is not that proof.
"""
from dataclasses import dataclass, field
import hashlib
import ipaddress
import math
from urllib.parse import urlsplit

HOST = "suno-data-uploads.s3.amazonaws.com"
MAX_MEDIA = 512 * 1024 * 1024
CHUNK = 64 * 1024
FORMATS = ("mp3", "wav")

class PolicyError(ValueError):
    pass

@dataclass(frozen=True)
class Endpoint:
    host: str
    ip: str
    target: str = field(repr=False)

def finite(value):
    # Bound numeric magnitude before conversion; bool is not an expiry.
    if type(value) not in (int, float) or not -10**12 < value < 10**12:
        raise PolicyError("invalid capability time")
    if not math.isfinite(value):
        raise PolicyError("invalid capability time")
    return value

def check_expiry(expiry, now):
    if finite(expiry) <= finite(now):
        raise PolicyError("expired capability")

def public_ip(value):
    if not isinstance(value, str) or "%" in value:
        raise PolicyError("unsafe destination address")
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        raise PolicyError("unsafe destination address") from None
    # Reject mapped/transition addresses conservatively, even when global.
    if (not ip.is_global or ip.is_multicast or ip.is_loopback or ip.is_link_local
            or ip.is_private or ip.is_reserved or ip.is_unspecified
            or (ip.version == 6 and (ip.ipv4_mapped is not None
                                     or ip.sixtofour is not None or ip.teredo is not None
                                     or ip.is_site_local))):
        raise PolicyError("unsafe destination address")
    return ip

def pin(url, resolve):
    if (not isinstance(url, str) or not 1 <= len(url) <= 8192
            or any(not 33 <= ord(c) <= 126 for c in url) or "\\" in url):
        raise PolicyError("invalid delivery URL")
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc not in (HOST, HOST + ":443")
                or parsed.hostname != HOST or parsed.port not in (None, 443)
                or parsed.username is not None or parsed.password is not None
                or "#" in url or not parsed.path.startswith("/")
                or parsed.path.startswith("//")):
            raise PolicyError("unapproved delivery destination")
    except ValueError:
        raise PolicyError("unapproved delivery destination") from None
    # Reject every unsafe answer, not merely choose a safe-looking first record.
    addresses = resolve(HOST)
    if not isinstance(addresses, (tuple, list)) or not 1 <= len(addresses) <= 32:
        raise PolicyError("invalid DNS answer")
    ips = sorted({public_ip(a) for a in addresses}, key=lambda i: (i.version, int(i)))
    return Endpoint(HOST, str(ips[0]), parsed.path + ("?" + parsed.query if parsed.query else ""))

def validate_capability(response, song, format_, now):
    """Synthetic bridge contract, not a claimed official response schema."""
    if not isinstance(response, dict) or set(response) != {
            "status", "song_id", "format", "url", "expires_at", "size", "sha256"}:
        raise PolicyError("invalid capability schema")
    if (response["status"] != "ok" or response["song_id"] != song
            or response["format"] != format_ or format_ not in FORMATS):
        raise PolicyError("capability identity or format mismatch")
    check_expiry(response["expires_at"], now)
    size = response["size"]
    if type(size) is not int or not 0 < size <= MAX_MEDIA:
        raise PolicyError("invalid capability size")
    digest = response["sha256"]
    if digest is not None and (not isinstance(digest, str) or len(digest) != 64
                               or any(c not in "0123456789abcdef" for c in digest)):
        raise PolicyError("invalid capability digest")

def transfer(response, song, format_, output, *, resolve, transport, clock):
    """One bounded complete GET through an injected, trusted pinned transport.

    No secrets are returned. No redirects, retries, range requests or credentials.
    Transport owns actual TLS/deadline enforcement; live transport is not wired.
    """
    validate_capability(response, song, format_, clock())
    endpoint = pin(response["url"], resolve)
    check_expiry(response["expires_at"], clock())
    # Explicit allowlist: never pass provider/account headers to a media host.
    headers = {"Host": HOST, "Accept-Encoding": "identity", "Connection": "close"}
    h = hashlib.sha256()
    total = 0
    with transport(endpoint, headers) as incoming:
        if str(public_ip(incoming.peer_ip)) != endpoint.ip or incoming.tls_host != HOST:
            raise PolicyError("transport peer or TLS identity mismatch")
        # All redirects are refused, even to the same host, until qualified.
        if incoming.status != 200:
            raise PolicyError("delivery response is not a complete 200 response")
        fields = {}
        for index, (key, value) in enumerate(incoming.headers):
            if (index >= 64 or not isinstance(key, str) or not isinstance(value, str)
                    or len(key) > 128 or len(value) > 8192):
                raise PolicyError("invalid response headers")
            key = key.lower()
            if key in fields:
                raise PolicyError("duplicate response header")
            fields[key] = value
        length = fields.get("content-length", "")
        if (not length.isascii() or not length.isdecimal() or len(length) > 10
                or int(length) != response["size"] or "transfer-encoding" in fields
                or "content-range" in fields
                or fields.get("content-encoding", "identity").lower() != "identity"):
            raise PolicyError("invalid response framing")
        mime = fields.get("content-type", "").split(";", 1)[0].strip().lower()
        allowed = {"mp3": {"audio/mpeg", "audio/mp3"}, "wav": {"audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"}}
        if mime not in allowed[format_] | {"application/octet-stream"}:
            raise PolicyError("unexpected media content type")
        while total < response["size"]:
            check_expiry(response["expires_at"], clock())
            amount = min(CHUNK, response["size"] - total)
            data = incoming.read(amount)
            if not isinstance(data, bytes) or not 0 < len(data) <= amount:
                raise PolicyError("truncated or oversized response")
            if output.write(data) != len(data):
                raise PolicyError("short output write")
            h.update(data)
            total += len(data)
        if incoming.read(1) != b"":
            raise PolicyError("excess response bytes")
        check_expiry(response["expires_at"], clock())
    digest = h.hexdigest()
    if response["sha256"] is not None and response["sha256"] != digest:
        raise PolicyError("delivery digest mismatch")
    return digest, total
