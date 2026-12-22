"""Discovery and caching for Akinator mobile game servers."""

from __future__ import annotations

import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

import httpx

from ..exceptions import AkinatorServerError, InvalidLanguageError, InvalidThemeError
from .mobile import MOBILE_HEADERS, THEME_SUBJECT

INSTANCES_URL = (
    "https://global3.akinator.com/ws/instances_v2.php"
    "?media_id=14&footprint=cd8e6509f3420878e18d75b9831b317f&mode=https"
)
DEFAULT_TTL = 3600.0


def _valid_server_url(url: str) -> bool:
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
    )


def parse_instances(xml_text: str) -> dict[tuple[str, str], list[str]]:
    root = ET.fromstring(xml_text)
    servers: dict[tuple[str, str], list[str]] = {}
    for instance in root.findall(".//INSTANCE"):
        language = (instance.findtext("LANGUAGE/LANG_ID") or "").strip().lower()
        subject = (instance.findtext("SUBJECT/SUBJ_ID") or "").strip()
        if not language or not subject:
            continue
        urls: list[str] = []
        base = (instance.findtext("URL_BASE_WS") or "").strip().rstrip("/")
        if base and _valid_server_url(base):
            urls.append(base)
        for candidate in instance.findall("CANDIDATS/URL"):
            url = (candidate.text or "").strip().rstrip("/")
            if url and url not in urls and _valid_server_url(url):
                urls.append(url)
        if urls:
            bucket = servers.setdefault((language, subject), [])
            for url in urls:
                if url not in bucket:
                    bucket.append(url)
    return servers


def _lookup(
    snapshot: dict[tuple[str, str], list[str]], language: str, theme: str
) -> list[str]:
    normalized_language = language.lower()
    subject = THEME_SUBJECT.get(theme, "1")
    key = (normalized_language, subject)
    if key in snapshot:
        return list(snapshot[key])
    if not any(lang == normalized_language for lang, _ in snapshot):
        raise InvalidLanguageError(language)
    raise InvalidThemeError(
        f'Mode "{theme}" is not available in the selected language for mobile transport'
    )


class ServerDirectory:
    def __init__(self, ttl: float = DEFAULT_TTL) -> None:
        self._ttl = ttl
        self._snapshot: dict[tuple[str, str], list[str]] | None = None
        self._snapshot_at = 0.0
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._snapshot = None
            self._snapshot_at = 0.0

    def _fresh_snapshot(self) -> dict[tuple[str, str], list[str]] | None:
        with self._lock:
            if (
                self._snapshot is not None
                and time.monotonic() - self._snapshot_at < self._ttl
            ):
                return self._snapshot
        return None

    def _store(self, snapshot: dict[tuple[str, str], list[str]]) -> None:
        with self._lock:
            self._snapshot = snapshot
            self._snapshot_at = time.monotonic()

    def resolve_sync(
        self, client: httpx.Client, language: str, theme: str
    ) -> list[str]:
        snapshot = self._fresh_snapshot()
        if snapshot is None:
            try:
                response = client.get(INSTANCES_URL, headers=MOBILE_HEADERS)
                response.raise_for_status()
                snapshot = parse_instances(response.text)
            except AkinatorServerError:
                raise
            except Exception as exc:
                raise AkinatorServerError(
                    f"Could not load the Akinator mobile server directory: {exc}"
                ) from exc
            if not snapshot:
                raise AkinatorServerError("Akinator mobile server directory is empty")
            self._store(snapshot)
        return _lookup(snapshot, language, theme)

    async def resolve_async(
        self, client: httpx.AsyncClient, language: str, theme: str
    ) -> list[str]:
        snapshot = self._fresh_snapshot()
        if snapshot is None:
            try:
                response = await client.get(INSTANCES_URL, headers=MOBILE_HEADERS)
                response.raise_for_status()
                snapshot = parse_instances(response.text)
            except AkinatorServerError:
                raise
            except Exception as exc:
                raise AkinatorServerError(
                    f"Could not load the Akinator mobile server directory: {exc}"
                ) from exc
            if not snapshot:
                raise AkinatorServerError("Akinator mobile server directory is empty")
            self._store(snapshot)
        return _lookup(snapshot, language, theme)


_DEFAULT_DIRECTORY = ServerDirectory()


def resolve_sync(client: httpx.Client, language: str, theme: str) -> list[str]:
    return _DEFAULT_DIRECTORY.resolve_sync(client, language, theme)


async def resolve_async(
    client: httpx.AsyncClient, language: str, theme: str
) -> list[str]:
    return await _DEFAULT_DIRECTORY.resolve_async(client, language, theme)


def clear_cache() -> None:
    _DEFAULT_DIRECTORY.clear()
