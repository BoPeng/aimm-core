"""The command line: ``aimm run``, ``aimm check`` and ``aimm --version``.

``aimm run`` runs an engine on the base config, ``~/.aimm/config.toml`` (``AIMM_HOME`` sets
another folder). ``--config FILE`` lays your own file over it: the two are one
configuration, of an account named after the file (``default`` without one). Each account
has its own SQLite database (``<account>.db``) and log (``<account>.log``) next to the base
config.

``aimm check URL...`` runs the pipeline on listings, as a search would, and says what it would
decide; nothing is recorded, and nothing is sent unless ``--notify`` asks for it.

Other commands come with plugins: a package registers a function under the entry point group
``aimm_core.commands``, which adds its subcommand to aimm's parser
(``add_command(commands)``, with ``commands`` the parser's subparsers; see ``config_options``,
``open_engine`` and ``run_engine`` for what a command usually needs)::

    [project.entry-points."aimm_core.commands"]
    webui = "aimm_webui.cli:add_command"
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from importlib.metadata import entry_points
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Dict, List, Sequence, Tuple

from . import __version__
from .utils import amm_home, ensure_home, hilight, set_account

if TYPE_CHECKING:
    from .engine import Engine

# the entry point groups of plugins, for --version
PLUGIN_GROUPS = (
    "aimm_core.marketplaces",
    "aimm_core.ai",
    "aimm_core.notification",
    "aimm_core.email",
    "aimm_core.store",
    "aimm_core.commands",
)
# the entry point group of plugins' commands
COMMANDS_GROUP = "aimm_core.commands"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
CONFIG_NAME = "config.toml"
# the default account's database, and the name aimm's one database had
DATABASE_NAME = "default.db"
OLD_DATABASE_NAME = "aimm.db"
LOG_NAME = "default.log"


def versions() -> List[Tuple[str, str]]:
    """The version of aimm, and of each installed plugin package, by package name."""
    found: Dict[str, str] = {}
    for group in PLUGIN_GROUPS:
        for entry in entry_points(group=group):
            dist = getattr(entry, "dist", None)
            if dist is not None and dist.name != "aimm-core":
                found[dist.name] = dist.version
    return [("aimm-core", __version__), *sorted(found.items())]


def base_config(path: Path | None) -> Path:
    """The base config: ``path``, or the default one.

    The file, ``config.toml`` in a directory, or the default in aimm's home directory (which
    is not made here: a command that writes there makes it, see ``ensure_home``).
    """
    if path is None:
        return amm_home / CONFIG_NAME
    path = path.expanduser().resolve()
    return path / CONFIG_NAME if path.is_dir() else path


def layer_file(base: Path | None, layer: Path | None) -> Path | None:
    """The file of ``--config``, to lay over the base config; None without one.

    Naming the base config itself lays nothing over it. Raises ValueError for a directory.
    """
    if layer is None:
        return None
    layer = layer.expanduser().resolve()
    if layer.is_dir():
        raise ValueError(
            f"--config names a file of your own; for another folder of {CONFIG_NAME} set "
            "AIMM_HOME."
        )
    return None if layer == base_config(base).resolve() else layer


def account_name(layer: Path | None) -> str:
    """The account of a run: the name of its ``--config`` file, else ``default``.

    Its database and log, beside the base config, are named after it.
    """
    return "default" if layer is None else layer.stem


def keep_old_database(folder: Path) -> None:
    """Make the database aimm kept as ``aimm.db`` the default account's."""
    if (folder / DATABASE_NAME).exists() or not (folder / OLD_DATABASE_NAME).exists():
        return
    for suffix in ("", "-wal", "-shm"):
        old = folder / f"{OLD_DATABASE_NAME}{suffix}"
        if old.exists():
            old.rename(folder / f"{DATABASE_NAME}{suffix}")


def log_level(verbose: bool) -> Tuple[int, str | None]:
    """The level of the log, and a warning for a bad AIMM_LOG_LEVEL.

    ``--verbose`` means DEBUG; otherwise AIMM_LOG_LEVEL picks the level, and INFO is the
    default.
    """
    if verbose:
        return logging.DEBUG, None
    name = os.environ.get("AIMM_LOG_LEVEL", "").strip().upper()
    if not name:
        return logging.INFO, None
    if name not in LOG_LEVELS:
        return (
            logging.INFO,
            f"AIMM_LOG_LEVEL={name} is not one of {', '.join(LOG_LEVELS)}; using INFO.",
        )
    return logging.getLevelName(name), None


