"""Small HTTP helper. Adapters never open a socket during tests."""
from __future__ import annotations

import urllib.error
import urllib.request

USER_AGENT = "single-stock-investments research pipeline (contact: dag5wd@virginia.edu)"

# For sites that do not ask who is reading. A contact address belongs only where it is asked for.
PLAIN_AGENT = "Mozilla/5.0 (compatible; research reader)"


def http_get(url: str, *, timeout: int = 60, agent: str = USER_AGENT) -> tuple[int, bytes, str | None]:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": agent, "Accept": "*/*"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read(), None
    except urllib.error.HTTPError as exc:
        body = exc.read() if exc.fp else b""
        return int(exc.code), body, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, b"", str(exc)
