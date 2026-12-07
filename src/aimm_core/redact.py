"""Keeping the values of environment variables out of error messages and the log.

Errors and the log are read by whoever uses aimm (a web UI, a chat, a log file), who need not
be the one whose keys the environment holds. What is hidden:

- every value a configuration reads with ``${VAR}``;
- every value of a variable whose name says it is a secret (``..._KEY``, ``..._TOKEN``,
  ``..._PASSWORD``, ...), which a plugin may read itself.

Importing this module makes every log record, of any logger, hide them. Error messages are
hidden where they are made into text (``hidden_errors``, ``redact``). The values themselves are
unchanged: only text meant to be read is.
"""

from __future__ import annotations

import logging
import os
import re
import traceback
from contextlib import contextmanager
from typing import Any, Iterator, Set

HIDDEN = "<hidden>"
# shorter values are not secrets, and replacing them would garble the text
SHORTEST = 4
_SECRET_NAME = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CERT|CERT_ID|APP_ID)(_|$)"
)
# the values configurations have read
_values: Set[str] = set()


def remember(value: str) -> None:
    """Hide ``value`` from now on: a configuration has read it from the environment."""
    if len(value) >= SHORTEST:
        _values.add(value)


def redact(text: str) -> str:
    """``text`` without the values of variables."""
    secrets = _values | {
        value
        for name, value in os.environ.items()
        if len(value) >= SHORTEST and _SECRET_NAME.search(name.upper())
    }
    # the longest first, so that a value inside another leaves nothing of the other
    for value in sorted(secrets, key=len, reverse=True):
        text = text.replace(value, HIDDEN)
    return text


@contextmanager
def hidden_errors() -> Iterator[None]:
    """Hide the values in the message of an exception raised inside, keeping its type."""
    try:
        yield
    except Exception as e:
        e.args = tuple(redact(a) if isinstance(a, str) else a for a in e.args)
        raise


def _redact_record(record: logging.LogRecord) -> None:
    try:
        message = record.getMessage()
    except Exception:  # a bad format string: logging reports it itself
        return
    hidden = redact(message)
    if record.exc_info and record.exc_info[0] is not None:
        # handlers format the exception themselves, from the exception: give them the text
        text = "".join(traceback.format_exception(*record.exc_info))
        if redact(text) != text:
            hidden = f"{hidden}\n{redact(text).rstrip()}"
            record.exc_info = record.exc_text = None
    if hidden != message:
        record.msg, record.args = hidden, ()


def _install() -> None:
    make = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = make(*args, **kwargs)
        _redact_record(record)
        return record

    logging.setLogRecordFactory(factory)


_install()