def setup_logging(verbose: bool, log_dir: Path | None, account: str = "default") -> logging.Logger:
    """The engine's logger: to the terminal, and to the account's log file in ``log_dir``."""
    from rich.logging import RichHandler

    level, warning = log_level(verbose)
    handlers: List[logging.Handler] = [
        RichHandler(
            markup=True, rich_tracebacks=True, show_path=level == logging.DEBUG, level=level
        )
    ]
    if log_dir is not None and log_dir.is_dir():
        handlers.append(
            RotatingFileHandler(
                log_dir / f"{account}.log", encoding="utf-8", maxBytes=1024 * 1024, backupCount=5
            )
        )
    logging.basicConfig(level="DEBUG", format="%(message)s", handlers=handlers, force=True)
    for name in ("asyncio", "httpcore.connection", "httpcore.http11", "httpx", "urllib3"):
        logging.getLogger(name).setLevel(logging.ERROR)
    logger = logging.getLogger("aimm")
    logger.info(
        f"""{hilight("[VERSION]", "info")} AI Marketplace Monitor, version {hilight(__version__)}"""
    )
    if warning:
        logger.warning(f"""{hilight("[Logging]", "fail")} {warning}""")
    return logger


def open_engine(
    path: Path | None,
    tenants: Sequence[Path],
    logger: logging.Logger,
    layer: Path | None = None,
    **options: Any,
) -> "Engine":
    """The engine of a base config (``path``; the default if None), its database beside it.

    Over the base goes the user's own file (``--config``, ``layer``) or tenants' files.
    ``options`` are ``EngineOptions``, e.g. ``open_broken_base=True`` for a web UI.
    """
    from .engine import Engine, EngineOptions, FileSource

    base = base_config(path)
    ensure_home(base.parent)
    files = [p.expanduser().resolve() for p in tenants]
    own = layer_file(path, layer)
    source = FileSource(base, files, logger=logger, layer=own)
    account = account_name(own)
    set_account(account)
    if account == "default":
        keep_old_database(base.parent)
    engine_options = EngineOptions(
        store_defaults={"path": str(base.parent / f"{account}.db")}, **options
    )
    return Engine(source, engine_options, logger=logger)


def _engine(args: argparse.Namespace, logger: logging.Logger) -> "Engine":
    return open_engine(args.path, args.tenants, logger, layer=args.layer)


async def run_engine(engine: "Engine", *also: Awaitable[Any]) -> None:
    """Run the engine until SIGINT or SIGTERM, and ``also`` (e.g. a web server) beside it.

    When the engine stops, the others are cancelled.
    """
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, engine.request_stop)
        except (NotImplementedError, RuntimeError):  # not on every platform
            pass
    others = [asyncio.ensure_future(x) for x in also]
    try:
        await engine.run()
    finally:
        for task in others:
            task.cancel()
        await asyncio.gather(*others, return_exceptions=True)


async def _run(engine: "Engine") -> None:
    await run_engine(engine)


def run_command(args: argparse.Namespace) -> int:
    """Run the engine until interrupted (``aimm run``)."""
    import rich

    base = base_config(args.path)
    ensure_home(base.parent)
    own = args.layer if args.layer is not None and args.layer.resolve() != base else None
    logger = setup_logging(args.verbose, base.parent, account=account_name(own))
    if args.layer is not None and not args.layer.expanduser().exists():
        logger.error(f"""{hilight("[Config]", "fail")} No such file: {args.layer}.""")
        return 1
    try:
        engine = _engine(args, logger)
    except ValueError as e:
        logger.error(f"""{hilight("[Config]", "fail")} {e}""")
        return 1
    snapshot = engine.source.snapshot()
    if not snapshot.tenants and snapshot.error is None:
        logger.error(
            f"""{hilight("[Config]", "fail")} Nothing to run: {args.layer or base} has no items."""
        )
        return 1
    try:
        asyncio.run(_run(engine))
    except KeyboardInterrupt:
        rich.print("Exiting...")
    except Exception as e:
        logger.error(f"""{hilight("[Monitor]", "fail")} {e}""")
        return 1
    return 0


