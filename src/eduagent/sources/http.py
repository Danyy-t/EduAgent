from pathlib import Path
from urllib.parse import urlparse, unquote
import hashlib, ipaddress, socket
import httpx
from eduagent.models import SourceFile
from .base import SourceAdapter

class HttpSourceAdapter(SourceAdapter):
    """Downloads direct HTTP(S) files with host allow-list and byte limit."""
    def __init__(self, urls: list[str], *, max_bytes: int = 100_000_000,
                 allowed_hosts: list[str] | None = None, timeout: float = 30):
        self.urls, self.max_bytes = urls, max_bytes
        self.allowed_hosts = {h.lower() for h in (allowed_hosts or [])}
        self.timeout = timeout

    def discover(self):
        for url in self.urls:
            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError(f"Only direct HTTP/HTTPS URLs are supported: {url!r}")
            if parsed.username or parsed.password:
                raise ValueError("Credentials embedded in URLs are not allowed")
            self._check_public_host(parsed.hostname)
            if self.allowed_hosts and parsed.hostname.lower() not in self.allowed_hosts:
                raise ValueError(f"Host is not allowed: {parsed.hostname}")
            name = Path(unquote(parsed.path)).name or "download"
            yield SourceFile(source_id=hashlib.sha256(url.encode()).hexdigest()[:20], uri=url,
                filename=name, media_type="application/octet-stream", size_bytes=0,
                sha256="0" * 64, origin={"adapter": "http", "host": parsed.hostname})

    def fetch(self, item: SourceFile, destination: Path) -> Path:
        parsed = urlparse(item.uri)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password
                or (self.allowed_hosts and parsed.hostname.lower() not in self.allowed_hosts)):
            raise ValueError("URL rejected by scheme/host policy")
        self._check_public_host(parsed.hostname)
        destination.mkdir(parents=True, exist_ok=True)
        target = (destination / Path(item.filename).name).resolve()
        if destination.resolve() not in target.parents:
            raise ValueError("Unsafe destination filename")
        total = 0
        with httpx.stream("GET", item.uri, follow_redirects=False, timeout=self.timeout) as response:
            response.raise_for_status()
            with target.open("wb") as out:
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > self.max_bytes:
                        out.close()
                        target.unlink(missing_ok=True)
                        raise ValueError("Download exceeds configured byte limit")
                    out.write(chunk)
        return target

    @staticmethod
    def _check_public_host(host: str) -> None:
        """Reject loopback/private/link-local/multicast destinations (basic SSRF defense)."""
        try:
            addresses = {ipaddress.ip_address(host.split("%", 1)[0])}
        except ValueError:
            try:
                addresses = {ipaddress.ip_address(item[4][0].split("%", 1)[0])
                             for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
            except OSError as exc:
                raise ValueError(f"Unable to resolve download host: {host}") from exc
        if not addresses or any(not address.is_global for address in addresses):
            raise ValueError(f"Non-public download host is not allowed: {host}")
