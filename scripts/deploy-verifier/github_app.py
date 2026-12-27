"""GitHub App access for the in-cluster deploy verifier (TEAMBRAVO-116, 117).

Standard library only: the runner image has no extra Python packages besides
PyYAML. The App's private key is read from the mounted Secret file, used to
sign a short-lived JWT (RS256), and exchanged for an installation token limited
to one repository and to exactly the permissions asked for. Neither the key nor
a token is ever printed, logged or written to disk by this module.
"""

import base64
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
# DER DigestInfo prefix for SHA-256 (RFC 8017, section 9.2, note 1).
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
RSA_OID = bytes.fromhex("2a864886f70d010101")  # 1.2.840.113549.1.1.1 rsaEncryption


class GitHubError(Exception):
    """A GitHub request failed. The message never contains a credential."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


# --- RSA private key (PKCS#1 or PKCS#8 PEM) -----------------------------------
def _der(data, pos):
    """One DER element at pos: (tag, content start, content end)."""
    if pos + 2 > len(data):
        raise ValueError("truncated key")
    tag, length = data[pos], data[pos + 1]
    pos += 2
    if length & 0x80:
        count = length & 0x7F
        if count == 0 or count > 4 or pos + count > len(data):
            raise ValueError("bad key length")
        length = int.from_bytes(data[pos:pos + count], "big")
        pos += count
    if pos + length > len(data):
        raise ValueError("truncated key")
    return tag, pos, pos + length


def _children(data, start, end):
    """The DER elements between start and end: [(tag, content start, content end)]."""
    items, p = [], start
    while p < end:
        tag, s, e = _der(data, p)
        items.append((tag, s, e))
        p = e
    if p != end:
        raise ValueError("trailing bytes in key")
    return items


def _sequence(data, start, end):
    """The elements of the single DER sequence that spans data[start:end]."""
    tag, s, e = _der(data, start)
    if tag != 0x30 or e != end:
        raise ValueError("expected one DER sequence")
    return _children(data, s, e)


def load_private_key(pem):
    """(n, d) of an RSA private key in PKCS#1 or PKCS#8 PEM form."""
    lines = [ln.strip() for ln in pem.strip().splitlines()]
    if not lines or lines[0] not in ("-----BEGIN RSA PRIVATE KEY-----", "-----BEGIN PRIVATE KEY-----"):
        raise ValueError("not an RSA private key in PEM form")
    end = "-----END " + lines[0][len("-----BEGIN "):]
    if end not in lines:
        raise ValueError("PEM end marker missing")
    der = base64.b64decode("".join(lines[1:lines.index(end)]), validate=True)
    items = _sequence(der, 0, len(der))
    if lines[0] == "-----BEGIN PRIVATE KEY-----":  # PKCS#8: version, AlgorithmIdentifier, OCTET STRING(PKCS#1)
        if len(items) < 3 or [t for t, _, _ in items[:3]] != [0x02, 0x30, 0x04]:
            raise ValueError("unexpected PKCS#8 structure")
        algorithm = _children(der, items[1][1], items[1][2])
        if not algorithm or algorithm[0][0] != 0x06 or der[algorithm[0][1]:algorithm[0][2]] != RSA_OID:
            raise ValueError("PKCS#8 key is not RSA")
        der = der[items[2][1]:items[2][2]]
        items = _sequence(der, 0, len(der))
    if len(items) < 9 or any(t != 0x02 for t, _, _ in items[:9]):
        raise ValueError("unexpected PKCS#1 structure")
    ints = [int.from_bytes(der[s:e], "big") for _, s, e in items[:9]]
    if ints[0] != 0:
        raise ValueError("unsupported RSA key version")
    n, d = ints[1], ints[3]
    if n.bit_length() < 2048:
        raise ValueError("RSA key is shorter than 2048 bits")
    return n, d


def rs256(key, message):
    """RSASSA-PKCS1-v1_5 signature with SHA-256 (RFC 8017)."""
    n, d = key
    k = (n.bit_length() + 7) // 8
    t = SHA256_PREFIX + hashlib.sha256(message).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_jwt(app_id, key, now=None):
    """A JWT for the App, valid for at most 9 minutes (GitHub allows 10)."""
    now = int(time.time() if now is None else now)
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(app_id)},
                                 separators=(",", ":")).encode())
    signing_input = f"{header}.{payload}".encode()
    return f"{header}.{payload}.{_b64url(rs256(key, signing_input))}"


# --- REST API -------------------------------------------------------------------
class Client:
    """A small GitHub REST client. The token is held only in memory."""

    def __init__(self, token=None, api=API, scheme="token", timeout=30):
        self._auth = f"{scheme} {token}" if token else None
        self.api = api.rstrip("/")
        self.timeout = timeout

    def request(self, method, path, body=None, params=None):
        url = self.api + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "linkly-deploy-verifier", **({"Content-Type": "application/json"} if data else {}),
            **({"Authorization": self._auth} if self._auth else {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            try:
                message = json.loads(e.read() or b"{}").get("message", "")
            except ValueError:
                message = ""
            raise GitHubError(f"GitHub {method} {path} returned {e.code}: {str(message)[:200]}", e.code) from None
        except (urllib.error.URLError, OSError) as e:
            raise GitHubError(f"GitHub {method} {path} failed: {e}") from None
        return json.loads(raw) if raw else None

    def paginate(self, path, key=None, params=None, limit=10):
        """Every item of a list endpoint (100 per page, at most `limit` pages)."""
        items = []
        for page in range(1, limit + 1):
            data = self.request("GET", path, params={**(params or {}), "per_page": 100, "page": page})
            batch = data[key] if key else data
            items += batch
            if len(batch) < 100:
                return items
        raise GitHubError(f"GitHub {path} has more than {limit * 100} items")


def installation_token(app_id, key, repository, permissions, api=API, now=None):
    """A token for one repository ("owner/name") with exactly `permissions`."""
    owner, name = repository.split("/", 1)
    app = Client(app_jwt(app_id, key, now), api=api, scheme="Bearer")
    installation = app.request("GET", f"/repos/{owner}/{name}/installation")
    if str(installation.get("app_id")) != str(app_id):
        raise GitHubError(f"the installation on {repository} belongs to another App")
    granted = app.request("POST", f"/app/installations/{installation['id']}/access_tokens",
                          body={"repositories": [name], "permissions": permissions})
    # GitHub silently drops permissions the App lacks: insist on exactly what was asked
    # (metadata read is implied by every token and is the only extra allowed).
    got = dict(granted.get("permissions") or {})
    if got.get("metadata") == "read" and "metadata" not in permissions:
        del got["metadata"]
    if got != permissions:
        raise GitHubError(f"token for {repository} has permissions {granted.get('permissions')}, "
                          f"expected {permissions}: check the App's permissions")
    repos = [r.get("full_name") for r in granted.get("repositories") or []]
    if repos != [repository]:
        raise GitHubError(f"token covers {repos}, expected only {repository}")
    return granted["token"]