async def _check(engine: "Engine", args: argparse.Namespace, logger: logging.Logger) -> int:
    from rich.pretty import pretty_repr

    from .engine import check_listing
    from .user import User

    engine.open(recover=False)
    try:
        if not engine.tenants:
            errors = "; ".join(e for _, e in engine.errors.values())
            logger.error(f"""{hilight("[Check]", "fail")} No valid config. {errors}""")
            return 1
        if len(engine.tenants) > 1:
            names = ", ".join(sorted(engine.tenants))
            logger.error(
                f"""{hilight("[Check]", "fail")} Several accounts ({names}): choose one's file with --config."""
            )
            return 1
        tenant = next(iter(engine.tenants.values()))
        items = list(tenant.config.item_targets)
        item = args.item or (items[0] if len(items) == 1 else None)
        if item not in tenant.config.item_targets:
            logger.error(
                f"""{hilight("[Check]", "fail")} Choose an item with --for: {", ".join(items)}."""
            )
            return 1
        for url in args.urls:
            # the item's marketplaces whose listing this is
            found = [
                (name, handle)
                for name, handle in tenant.marketplaces.items()
                if name in tenant.config.item_targets[item] and handle.instance.listing_id(url)
            ]
            if not found:
                logger.error(
                    f"""{hilight("[Check]", "fail")} {url} is not a listing of a marketplace {item} is searched in."""
                )
                return 1
            name, handle = found[0]
            listing_url = handle.instance.listing_url(handle.instance.listing_id(url))
            result = await check_listing(engine, tenant, listing_url, item, name, args.refresh)
            logger.info(
                f"""{hilight("[Retrieve]", "succ")} Details of the item: {pretty_repr(result.listing)}"""
            )
            if result.excluded:
                logger.info(
                    f"""{hilight("[Skip]", "fail")} A search excludes it: {result.excluded}"""
                )
            rating = result.rating
            logger.info(
                f"""{hilight("[AI]", rating.style)} {rating.name or "AI"}: {rating.conclusion} ({rating.score}): {rating.comment}"""
            )
            logger.info(
                f"""{hilight("[Check]", "info")} A search would decide: {hilight(result.decision)} (rating threshold {result.threshold})."""
            )
            told = result.item.notify
            for user_config in tenant.users:
                if told is not None and user_config.name not in told:
                    continue
                user = User(user_config, tenant.logger, tenant.store, account=tenant.name)
                status = user.notification_status(result.listing)
                logger.info(
                    f"""{hilight("[Notify]", "info")} User {user.name}: {status.name.lower().replace("_", " ")}."""
                )
                if args.notify:
                    await asyncio.to_thread(
                        user.notify, [result.listing], [rating], result.item, force=True
                    )
        return 0
    finally:
        engine.close()


def check_command(args: argparse.Namespace) -> int:
    """Run the pipeline on listings (``aimm check``)."""
    logger = setup_logging(args.verbose, None)
    try:
        engine = _engine(args, logger)
        return asyncio.run(_check(engine, args, logger))
    except Exception as e:
        logger.error(f"""{hilight("[Check]", "fail")} {e}""")
        return 1


def config_options(sub: argparse.ArgumentParser) -> None:
    """The options every command that reads the config has: ``--config`` and ``--verbose``."""
    sub.add_argument(
        "--config",
        "-r",
        dest="layer",
        type=Path,
        metavar="FILE",
        help=f"a file of your own, laid over {CONFIG_NAME}",
    )
    # commands take the base config as args.path; the command line has no option for it
    sub.set_defaults(path=None)
    sub.add_argument("--verbose", "-v", action="store_true", help="show debug messages")


def tenant_files(sub: argparse.ArgumentParser) -> None:
    """The tenants' files of a command that runs the engine, as ``args.tenants``."""
    sub.add_argument(
        "tenants",
        nargs="*",
        type=Path,
        metavar="FILE",
        help="tenants' files, each laid over the base config (default: the base config alone)",
    )


def parser() -> argparse.ArgumentParser:
    main = argparse.ArgumentParser(
        prog="aimm",
        description="AI Marketplace Monitor: AI-rated alerts for marketplace listings.",
    )
    main.add_argument(
        "--version", action="store_true", help="show the versions of aimm and its plugins"
    )
    commands = main.add_subparsers(dest="command")
    common = config_options

    run = commands.add_parser("run", help="run the monitor")
    common(run)
    run.set_defaults(tenants=[])
    run.set_defaults(func=run_command)

    check = commands.add_parser("check", help="run the pipeline on listings, without searching")
    check.add_argument("urls", nargs="+", metavar="URL", help="listing URLs or ids")
    common(check)
    check.set_defaults(tenants=[])
    check.add_argument("--for", dest="item", help="the item to check them for")
    check.add_argument("--notify", action="store_true", help="send the listings to the user")
    check.add_argument(
        "--refresh",
        action="store_true",
        help="read the listing and seller again and ask the AI again, instead of the caches",
    )
    check.set_defaults(func=check_command)
    for entry in entry_points(group=COMMANDS_GROUP):
        try:
            entry.load()(commands)
        except Exception as e:  # a broken plugin must not stop aimm
            print(f"The {entry.name} command could not be loaded: {e}", file=sys.stderr)
    return main


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.version:
        for name, version in versions():
            print(f"{name} {version}")
        return 0
    if args.command is None:
        parser().print_help()
        return 1
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
