"""Automatic content-hash cache-busting for first-party dashboard JS/CSS assets.

Nginx serves ``*.js`` and ``*.css`` with ``Cache-Control: public, max-age=86400, immutable``.
If ``dashboard/index.html`` references ``/sl-staff.js?v=1`` and ``sl-staff.js`` is
edited without manually bumping ``?v=1``, staff browsers keep running the stale
script for up to 24 hours.

This module stamps every root-relative first-party ``<script src="/...js">`` and
``<link href="/...css">`` in ``index.html`` with ``?v=<10-char-sha256>`` computed
from the file on disk. External URLs (``http://``, ``https://``, ``//``) and
non-existent paths are left untouched.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Dict, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Match <script ... src="/local.js..."> and <link ... href="/local.css...">
_ASSET_ATTR_RE = re.compile(
    r"""(?P<prefix><(?:script|link)\b[^>]*?\b(?:src|href)\s*=\s*)(?P<quote>["'])(?P<url>/[^"'<>]+?)(?P=quote)""",
    re.IGNORECASE,
)

# Cache: index_path_str -> (mtime_ns, size, raw_html)
_RAW_HTML_CACHE: Dict[str, Tuple[int, int, str]] = {}
# Cache: (asset_path_str, mtime_ns, size) -> 10-char sha256 hex digest
_HASH_CACHE: Dict[str, Tuple[int, int, str]] = {}


def hash_asset_file(asset_path: Path) -> str:
    """Return a 10-char SHA-256 hex digest for an asset file, cached by (mtime_ns, size)."""
    try:
        st = asset_path.stat()
    except OSError:
        return ""
    if not asset_path.is_file():
        return ""
    key = str(asset_path)
    cached = _HASH_CACHE.get(key)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    digest = hashlib.sha256(asset_path.read_bytes()).hexdigest()[:10]
    _HASH_CACHE[key] = (st.st_mtime_ns, st.st_size, digest)
    return digest


def _stamp_url(raw_url: str, asset_dir: Path) -> str:
    """Append or replace ``v=<sha256[:10]>`` for existing first-party .js/.css files."""
    if raw_url.startswith("//"):
        return raw_url
    parts = urlsplit(raw_url)
    path_str = parts.path or ""
    lower = path_str.lower()
    if not (lower.endswith(".js") or lower.endswith(".css")):
        return raw_url

    rel = path_str.lstrip("/")
    if not rel or ".." in Path(rel).parts:
        return raw_url

    resolved_root = asset_dir.resolve()
    candidate = (resolved_root / rel).resolve()
    try:
        candidate.relative_to(resolved_root)
    except ValueError:
        return raw_url

    digest = hash_asset_file(candidate)
    if not digest:
        return raw_url

    q_items = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "v"]
    q_items.append(("v", digest))
    new_query = urlencode(q_items)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))


def stamp_html_assets(html: str, asset_dir: Path) -> str:
    """Rewrite all local first-party JS/CSS asset URLs in HTML to content-hashed ``?v=``."""
    def _repl(match: re.Match[str]) -> str:
        url = match.group("url")
        stamped = _stamp_url(url, asset_dir)
        quote = match.group("quote")
        return f"{match.group('prefix')}{quote}{stamped}{quote}"

    return _ASSET_ATTR_RE.sub(_repl, html)


def render_stamped_index(dashboard_dir: Path, filename: str = "index.html") -> str:
    """Read and stamp ``dashboard/index.html`` with lightweight mtime-keyed caching.

    Caches raw HTML by ``(mtime_ns, size)`` to avoid re-reading ~350KB on every
    request, while re-checking mtime-cached local asset hashes so edits to either
    HTML or any JS/CSS file take effect immediately without restarting.
    """
    index_path = Path(dashboard_dir) / filename
    st = index_path.stat()
    key = str(index_path)
    cached = _RAW_HTML_CACHE.get(key)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        raw_html = cached[2]
    else:
        raw_html = index_path.read_text(encoding="utf-8")
        _RAW_HTML_CACHE[key] = (st.st_mtime_ns, st.st_size, raw_html)
    return stamp_html_assets(raw_html, Path(dashboard_dir))
