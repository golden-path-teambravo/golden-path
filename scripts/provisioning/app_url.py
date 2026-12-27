"""Check that a web service's public URL works from outside the cluster (TEAMBRAVO-121).

Used by scripts/provisioning/record_verification.py after the in-cluster deploy
check has passed. It needs no cluster access: it only resolves the host name
and makes one HTTPS request to the service's health path, the same way a
developer's browser would.

check(host) returns None when the URL works, otherwise the first thing that is
not ready yet:

  "dns"          the host name does not resolve (ExternalDNS has not created
                 the record, or it has not reached public resolvers yet)
  "certificate"  HTTPS fails certificate verification (cert-manager has not
                 issued the certificate yet, or the issuer is not active)
  "routing"      the request reaches the load balancer but does not return a
                 healthy answer (Traefik has no route, or the app is not
                 serving /healthz)
"""

import socket
import ssl
import urllib.error
import urllib.request

HEALTH_PATH = "/healthz"
TIMEOUT_SECONDS = 10


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Treat a redirect as an unhealthy answer instead of following it elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _default_fetch(url):
    """GET url over verified HTTPS without following redirects; return the status code."""

    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _NoRedirect,
    )
    request = urllib.request.Request(url, headers={"User-Agent": "linkly-app-url-check"})
    with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
        return response.status


def check(host, resolve=socket.getaddrinfo, fetch=_default_fetch):
    """Return None if https://<host>/healthz works, else "dns", "certificate" or "routing"."""

    try:
        resolve(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return "dns"

    try:
        status = fetch(f"https://{host}{HEALTH_PATH}")
    except ssl.SSLError:
        return "certificate"
    except urllib.error.HTTPError:
        # Any HTTP error status, including a redirect we refused to follow.
        return "routing"
    except urllib.error.URLError as error:
        return "certificate" if isinstance(error.reason, ssl.SSLError) else "routing"
    except OSError:
        return "routing"

    return None if 200 <= status < 300 else "routing"
