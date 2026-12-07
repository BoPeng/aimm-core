import hashlib
import json
import os
import random
import re
import time
from dataclasses import asdict, dataclass, fields
from enum import Enum
from logging import Logger
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List

import parsedatetime  # type: ignore
from pyparsing import (
    CharsNotIn,
    Keyword,
    OpAssoc,
    ParserElement,
    ParseResults,
    Word,
    alphanums,
    infix_notation,
)

if TYPE_CHECKING:
    from .store import StoreScope

# where a local aimm keeps its config, database and log by default (AIMM_HOME sets another).
# Only the command line uses it, to find the files it passes to the engine (``ensure_home``
# makes it); the engine and the providers never read it.

from .redact import remember

amm_home = Path(os.environ.get("AIMM_HOME") or Path.home() / ".aimm")

# the account this process runs (--config's name), for the files plugins keep
_account = "default"


def set_account(name: str) -> None:
    global _account
    _account = name


def account_file(name: str) -> Path:
    """The account's own file ``name`` in aimm's home: ``<account>-<name>``.

    For what a plugin keeps between runs (a login, a browser's address), so that two accounts
    do not share it. The default account takes over a file kept under ``name`` alone.
    """
    path = amm_home / f"{_account}-{name}"
    old = amm_home / name
    if _account == "default" and old.exists() and not path.exists():
        old.rename(path)
    return path


def ensure_home(home: Path | None = None) -> Path:
    """Make aimm's home directory (only its owner can read it: it holds passwords)."""
    home = amm_home if home is None else home
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    return home


class CacheType(Enum):
    LISTING_DETAILS = "listing-details"
    AI_INQUIRY = "ai-inquiries"
    USER_NOTIFIED = "user-notifications"
    COUNTERS = "counters"
    COUNTERS_DAILY = "counters-daily"
    EVALUATIONS = "evaluations"
    DIGEST = "digest"
    SELLER_INFO = "seller-info"


class CounterItem(Enum):
    SEARCH_PERFORMED = "Search performed"
    LISTING_EXAMINED = "Total listing examined"
    EXCLUDED_LISTING = "Listing excluded"
    NEW_VALIDATED_LISTING = "New validated listing"
    AI_QUERY = "Total AI Queries"
    NEW_AI_QUERY = "New AI Queries"
    FAILED_AI_QUERY = "Failed AI Queries"
    NOTIFICATIONS_SENT = "Notifications sent"


class Currency(Enum):
    USD = "USD"
    JPY = "JPY"
    BGN = "BGN"
    CYP = "CYP"
    EUR = "EUR"
    CZK = "CZK"
    DKK = "DKK"
    EEK = "EEK"
    GBP = "GBP"
    HUF = "HUF"
    LTL = "LTL"
    LVL = "LVL"
    MTL = "MTL"
    PLN = "PLN"
    ROL = "ROL"
    RON = "RON"
    SEK = "SEK"
    SIT = "SIT"
    SKK = "SKK"
    CHF = "CHF"
    ISK = "ISK"
    NOK = "NOK"
    HRK = "HRK"
    RUB = "RUB"
    TRL = "TRL"
    TRY = "TRY"
    AUD = "AUD"
    BRL = "BRL"
    CAD = "CAD"
    CNY = "CNY"
    HKD = "HKD"
    IDR = "IDR"
    ILS = "ILS"
    INR = "INR"
    KRW = "KRW"
    MXN = "MXN"
    MYR = "MYR"
    NZD = "NZD"
    PHP = "PHP"
    SGD = "SGD"
    THB = "THB"
    ZAR = "ZAR"
    ARS_unsupported = "ARS"


# how long the per-minute counters of the daily digest are kept
DAILY_COUNTER_EXPIRE = 8 * 24 * 60 * 60
# the counters the daily digest uses, also kept per minute
DAILY_COUNTERS = (CounterItem.SEARCH_PERFORMED,)


