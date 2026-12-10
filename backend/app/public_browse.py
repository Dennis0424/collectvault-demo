"""In-memory admission for hosted public reads, before any provider access."""

from collections.abc import Callable
from hmac import compare_digest
from ipaddress import IPv6Address, IPv6Network, ip_address
from threading import Lock

from fastapi import Request

from app.errors import rate_limited

WINDOW_SECONDS = 60
DIRECT_REQUESTS = 60
WEB_REQUESTS = 300
VISITOR_REQUESTS = 45
BROWSE_KEY_HEADER = "X-CollectVault-Browse-Key"
CLIENT_IP_HEADER = "X-CollectVault-Client-IP"
READY_SECONDS = 5


class BrowseAdmission:
    def __init__(self, edge_secret: str | None, clock: Callable[[], float]):
        self.edge_key = edge_secret.encode() if edge_secret else None
        self.clock = clock
        self.lock = Lock()
        self.expires_at = 0.0
        self.direct = 0
        self.web = 0
        self.visitors: dict[str, int] = {}

    def _visitor(self, request: Request) -> str | None:
        if self.edge_key is None:
            return None
        keys = request.headers.getlist(BROWSE_KEY_HEADER)
        if len(keys) != 1 or not compare_digest(keys[0].encode(), self.edge_key):
            return None
        addresses = request.headers.getlist(CLIENT_IP_HEADER)
        if len(addresses) != 1 or len(addresses[0]) > 45 or "%" in addresses[0]:
            return None
        try:
            address = ip_address(addresses[0])
        except ValueError:
            return None
        if isinstance(address, IPv6Address):
            if address.ipv4_mapped is not None:
                return str(address.ipv4_mapped)
            return str(IPv6Network((address, 64), strict=False))
        return str(address)

    def admit(self, request: Request) -> None:
        # The shared secret vouches for the web server's chosen IP. Direct clients cannot choose a bucket.
        visitor = self._visitor(request)
        with self.lock:
            now = self.clock()
            if now >= self.expires_at:
                self.expires_at = now + WINDOW_SECONDS
                self.direct = self.web = 0
                self.visitors.clear()
            if visitor is None:
                if self.direct < DIRECT_REQUESTS:
                    self.direct += 1
                    return
            elif self.web < WEB_REQUESTS and (used := self.visitors.get(visitor, 0)) < VISITOR_REQUESTS:
                # New identities consume the same budget, so at most WEB_REQUESTS keys are stored in a window.
                self.web += 1
                self.visitors[visitor] = used + 1
                return
            raise rate_limited("Browsing is busy. Wait before retrying.", self.expires_at - now)


def admit_public_read(request: Request) -> None:
    admission = request.app.state.browse_admission
    if admission is not None:
        admission.admit(request)


class ReadinessCache:
    def __init__(self, clock: Callable[[], float]):
        self.clock = clock
        self.lock = Lock()
        self.expires_at = 0.0
        self.ready = False

    def check(self, probe: Callable[[], bool]) -> bool:
        # Pollers share the last result and never wait for an in-flight database probe.
        if not self.lock.acquire(blocking=False):
            return self.ready
        try:
            if self.clock() >= self.expires_at:
                self.ready = probe()
                self.expires_at = self.clock() + READY_SECONDS
            return self.ready
        finally:
            self.lock.release()
