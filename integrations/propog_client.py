"""Reads project records from the propOG website, for
POST /property-detail-propog (routes/campaign.py).

Two public routes on the site, nothing else:

  GET {site}/sitemaps/projects.xml       every project buyers can see,
                                         as /project/<slug> links
  GET {site}/api/projects?slugs=<slug>   that project's full record (the
                                         compare page's route), a list

Why these and not propOG's API: the API has no public address. nginx
sends only the website and its /api/* routes to the internet
(propog-prototypes infra/nginx/propog.conf, DEVOPS.md "The API is never
public"), and this service runs on a different machine.

Why these and not the project PAGE: the page is what buyers open, and
page visits are tracked. These two are server-to-server reads: neither
renders a page nor sends an analytics event, so a lead tapping "View
Details" is never counted as a visit.

No business logic here, same as integrations/indihomes_client.py: HTTP
calls only, so services/ can be tested against a fake.
"""
import re
import time

import httpx

from config import get_settings
from utils.logger import get_logger
from utils.retry import with_retry

logger = get_logger("propog_client")

_SLUG_IN_LOC = re.compile(r"<loc>\s*[^<]*?/project/([a-z0-9][a-z0-9-]*)\s*</loc>", re.I)
# The sitemap is refreshed hourly on the site; 10 minutes here keeps a
# new project reachable soon after it appears without fetching the
# whole list on every tap.
_SLUGS_TTL_SECONDS = 600


def parse_project_slugs(xml: str) -> list[str]:
    """Slugs from the projects sitemap, in its order, without repeats."""
    seen: set[str] = set()
    out: list[str] = []
    for slug in _SLUG_IN_LOC.findall(xml or ""):
        slug = slug.lower()
        if slug not in seen:
            seen.add(slug)
            out.append(slug)
    return out


class PropogClient:
    def __init__(self, base_url: str | None = None, transport: httpx.AsyncBaseTransport | None = None):
        settings = get_settings()
        self.base_url = (base_url or settings.propog_site_url).rstrip("/")
        self._timeout = settings.propog_timeout_seconds
        self._transport = transport
        self._slugs: list[str] = []
        self._slugs_at = 0.0

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url, timeout=self._timeout, transport=self._transport,
            # Same note as wati_client: a default library user agent can be
            # blocked by a WAF before it reaches the site.
            headers={"User-Agent": "Mozilla/5.0 (compatible; propOG-WhatsApp/1.0)",
                     "Accept": "application/json, application/xml"},
        )

    @with_retry(attempts=2)
    async def _fetch_slugs(self) -> list[str]:
        async with self._client() as client:
            resp = await client.get("/sitemaps/projects.xml")
            resp.raise_for_status()
            return parse_project_slugs(resp.text)

    async def list_project_slugs(self) -> list[str]:
        """Cached for _SLUGS_TTL_SECONDS. An empty answer is not cached,
        so a site that was briefly down is asked again on the next tap."""
        if self._slugs and time.monotonic() - self._slugs_at < _SLUGS_TTL_SECONDS:
            return self._slugs
        slugs = await self._fetch_slugs()
        if slugs:
            self._slugs, self._slugs_at = slugs, time.monotonic()
        return slugs

    @with_retry(attempts=2)
    async def fetch_project(self, slug: str) -> dict | None:
        """The full record, or None when the site does not show this slug
        (unknown, hidden, below the price floor: the route leaves it out)."""
        async with self._client() as client:
            resp = await client.get("/api/projects", params={"slugs": slug})
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            data = resp.json()
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("slug") == slug:
                    return item
            return data[0] if data and isinstance(data[0], dict) else None
        return None

    def absolute(self, src: str | None) -> str:
        """Media paths come back site-relative ("/media/..."); WATI needs a full URL."""
        if not src:
            return ""
        if src.startswith(("http://", "https://")):
            return src
        return f"{self.base_url}/{src.lstrip('/')}"


_client_singleton: PropogClient | None = None


def get_propog_client() -> PropogClient:
    global _client_singleton
    if _client_singleton is None:
        _client_singleton = PropogClient()
    return _client_singleton