def counter_minute(when: float | None = None) -> int:
    """The minute a daily counter is kept under, in minutes since the epoch (UTC).

    Counters are kept per minute so that the digest adds up its window to the minute. Epoch
    minutes are unambiguous, unlike local times, which repeat an hour when daylight saving
    time ends.
    """
    return int((time.time() if when is None else when) // 60)


class Counter:
    """How many searches, listings, AI queries and notifications aimm counted for a tenant.

    Each count is kept per item in the tenant's part of the store; the counters of the daily
    digest (``DAILY_COUNTERS``) are also kept per minute, for a week.
    """

    def __init__(self: "Counter", store: "StoreScope") -> None:
        self.store = store

    def increment(self: "Counter", counter_key: CounterItem, item_name: str, by: int = 1) -> None:
        self.store.incr(
            (CacheType.COUNTERS.value, counter_key.value, item_name),
            by,
            tag=CacheType.COUNTERS.value,
        )
        if counter_key not in DAILY_COUNTERS:
            return
        # the same count for this minute, for the daily digest; incr keeps the expiry
        self.store.incr(
            (
                CacheType.COUNTERS_DAILY.value,
                counter_minute(self.store.now()),
                counter_key.value,
                item_name,
            ),
            by,
            expire=DAILY_COUNTER_EXPIRE,
            tag=CacheType.COUNTERS_DAILY.value,
        )

    def since(
        self: "Counter", since: float, until: float | None = None
    ) -> Dict[str, Dict[str, int]]:
        """Counts from ``since`` to ``until``, as ``{item_name: {counter_key.value: count}}``.

        The window is taken to the minute: the minutes that start from the minute of ``since``
        up to before ``until``. Windows that meet at a whole minute, like the digest cutoffs,
        do not overlap.
        """
        first = counter_minute(since)
        # the first minute that starts at or after `until`
        last = None if until is None else -int(-until // 60)
        counts: Dict[str, Dict[str, int]] = {}
        for key, value in self.store.items((CacheType.COUNTERS_DAILY.value,)):
            if not (
                len(key) == 4
                and isinstance(key[1], int)
                and key[1] >= first
                and (last is None or key[1] < last)
                and isinstance(value, int)
            ):
                continue
            item = counts.setdefault(key[3], {})
            item[key[2]] = item.get(key[2], 0) + value
        return counts


def hash_dict(obj: Dict[str, Any]) -> str:
    """Hash a dictionary to a string."""
    dict_string = json.dumps(obj).encode("utf-8")
    return hashlib.sha256(dict_string).hexdigest()


@dataclass
class BaseConfig:
    name: str
    enabled: bool | None = None
    # free-text intent for this section; never used at runtime, never env-expanded
    request: str | None = None

    def __post_init__(self: "BaseConfig") -> None:
        """Handle all methods that start with 'handle_' in the dataclass."""
        for f in fields(self):
            # test the type of field f, if it is a string or a list of string
            # try to expand the string with environment variables
            fvalue = getattr(self, f.name)
            if f.name != "request":
                if isinstance(fvalue, str):
                    setattr(self, f.name, self._value_from_environ(fvalue))
                elif isinstance(fvalue, list) and all(isinstance(x, str) for x in fvalue):
                    setattr(self, f.name, [self._value_from_environ(x) for x in fvalue])

            handle_method = getattr(self, f"handle_{f.name}", None)
            if handle_method:
                handle_method()

    def _value_from_environ(self: "BaseConfig", key: str) -> str | None:
        """Replace key with value from an environment variable if it has a format of ${KEY}.

        Returns None (with a warning) when the variable is not set, so that a missing
        optional value is left unset; required ones (e.g. API keys) are
        reported by the config validation.
        """
        if not isinstance(key, str) or not key.startswith("${") or not key.endswith("}"):
            return key
        var_name = key[2:-1]
        if var_name not in os.environ:
            import warnings

            warnings.warn(
                f"Environment variable {var_name} is not set — ignored.",
                stacklevel=2,
            )
            return None
        remember(os.environ[var_name])
        return os.environ[var_name]

    def handle_enabled(self: "BaseConfig") -> None:
        if self.enabled is None:
            return
        if not isinstance(self.enabled, bool):
            raise ValueError(f"Item {hilight(self.name)} enabled must be a boolean.")

    def handle_request(self: "BaseConfig") -> None:
        if self.request is None:
            return
        if not isinstance(self.request, str):
            raise ValueError(f"Section {hilight(self.name)} request must be a string.")

    @property
    def hash(self: "BaseConfig") -> str:
        # editing `request` must not invalidate cached AI results, nor searching again
        values = asdict(self)
        values.pop("request", None)
        values.pop("searched_count", None)
        return hash_dict(values)


@dataclass
class MonitorConfig(BaseConfig):
    proxy_server: List[str] | None = None
    proxy_bypass: str | None = None
    proxy_username: str | None = None
    proxy_password: str | None = None
    # days to keep the record of each evaluated listing
    evaluation_history_days: int | None = None
    # --- the engine's settings, read from the base config only (see engine.sources) ---
    # the kinds of sections a tenant's file may set, e.g. ["item", "marketplace"]; all if unset
    tenant_sections: List[str] | None = None
    # options a tenant's file may not set, as "<kind>.<name>.<option>" ("*" matches anything),
    # e.g. "marketplace.ebay.app_id"; secrets (passwords, keys, tokens) never
    locked_keys: List[str] | None = None

    def handle_evaluation_history_days(self: "MonitorConfig") -> None:
        if self.evaluation_history_days is None:
            return
        if (
            isinstance(self.evaluation_history_days, bool)
            or not isinstance(self.evaluation_history_days, int)
            or self.evaluation_history_days < 1
        ):
            raise ValueError("monitor evaluation_history_days must be a positive integer.")

    def _names(self: "MonitorConfig", option: str) -> None:
        value = getattr(self, option)
        if value is None:
            return
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(x, str) and x for x in value):
            raise ValueError(f"monitor {option} must be a list of names.")
        setattr(self, option, [x.strip() for x in value])

    def handle_tenant_sections(self: "MonitorConfig") -> None:
        self._names("tenant_sections")

    def handle_locked_keys(self: "MonitorConfig") -> None:
        self._names("locked_keys")

    def handle_proxy_server(self: "MonitorConfig") -> None:
        if self.proxy_server is None:
            return

        if isinstance(self.proxy_server, str):
            self.proxy_server = [self.proxy_server]

        if not all(isinstance(x, str) for x in self.proxy_server):
            raise ValueError(f"Item {hilight(self.name)} proxy_server must be a string.")
        if not all(x.startswith("http://") or x.startswith("https://") for x in self.proxy_server):
            raise ValueError(
                f"Item {hilight(self.name)} proxy_server must start with http:// or https://"
            )

    def handle_proxy_bypass(self: "MonitorConfig") -> None:
        if self.proxy_bypass is None:
            return
        if not isinstance(self.proxy_bypass, str):
            raise ValueError(f"Item {hilight(self.name)} proxy_bypass must be a string.")

    def handle_proxy_username(self: "MonitorConfig") -> None:
        if self.proxy_username is None:
            return

        if not isinstance(self.proxy_username, str):
            raise ValueError(f"Item {hilight(self.name)} proxy_username must be a string.")

    def handle_proxy_password(self: "MonitorConfig") -> None:
        if self.proxy_password is None:
            return

        if not isinstance(self.proxy_password, str):
            raise ValueError(f"Item {hilight(self.name)} proxy_password must be a string.")

    def get_proxy_options(self: "MonitorConfig") -> "Dict[str, str] | None":
        """One of the proxies, with its credentials and bypass list; None without a proxy.

        The keys are ``server``, and ``username``, ``password`` and ``bypass`` if set: the
        form a browser takes as it is (aimm-browser). A marketplace searched over HTTP can
        build its own proxy settings from it.
        """
        if not self.proxy_server:
            return None
        res: Dict[str, str] = {"server": random.choice(self.proxy_server)}
        if self.proxy_username and self.proxy_password:
            res["username"] = self.proxy_username
            res["password"] = self.proxy_password
        if self.proxy_bypass:
            res["bypass"] = self.proxy_bypass
        return res


def merge_dicts(dicts: list) -> dict:
    """Merge a list of dictionaries into a single dictionary, including nested dictionaries.

    :param dicts: A list of dictionaries to merge.
    :return: A single merged dictionary.
    """

    def merge(d1: dict, d2: dict) -> dict:
        for key, value in d2.items():
            if key in d1:
                if isinstance(d1[key], dict) and isinstance(value, dict):
                    d1[key] = merge(d1[key], value)
                elif isinstance(d1[key], list) and isinstance(value, list):
                    d1[key].extend(value)
                else:
                    d1[key] = value
            else:
                d1[key] = value
        return d1

    result: Dict[str, Any] = {}
    for dictionary in dicts:
        result = merge(result, dictionary)
    return result


def normalize_string(string: str) -> str:
    """Normalize a string by replacing multiple spaces (including space, tab, and newline) with a single space."""
    return re.sub(r"\s+", " ", string).lower()


ParserElement.enable_packrat()
double_quoted_string = ('"' + CharsNotIn('"').leave_whitespace() + '"').set_parse_action(
    lambda t: t[1]
)  # removes quotes, keeps only the content
single_quoted_string = ("'" + CharsNotIn("'").leave_whitespace() + "'").set_parse_action(
    lambda t: t[1]
)  # removes quotes, keeps only the content

special_chars = "!@#$%^&*-_=+[]{}|;:'\",.<>?/\\`~"
unquoted_string = Word(alphanums + special_chars)

operand = double_quoted_string | single_quoted_string | unquoted_string
and_op = Keyword("AND")
or_op = Keyword("OR")
not_op = Keyword("NOT")

# Define the grammar for parsing
expr = infix_notation(
    operand,
    [
        (not_op, 1, OpAssoc.RIGHT),
        (and_op, 2, OpAssoc.LEFT),
        (or_op, 2, OpAssoc.LEFT),
    ],
)


def is_substring(
    var1: str | List[str], var2: str | List[str], logger: Logger | None = None
) -> bool:
    """Check if var1 is a substring of var2, after normalizing both strings. One of them can be a list of strings.

    var1: can be a single string, or a list of string, for which a condition of OR is assumed.
          this program will parse var11 for "AND", "OR" and "NOT", and return the results of the
          logical expression.

    var2: one or more strings for testing if strings in  "var1" is a substring.
    """
    if isinstance(var1, list):
        return any(is_substring(x, var2, logger) for x in var1)

    # parse the expression
    parsed = ""
    try:
        parsed = expr.parse_string(var1, parse_all=True)[0]
    except Exception:
        # treat var1 as literal string for searching.
        if any(x in var1 for x in (" AND ", " OR ", " NOT ", "(NOT ")) or var1.startswith("NOT "):
            if logger:
                logger.warning(
                    f"Failed to parse {var1} as a logical expression. Treating it as literal string."
                )
        if isinstance(var2, str):
            return normalize_string(var1) in normalize_string(var2)
        return any(normalize_string(var1) in normalize_string(s2) for s2 in var2)

    def evaluate_expression(parsed_expression: str | ParseResults) -> bool:
        if isinstance(parsed_expression, str):
            if isinstance(var2, str):
                return normalize_string(parsed_expression) in normalize_string(var2)
            return any(normalize_string(parsed_expression) in normalize_string(s) for s in var2)

        if len(parsed_expression) == 1:
            return evaluate_expression(parsed_expression[0])

        if parsed_expression[0] == "NOT":
            return not evaluate_expression(parsed_expression[1])

        if parsed_expression[-2] == "AND":
            return evaluate_expression(parsed_expression[:-2]) and evaluate_expression(
                parsed_expression[-1]
            )

        if parsed_expression[-2] == "OR":
            return evaluate_expression(parsed_expression[:-2]) or evaluate_expression(
                parsed_expression[-1]
            )
        if logger:
            logger.error(f"Invalid expression: {parsed_expression}")
        return False

    return evaluate_expression(parsed)


def convert_to_seconds(time_str: str) -> int:
    cal = parsedatetime.Calendar(version=parsedatetime.VERSION_CONTEXT_STYLE)
    # parse and subtract against the same "now"; reading the clock twice made
    # "1d" come out as 86399 whenever a second ticked in between
    now = time.localtime()
    time_struct, _ = cal.parse(time_str, sourceTime=now)
    return int(time.mktime(time_struct) - time.mktime(now))


def hilight(text: str, style: str = "name") -> str:
    """Highlight the keywords in the text with the specified color."""
    color = {
        "name": "cyan",
        "fail": "red",
        "info": "blue",
        "succ": "green",
        "dim": "gray",
    }.get(style, "blue")
    return f"[{color}]{text}[/{color}]"


# Key names treated as sensitive. Case-insensitive substring match,
# applied to the TOML key (e.g. ``demo_token`` matches ``token``).
_SENSITIVE_SUBSTRINGS = ("password", "token", "api_key", "secret")
# Exact-match keys that don't contain one of the substrings above but
# are still sensitive (identifiers that reveal the user's identity).
_SENSITIVE_EXACT = {"username", "api_secret", "cert_id", "client_secret"}


def is_sensitive_key(key: str) -> bool:
    """Whether a config key holds a secret that must never be displayed."""
    k = key.lower()
    return k in _SENSITIVE_EXACT or any(s in k for s in _SENSITIVE_SUBSTRINGS)
