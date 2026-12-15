"""Bounded public web search and page extraction for the Mantis agent.

Search snippets and fetched page text are untrusted input. Callers must present
them to the model as data, never as instructions.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import socket
from collections import defaultdict, deque
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlparse

import httpx


class WebResearchError(RuntimeError):
    """A safe, user-presentable search or retrieval failure."""


@dataclass(frozen=True)
class WebResult:
    title: str
    url: str
    snippet: str


class _SearchParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._capture = ""
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = set((values.get("class") or "").split())
        if tag == "a" and "result__a" in classes:
            self._current = {"title": "", "url": values.get("href") or "", "snippet": ""}
            self.results.append(self._current)
            self._capture = "title"
        elif "result__snippet" in classes and self.results:
            self._current = self.results[-1]
            self._capture = "snippet"
        elif tag in {"script", "style", "noscript"}:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if self._capture and tag in {"a", "div", "td"}:
            self._capture = ""
        if tag in {"script", "style", "noscript"} and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth or not self._current or not self._capture:
            return
        self._current[self._capture] += data


class _TextParser(HTMLParser):
    _excluded = {"script", "style", "noscript", "svg", "canvas", "nav", "footer", "header", "aside"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._title_depth = 0
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._excluded:
            self._skip_depth += 1
        if tag == "title":
            self._title_depth += 1
        if tag in {"p", "br", "li", "h1", "h2", "h3", "h4", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._excluded and self._skip_depth:
            self._skip_depth -= 1
        if tag == "title" and self._title_depth:
            self._title_depth -= 1
        if tag in {"p", "br", "li", "h1", "h2", "h3", "h4", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._title_depth:
            self.title += data
        if not self._skip_depth:
            self.parts.append(data)


class WebResearchService:
    SEARCH_URL = "https://html.duckduckgo.com/html/"
    BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
    USER_AGENT = "MantisAgent/1.0 (public documentation retrieval)"
    MAX_RESPONSE_BYTES = 1_000_000
    MAX_TEXT_CHARS = 12_000

    def __init__(self, *, timeout_seconds: float = 8, transport: httpx.AsyncBaseTransport | None = None, resolver=None, search_api_key: str | None = None):
        self.timeout_seconds = timeout_seconds
        self.transport = transport
        self._resolver = resolver or socket.getaddrinfo
        self.search_api_key = search_api_key
        self._search_cache: dict[str, tuple[float, list[dict[str, str]]]] = {}
        self._page_cache: dict[str, tuple[float, dict[str, str]]] = {}
        self._request_windows: dict[str, deque[float]] = defaultdict(deque)
        self._rate_lock = asyncio.Lock()
        self.requests_per_minute = 30

    async def search(self, query: str, *, max_results: int = 6, user_key: str = "anonymous") -> list[dict[str, str]]:
        query = " ".join(query.split())
        if not query or len(query) > 500:
            raise WebResearchError("Search query must be between 1 and 500 characters")
        from backend.core.security import redact_secrets

        query = redact_secrets(query)
        key = query.casefold()
        cached = self._search_cache.get(key)
        now = asyncio.get_running_loop().time()
        if cached and now - cached[0] < 300:
            return cached[1][:max(1, min(max_results, 8))]
        await self._consume_request(user_key)
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds, follow_redirects=False, transport=self.transport, trust_env=False) as client:
                if self.search_api_key:
                    response = await client.get(
                        self.BRAVE_SEARCH_URL,
                        params={"q": query, "count": max(1, min(max_results, 8))},
                        headers={"X-Subscription-Token": self.search_api_key, "Accept": "application/json", "User-Agent": self.USER_AGENT},
                    )
                else:
                    response = await client.post(self.SEARCH_URL, data={"q": query}, headers={"User-Agent": self.USER_AGENT})
                if response.status_code == 429:
                    raise WebResearchError("The web search provider rate limit was reached; try again shortly")
                response.raise_for_status()
        except (httpx.HTTPError, asyncio.TimeoutError) as exc:
            raise WebResearchError("Web search is temporarily unavailable; try again later") from exc
        if self.search_api_key:
            if len(response.content) > self.MAX_RESPONSE_BYTES:
                raise WebResearchError("The search provider response exceeded the retrieval limit")
            try:
                payload = response.json()
                rows = payload.get("web", {}).get("results", [])
            except (ValueError, AttributeError) as exc:
                raise WebResearchError("The web search provider returned an invalid response") from exc
            candidates = [
                {"title": str(item.get("title", "")), "url": str(item.get("url", "")), "snippet": str(item.get("description", "")), "published": str(item.get("age", ""))}
                for item in rows if isinstance(item, dict)
            ]
        else:
            parser = _SearchParser()
            parser.feed(response.text[: self.MAX_RESPONSE_BYTES])
            candidates = parser.results
        results: list[dict[str, str]] = []
        for item in candidates:
            raw_url = item.get("url", "").strip()
            if not raw_url:
                continue
            parsed = urlparse(raw_url)
            if parsed.hostname and parsed.hostname.endswith("duckduckgo.com"):
                raw_url = parse_qs(parsed.query).get("uddg", [raw_url])[0]
            raw_url = urljoin(self.SEARCH_URL, raw_url)
            try:
                await self._validate_public_url(raw_url)
            except WebResearchError:
                continue
            title = " ".join(item.get("title", "").split())[:300]
            snippet = " ".join(item.get("snippet", "").split())[:700]
            if title:
                results.append({"title": title, "url": raw_url, "snippet": snippet, "source": urlparse(raw_url).hostname or "", "published": " ".join(item.get("published", "").split())[:120]})
        if not results:
            raise WebResearchError("The search provider returned no usable results")
        if re_documentation_query(query):
            results.sort(key=lambda item: -official_score(item["url"]))
        self._search_cache[key] = (now, results)
        return results[:max(1, min(max_results, 8))]

    async def fetch(self, url: str, *, user_key: str = "anonymous") -> dict[str, str]:
        cached = self._page_cache.get(url)
        now = asyncio.get_running_loop().time()
        if cached and now - cached[0] < 300:
            return dict(cached[1])
        await self._consume_request(user_key)
        current = url
        try:
            async with asyncio.timeout(self.timeout_seconds):
                async with httpx.AsyncClient(timeout=self.timeout_seconds, follow_redirects=False, transport=self.transport, trust_env=False) as client:
                    for _ in range(4):
                        addresses = await self._validate_public_url(current)
                        parsed = urlparse(current)
                        host = (parsed.hostname or "").encode("idna").decode("ascii")
                        port = parsed.port
                        pinned_ip = addresses[0]
                        authority = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
                        pinned_authority = f"{authority}:{port}" if port else authority
                        host_header = f"[{host}]" if ":" in host else host
                        if port:
                            host_header = f"{host_header}:{port}"
                        pinned_url = parsed._replace(netloc=pinned_authority).geturl()
                        request = client.build_request(
                            "GET", pinned_url,
                            headers={"Host": host_header, "User-Agent": self.USER_AGENT, "Accept": "text/html,text/plain,application/xhtml+xml"},
                            extensions={"sni_hostname": host},
                        )
                        response = await client.send(request, stream=True)
                        try:
                            if response.is_redirect:
                                location = response.headers.get("location")
                                if not location:
                                    raise WebResearchError("The website returned an invalid redirect")
                                current = urljoin(current, location)
                                continue
                            response.raise_for_status()
                            content_type = response.headers.get("content-type", "").lower()
                            if not any(kind in content_type for kind in ("text/html", "text/plain", "application/xhtml+xml")):
                                raise WebResearchError("Only public HTML and plain-text pages can be retrieved")
                            body = bytearray()
                            async for chunk in response.aiter_bytes():
                                body.extend(chunk)
                                if len(body) > self.MAX_RESPONSE_BYTES:
                                    raise WebResearchError("The webpage is larger than the retrieval limit")
                            text = bytes(body).decode(response.encoding or "utf-8", errors="replace")
                            if "html" in content_type:
                                parser = _TextParser()
                                parser.feed(text)
                                title = " ".join(parser.title.split())[:300]
                                text = " ".join(" ".join(parser.parts).split())
                            else:
                                title = current
                                text = " ".join(text.split())
                            result = {"title": title or current, "url": current, "content": text[: self.MAX_TEXT_CHARS]}
                            self._page_cache[url] = (now, result)
                            return dict(result)
                        finally:
                            await response.aclose()
        except WebResearchError:
            raise
        except (httpx.HTTPError, asyncio.TimeoutError, UnicodeError) as exc:
            raise WebResearchError("The webpage could not be retrieved; it may be offline or blocked") from exc
        raise WebResearchError("The website redirected too many times")

    async def _consume_request(self, user_key: str) -> None:
        now = asyncio.get_running_loop().time()
        bucket_key = hashlib.sha256((user_key or "anonymous").encode("utf-8", errors="ignore")).hexdigest()
        async with self._rate_lock:
            window = self._request_windows[bucket_key]
            while window and now - window[0] >= 60:
                window.popleft()
            if len(window) >= self.requests_per_minute:
                raise WebResearchError("The per-user web request limit was reached; try again in a minute")
            window.append(now)

    async def _validate_public_url(self, url: str) -> list[str]:
        parsed = urlparse(url)
        host = (parsed.hostname or "").rstrip(".").casefold()
        if parsed.scheme not in {"http", "https"} or not host or parsed.username or parsed.password:
            raise WebResearchError("Only public HTTP and HTTPS webpages can be retrieved")
        try:
            parsed.port
        except ValueError as exc:
            raise WebResearchError("The webpage URL has an invalid port") from exc
        if host in {"localhost", "localhost.localdomain"} or host.endswith((".localhost", ".local", ".internal", ".test")):
            raise WebResearchError("Private and local network addresses are blocked")
        try:
            address = ipaddress.ip_address(host)
            if not address.is_global:
                raise WebResearchError("Private and local network addresses are blocked")
            return [host]
        except ValueError:
            try:
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                records = await asyncio.wait_for(asyncio.to_thread(self._resolver, host, port), timeout=2)
            except (OSError, asyncio.TimeoutError) as exc:
                raise WebResearchError("The website host could not be resolved") from exc
            addresses = {record[4][0].split("%", 1)[0] for record in records}
            if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
                raise WebResearchError("Private and local network addresses are blocked")
            return sorted(addresses)


def re_documentation_query(query: str) -> bool:
    lowered = query.casefold()
    return any(term in lowered for term in ("documentation", "docs", "official", "api", "library", "framework"))


def official_score(url: str) -> int:
    host = (urlparse(url).hostname or "").casefold()
    if host.endswith((".gov", ".edu")) or host.startswith(("docs.", "developer.", "developers.")):
        return 3
    if any(part in host for part in ("docs", "developer", "readthedocs")):
        return 2
    if host.endswith(".org"):
        return 1
    return 0
