"""Pluggable provider registry. Register new blog sites here."""
from __future__ import annotations

from typing import Type

from ..http_client import HttpClient
from .base import BaseBlogProvider
from .bokuao import BokuaoProvider
from .hinatazaka import HinatazakaProvider
from .nogizaka import NogizakaProvider
from .sakurazaka import SakurazakaProvider

PROVIDER_CLASSES: dict[str, Type[BaseBlogProvider]] = {
    SakurazakaProvider.site_info.site_id: SakurazakaProvider,
    HinatazakaProvider.site_info.site_id: HinatazakaProvider,
    NogizakaProvider.site_info.site_id: NogizakaProvider,
    BokuaoProvider.site_info.site_id: BokuaoProvider,
}


def register_provider(provider_cls: Type[BaseBlogProvider]) -> None:
    """Register an additional blog site provider."""
    PROVIDER_CLASSES[provider_cls.site_info.site_id] = provider_cls


def build_providers(http: HttpClient, enabled_sites: list[str] | None = None) -> dict[str, BaseBlogProvider]:
    providers: dict[str, BaseBlogProvider] = {}
    for site_id, cls in PROVIDER_CLASSES.items():
        if enabled_sites is not None and site_id not in enabled_sites:
            continue
        providers[site_id] = cls(http)
    return providers
