import json

import pytest

from tplus._cli import cli
from tplus.client.ordered_batch import (
    FULL_BALANCE,
    FUNDING_ACCOUNT,
    ActionOutcome,
    ActionResult,
    ClearPosition,
    CreateLimitOrder,
    OrderedBatchReport,
    Transfer,
    allow_all_failures,
)
from tplus.model.order import Side
from tplus.model.order_params import LimitOrderParams

ACTION_TIMEOUT_SECS = 12.5
BATCH_TIMEOUT_SECS = 60.0


@pytest.fixture(scope="session")
def sweep_actions(
    usd_token_asset,
    order_id,
    trading_account,
    market_asset,
    market_asset_index,
    order_price,
    order_quantity,
):
    """Sell on the sweep account, clear its position, then sweep its full balance to funding."""
    return [
        CreateLimitOrder(
            params=LimitOrderParams(
                asset_id=market_asset,
                side=Side.SELL,
                quantity=order_quantity,
                price=order_price,
                order_id=order_id,
            )
        ),
        ClearPosition(account=trading_account, asset_index=market_asset_index),
        Transfer(
            source_index=trading_account,
            target_index=FUNDING_ACCOUNT,
            asset=usd_token_asset,
            amount=FULL_BALANCE,
        ),
    ]


@pytest.fixture(scope="session")
def sweep_file(sweep_actions):
    """The sweep as it appears in a batch file."""
    return [action.model_dump(mode="json") for action in sweep_actions]


@pytest.fixture
def write_actions(tmp_path):
    def write(actions: list[dict]) -> str:
        path = tmp_path / "batch.json"
        path.write_text(json.dumps(actions))
        return f"{path}"

    return write


@pytest.fixture
def orderbook_client(mocker):
    """`CLIContext.orderbook_client`, returning a client usable with ``async with``."""
    return mocker.patch(
        "tplus._cli._context.CLIContext.orderbook_client", return_value=mocker.MagicMock()
    )


@pytest.fixture
def execute_ordered_batch(mocker):
    return mocker.patch("tplus.client.ordered_batch.execute_ordered_batch", new=mocker.AsyncMock())


def build_batch_report(*outcomes: ActionOutcome) -> OrderedBatchReport:
    return OrderedBatchReport(results=[ActionResult(outcome=outcome) for outcome in outcomes])


def test_batch_validate_checks_the_file_without_sending(
    runner, write_actions, sweep_file, orderbook_client
):
    result = runner.invoke(cli, ["batch", "validate", write_actions(sweep_file)])

    assert result.exit_code == 0, result.output
    assert "3 actions, valid." in result.output
    orderbook_client.assert_not_called()


def test_batch_validate_refuses_an_invalid_file(runner, write_actions):
    result = runner.invoke(cli, ["batch", "validate", write_actions([{"kind": "launch_rocket"}])])

    assert result.exit_code == 2
    assert "ACTIONS_FILE" in result.output


def test_batch_run_sends_the_loaded_actions_with_the_given_options(
    runner,
    cli_env,
    write_actions,
    sweep_file,
    sweep_actions,
    orderbook_client,
    execute_ordered_batch,
):
    execute_ordered_batch.return_value = build_batch_report(*[ActionOutcome.COMPLETED] * 3)

    result = runner.invoke(
        cli,
        [
            "batch",
            "run",
            write_actions(sweep_file),
            "--action-timeout-secs",
            f"{ACTION_TIMEOUT_SECS}",
            "--batch-timeout-secs",
            f"{BATCH_TIMEOUT_SECS}",
            "--allow-failures",
        ],
    )

    assert result.exit_code == 0, result.output
    _, actions = execute_ordered_batch.call_args.args
    assert list(actions) == allow_all_failures(sweep_actions)
    assert execute_ordered_batch.call_args.kwargs == {
        "action_timeout_secs": ACTION_TIMEOUT_SECS,
        "batch_timeout_secs": BATCH_TIMEOUT_SECS,
    }
    assert json.loads(result.output)["results"][0]["outcome"] == "completed"


def test_batch_run_exits_1_when_a_step_is_uncertain(
    runner, cli_env, write_actions, sweep_file, orderbook_client, execute_ordered_batch
):
    execute_ordered_batch.return_value = build_batch_report(
        ActionOutcome.COMPLETED, ActionOutcome.UNCERTAIN, ActionOutcome.UNEXECUTED
    )

    allowed_clear = [sweep_file[0], {**sweep_file[1], "allow_failure": True}, sweep_file[2]]

    result = runner.invoke(cli, ["batch", "run", write_actions(allowed_clear)])

    assert result.exit_code == 1
    _, actions = execute_ordered_batch.call_args.args
    assert [action.allow_failure for action in actions] == [False, True, False]
    assert json.loads(result.output)["results"][1]["outcome"] == "uncertain"


def test_batch_run_no_allow_failures_clears_every_step(
    runner,
    cli_env,
    write_actions,
    sweep_file,
    sweep_actions,
    orderbook_client,
    execute_ordered_batch,
):
    execute_ordered_batch.return_value = build_batch_report(*[ActionOutcome.COMPLETED] * 3)
    allowed_file = [{**action, "allow_failure": True} for action in sweep_file]

    result = runner.invoke(
        cli, ["batch", "run", write_actions(allowed_file), "--no-allow-failures"]
    )

    assert result.exit_code == 0, result.output
    _, actions = execute_ordered_batch.call_args.args
    assert [action.allow_failure for action in actions] == [False] * len(sweep_actions)
