"""What the example marketplace tells aimm's configure chat, as plain data.

``ExampleMarketplace.option_help``, ``playbook``, ``starter_config``, ``find_location`` and
``configure_tools`` return what is here. Nothing here imports aimm-configure: the tools are
plain dicts, and ``run(section, **args)`` gets the values in effect of the
``[marketplace.*]`` section it works for, with ``${VAR}`` references read from the
environment.
"""

from typing import Any, Dict, List, Mapping

from .config import CONDITIONS

# the cities of the example marketplace, by city code
CITIES: Dict[str, str] = {
    "austin": "Austin, TX",
    "chicago": "Chicago, IL",
    "dallas": "Dallas, TX",
    "houston": "Houston, TX",
    "new-york": "New York, NY",
}

STARTER_CONFIG = """\
[marketplace.example]
# the listings: a JSON file, or an http(s) URL
feed = "~/listings.json"
# feed_token = "${EXAMPLE_FEED_TOKEN}"   # for a feed URL that needs a token
"""

OPTION_HELP: Dict[str, Any] = {
    "feed": {
        "determine": "Where the listings are: ask the user for the file or URL of their feed.",
        "format": 'a path or an http(s) URL, e.g. "~/listings.json"',
    },
    "feed_token": {
        "determine": "Only for a feed URL that needs a token; never ask for the token itself.",
        "format": 'a reference to an environment variable, e.g. "${EXAMPLE_FEED_TOKEN}"',
        "default": "no token",
        "secret": True,
    },
    # added to aimm's own help on search_city
    "search_city": (
        "Example Market: a city code, e.g. `houston`; use find_location. Without one, every "
        "city is searched."
    ),
    "condition": {
        "determine": "Only if the user cares about the condition.",
        "format": "a list of " + ", ".join(f"`{c}`" for c in CONDITIONS),
        "default": "any condition",
    },
}

PLAYBOOKS: Dict[str, str] = {
    "marketplace": """\
**Example Market** (`market_type = "example"`) reads listings from a JSON feed. Name its
section `example`; `feed` is the path or URL of the feed. A feed URL that needs a token gets
`feed_token = "${EXAMPLE_FEED_TOKEN}"`; never ask the user to type the token. Run
`example.check_feed` to check that the feed can be read.
""",
    "item": """\
- Example Market matches every word of a search phrase in the title: keep phrases short.
""",
}


def find_location(place: str) -> List[Dict[str, Any]]:
    """The cities whose name has what the user typed, with their codes."""
    wanted = place.strip().lower()
    return [
        {"place": name, "detail": f"city code {code}", "search_city": code}
        for code, name in CITIES.items()
        if wanted and (wanted in name.lower() or wanted == code)
    ]


def check_feed(section: Mapping[str, Any]) -> Dict[str, Any]:
    """Whether the section's feed can be read, and what is in it; read-only."""
    from .marketplace import load_feed

    feed = section.get("feed")
    if not isinstance(feed, str) or not feed:
        raise ValueError("The section has no feed: set feed to the path or URL of the listings.")
    data = load_feed(feed, section.get("feed_token"))
    listings = data["listings"]
    return {
        "feed": feed,
        "listings": len(listings),
        "cities": sorted({str(x.get("city")) for x in listings if x.get("city")}),
        "sellers": len(data.get("sellers") or {}),
    }


def configure_tools(provider: str) -> List[Dict[str, Any]]:
    """The tools this marketplace adds to the configure chat, as ``<provider>.<name>``."""
    return [
        {
            "name": "check_feed",
            "help": (
                "Reads the section's feed, read-only: how many listings it has, and their "
                "cities (search_city values)."
            ),
            "args": {},
            "run": check_feed,
        }
    ]
