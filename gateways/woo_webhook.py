import hmac
import hashlib
import json
import codecs
import time
import socket
import ipaddress
from urllib.parse import urlparse, urlunparse
import requests
from requests.adapters import HTTPAdapter


def _resolve_and_validate(url):
    # Reject webhook URLs that could be used for SSRF and return the vetted
    # IP to connect to. Only public http/https hosts are allowed; raises
    # ValueError if the URL uses another scheme or resolves to a
    # private/loopback/link-local/reserved address (including cloud metadata
    # endpoints such as 169.254.169.254). Returns (host, port, ip) where ip
    # is one validated address, or None when url is empty.
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Webhook URL must use http or https")
    host = parsed.hostname
    if not host:
        raise ValueError("Webhook URL has no host")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        addrinfo = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise ValueError("Webhook URL host could not be resolved")
    if not addrinfo:
        raise ValueError("Webhook URL host could not be resolved")
    for res in addrinfo:
        ip = ipaddress.ip_address(res[4][0])
        if not ip.is_global:
            raise ValueError("Webhook URL resolves to a non-public address")
    # Every resolved address is public; pin the first one.
    return host, port, addrinfo[0][4][0]


def validate_webhook_url(url):
    # Kept for callers that only need to accept/reject a URL.
    _resolve_and_validate(url)


class _PinnedIPAdapter(HTTPAdapter):
    """Connect only to a pre-validated IP while keeping the original
    hostname for the Host header and TLS certificate check.

    The host is resolved and validated once; the connection is then pinned
    to that address, so a name that re-resolves to an internal address
    between the check and the request (DNS rebinding) cannot be reached.
    """

    def __init__(self, hostname, pinned_ip, **kwargs):
        self._hostname = hostname
        self._pinned_ip = pinned_ip
        super().__init__(**kwargs)

    def send(self, request, **kwargs):
        parsed = urlparse(request.url)
        # An IPv6 literal must be bracketed in a URL netloc; IPv4 is used
        # as-is. getaddrinfo can return an IPv6 address first on a
        # dual-stack host, so this path is reached for ordinary targets.
        pinned = self._pinned_ip
        if ":" in pinned:
            pinned = "[{}]".format(pinned)
        netloc = pinned
        if parsed.port:
            netloc = "{}:{}".format(pinned, parsed.port)
        request.headers.setdefault("Host", parsed.netloc)
        request.url = urlunparse(parsed._replace(netloc=netloc))
        if parsed.scheme == "https":
            # Connect to the IP but verify the certificate against, and send
            # SNI for, the real hostname.
            self.poolmanager.connection_pool_kw["server_hostname"] = \
                self._hostname
            self.poolmanager.connection_pool_kw["assert_hostname"] = \
                self._hostname
        return super().send(request, **kwargs)


def hook(satsale_secret, invoice, order_id):
    key = codecs.decode(satsale_secret, "hex")

    # Resolve and validate the webhook target now, and pin the connection to
    # the vetted IP for the actual request.
    host, _, pinned_ip = _resolve_and_validate(invoice["webhook"])

    # Calculate a secret that is required to send back to the woocommerce
    # gateway, proving we did not modify id, amount nor currency. Binding the
    # currency stops a payment made in a different (cheaper) currency from
    # satisfying an order priced in the store currency.
    secret_seed = "{}:{}".format(
        int(100 * float(invoice["base_value"])),
        invoice["base_currency"],
    ).encode("utf-8")
    secret = hmac.new(key, secret_seed, hashlib.sha256).hexdigest()

    # The main signature  which proves we have paid, and very recently!
    paid_time = int(time.time())
    params = {"wc-api": "wc_satsale_gateway", "time": str(paid_time), "id": order_id}
    message = (str(paid_time) + "." + json.dumps(params, separators=(",", ":"))).encode(
        "utf-8"
    )

    # Calculate the hash
    hash = hmac.new(key, message, hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-Signature": hash,
        "X-Secret": secret,
    }

    # Send the webhook response, confirming the payment with woocommerce.
    session = requests.Session()
    session.mount(
        "{}://".format(urlparse(invoice["webhook"]).scheme),
        _PinnedIPAdapter(host, pinned_ip),
    )
    response = session.get(
        invoice["webhook"], params=params, headers=headers,
        timeout=10, allow_redirects=False,
    )

    return response
