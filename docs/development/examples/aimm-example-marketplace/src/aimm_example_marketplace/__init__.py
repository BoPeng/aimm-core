"""A toy marketplace for AI Marketplace Monitor: listings read from a JSON feed.

The feed is a local file or an http(s) URL. aimm finds the marketplace through the entry point
in ``pyproject.toml``; ``[marketplace.example]`` sections are searched by ``ExampleMarketplace``.
"""

from .config import ExampleItemConfig, ExampleMarketplaceConfig
from .marketplace import ExampleMarketplace, FeedSearch

__all__ = ["ExampleItemConfig", "ExampleMarketplace", "ExampleMarketplaceConfig", "FeedSearch"]
