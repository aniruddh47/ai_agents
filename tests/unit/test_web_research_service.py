import asyncio

import httpx
import pytest

from backend.services.web_research_service import WebResearchError, WebResearchService


def public_resolver(_host, _port, **_kwargs):
    return [(None, None, None, None, ("1.1.1.1", 443))]


def run(coro):
    return asyncio.run(coro)


def test_brave_search_api_parses_results_and_keeps_source_metadata():
    seen = {}

    async def handler(request):
        seen["url"] = str(request.url)
        seen["token"] = request.headers.get("X-Subscription-Token")
        return httpx.Response(200, json={"web": {"results": [
            {"title": "Blog post", "url": "https://example.com/asyncio", "description": "Commentary", "age": "2 years ago"},
            {"title": "Python docs", "url": "https://docs.python.org/3/library/asyncio.html", "description": "Official reference", "age": "Updated recently"},
        ]}})

    service = WebResearchService(
        search_api_key="server-only-test-key",
        resolver=public_resolver,
        transport=httpx.MockTransport(handler),
    )
    results = run(service.search("Python asyncio documentation"))

    assert "q=Python%20asyncio%20documentation" in seen["url"]
    assert seen["token"] == "server-only-test-key"
    assert results[0] == {
        "title": "Python docs",
        "url": "https://docs.python.org/3/library/asyncio.html",
        "snippet": "Official reference",
        "source": "docs.python.org",
        "published": "Updated recently",
    }
    assert results[1]["published"] == "2 years ago"


def test_search_rate_limit_is_reported_without_exposing_provider_details():
    async def handler(_request):
        return httpx.Response(429, text="secret provider payload")

    service = WebResearchService(search_api_key="hidden", transport=httpx.MockTransport(handler))
    with pytest.raises(WebResearchError, match="rate limit"):
        run(service.search("React docs"))


def test_documentation_reader_extracts_html_and_rejects_private_redirects():
    seen = {}

    async def handler(request):
        seen["host"] = request.url.host
        seen["host_header"] = request.headers.get("host")
        seen["sni"] = request.extensions.get("sni_hostname")
        if request.url.path == "/docs":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="<html><head><title>API Guide</title></head><body><nav>Menu</nav><main><h1>Usage</h1><p>Use the API safely.</p><script>ignore()</script></main><footer>Footer</footer></body></html>",
            )
        return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})

    service = WebResearchService(resolver=public_resolver, transport=httpx.MockTransport(handler))
    document = run(service.fetch("https://docs.example.com/docs"))
    assert seen == {"host": "1.1.1.1", "host_header": "docs.example.com", "sni": "docs.example.com"}
    assert document["title"] == "API Guide"
    assert "Use the API safely." in document["content"]
    assert "Menu" not in document["content"] and "Footer" not in document["content"]
    with pytest.raises(WebResearchError, match="Private and local"):
        run(service.fetch("https://docs.example.com/redirect"))


def test_documentation_reader_rejects_unsupported_content_and_local_urls():
    async def handler(_request):
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"pdf")

    service = WebResearchService(resolver=public_resolver, transport=httpx.MockTransport(handler))
    with pytest.raises(WebResearchError, match="Only public HTML"):
        run(service.fetch("https://docs.example.com/file.pdf"))
    with pytest.raises(WebResearchError, match="Private and local"):
        run(service.fetch("http://localhost/secret"))


def test_search_results_are_isolated_per_service_instance():
    calls = {"count": 0}

    async def handler(_request):
        calls["count"] += 1
        return httpx.Response(200, json={"web": {"results": [{"title": "Docs", "url": "https://docs.example.com/", "description": "Reference"}]}})

    transport = httpx.MockTransport(handler)
    first = WebResearchService(search_api_key="key", resolver=public_resolver, transport=transport)
    second = WebResearchService(search_api_key="key", resolver=public_resolver, transport=transport)
    run(first.search("SQL documentation"))
    run(first.search("SQL documentation"))
    run(second.search("SQL documentation"))
    assert calls["count"] == 2


def test_keyless_search_fallback_and_per_user_limits():
    calls = {"count": 0}

    async def handler(request):
        calls["count"] += 1
        assert request.method == "POST"
        assert request.url.host == "html.duckduckgo.com"
        return httpx.Response(200, text='''<a class="result__a" href="https://developer.mozilla.org/en-US/docs/Web/JavaScript">JavaScript docs</a><div class="result__snippet">Reference guide</div>''')

    service = WebResearchService(resolver=public_resolver, transport=httpx.MockTransport(handler))
    service.requests_per_minute = 1
    first = run(service.search("JavaScript docs", user_key="profile-a"))
    assert first[0]["source"] == "developer.mozilla.org"
    with pytest.raises(WebResearchError, match="per-user"):
        run(service.search("JavaScript API", user_key="profile-a"))
    second = run(service.search("JavaScript API", user_key="profile-b"))
    assert second and calls["count"] == 2


def test_documentation_timeouts_and_http_errors_are_handled():
    async def timeout_handler(_request):
        await asyncio.sleep(0.05)
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="too late")

    timeout_service = WebResearchService(timeout_seconds=0.005, resolver=public_resolver, transport=httpx.MockTransport(timeout_handler))
    with pytest.raises(WebResearchError, match="could not be retrieved"):
        run(timeout_service.fetch("https://docs.example.com/slow"))

    async def error_handler(_request):
        return httpx.Response(503)

    error_service = WebResearchService(resolver=public_resolver, transport=httpx.MockTransport(error_handler))
    with pytest.raises(WebResearchError, match="could not be retrieved"):
        run(error_service.fetch("https://docs.example.com/offline"))


def test_documentation_response_size_is_bounded():
    async def handler(_request):
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"0123456789abcdef")

    service = WebResearchService(resolver=public_resolver, transport=httpx.MockTransport(handler))
    service.MAX_RESPONSE_BYTES = 8
    with pytest.raises(WebResearchError, match="retrieval limit"):
        run(service.fetch("https://docs.example.com/large"))
