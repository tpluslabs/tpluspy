import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import click

from tplus._cli._context import (
    CLIContext,
    orderbook_url_option,
    pass_cli_context,
    tplus_account_option,
)
from tplus.cli_tools import ignore_ssl_option

if TYPE_CHECKING:
    from tplus.client.ordered_batch import OrderedBatchReport, TradingAction


@click.group()
def batch():
    """Run an ordered batch from a JSON list of actions, one step at a time, from this machine."""


def actions_file_argument() -> Callable:
    return click.argument(
        "actions_file", type=click.Path(exists=True, dir_okay=False, path_type=Path)
    )


def action_timeout_option() -> Callable:
    from tplus.client.ordered_batch import ACTION_TIMEOUT_SECS

    return click.option(
        "--action-timeout-secs",
        type=click.FloatRange(min=1),
        default=ACTION_TIMEOUT_SECS,
        show_default=True,
        help="Seconds one step may take, including a created order's wait to fill, at least 1.",
    )


def batch_timeout_option() -> Callable:
    from tplus.client.ordered_batch import BATCH_TIMEOUT_SECS

    return click.option(
        "--batch-timeout-secs",
        type=click.FloatRange(min=1),
        default=BATCH_TIMEOUT_SECS,
        show_default=True,
        help="Seconds the whole batch may take, at least 1.",
    )


def allow_failures_option() -> Callable:
    return click.option(
        "--allow-failures/--no-allow-failures",
        default=None,
        help=(
            "Set allow_failure on every action, overriding the file. Without either flag each "
            "action keeps its own."
        ),
    )


@batch.command("validate")
@actions_file_argument()
def _validate(actions_file: Path):
    """Check ACTIONS_FILE without sending anything."""
    actions = load_valid_actions(actions_file)
    click.echo(f"{len(actions)} actions, valid.")


@batch.command("run")
@orderbook_url_option()
@ignore_ssl_option()
@tplus_account_option()
@actions_file_argument()
@action_timeout_option()
@batch_timeout_option()
@allow_failures_option()
@pass_cli_context
def _run(
    cli_ctx: CLIContext,
    actions_file: Path,
    action_timeout_secs: float,
    batch_timeout_secs: float,
    allow_failures: bool | None,
):
    """Run the actions in ACTIONS_FILE in order; exits 1 when the batch did not run to the end."""
    actions = override_allow_failure(load_valid_actions(actions_file), allow_failures)
    report = asyncio.run(run_actions(cli_ctx, actions, action_timeout_secs, batch_timeout_secs))
    click.echo(report.model_dump_json(indent=2, exclude_none=True))
    if not batch_ran_to_end(actions, report):
        raise SystemExit(1)


def load_valid_actions(actions_file: Path) -> list["TradingAction"]:
    from pydantic import ValidationError

    from tplus.client.ordered_batch import TradingActionList, validate_ordered_batch
    from tplus.exceptions import InvalidOrderedBatchError

    try:
        actions = TradingActionList.validate_json(actions_file.read_bytes())
        validate_ordered_batch(actions)

    except (ValidationError, InvalidOrderedBatchError) as err:
        raise click.BadParameter(f"{err}", param_hint="ACTIONS_FILE") from err

    return actions


def override_allow_failure(
    actions: list["TradingAction"], allow_failures: bool | None
) -> list["TradingAction"]:
    from tplus.client.ordered_batch import allow_all_failures, allow_no_failures

    if allow_failures is None:
        return actions

    return allow_all_failures(actions) if allow_failures else allow_no_failures(actions)


async def run_actions(
    cli_ctx: CLIContext,
    actions: list["TradingAction"],
    action_timeout_secs: float,
    batch_timeout_secs: float,
) -> "OrderedBatchReport":
    from tplus.client.ordered_batch import execute_ordered_batch

    async with cli_ctx.orderbook_client() as client:
        return await execute_ordered_batch(
            client,
            actions,
            action_timeout_secs=action_timeout_secs,
            batch_timeout_secs=batch_timeout_secs,
        )


def batch_ran_to_end(actions: list["TradingAction"], report: "OrderedBatchReport") -> bool:
    """No step stopped the batch: every one either completed or was allowed to fall short."""
    from tplus.client.ordered_batch.execute import stops_batch

    return not any(
        stops_batch(result, action.allow_failure)
        for action, result in zip(actions, report.results, strict=True)
    )
