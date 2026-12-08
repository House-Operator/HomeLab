"""HTTPS openers for the two places that talk to the network (k3d download, GitHub API)."""

from __future__ import annotations

import urllib.request
from http.client import HTTPMessage
from typing import IO, override
from urllib.parse import urlsplit

from k3d_ci.errors import VerificationError


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects (GitHub release assets live on a CDN), but never off HTTPS."""

    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        if urlsplit(newurl).scheme != "https":
            raise VerificationError(f"refusing a non-HTTPS redirect to {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: urllib would replay the Authorization header to the new host."""

    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def download_opener() -> urllib.request.OpenerDirector:
    """For unauthenticated downloads: redirects allowed, HTTPS only."""
    return urllib.request.build_opener(_HttpsOnlyRedirects())


def api_opener() -> urllib.request.OpenerDirector:
    """For authenticated API calls: no redirects at all."""
    return urllib.request.build_opener(_NoRedirects())


def require_https(url: str) -> str:
    if urlsplit(url).scheme != "https":
        raise VerificationError(f"refusing a non-HTTPS URL: {url}")
    return url
