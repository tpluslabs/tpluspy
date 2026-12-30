from types import SimpleNamespace

import pytest

pytest.importorskip("ape")

from tplus._cli import cli


@pytest.mark.usefixtures("settler_user")
def test_execute_approved_lists_executed_nonces(runner, ape_account, mock_withdrawal_manager):
    mock_withdrawal_manager.execute_approved_withdrawals.return_value = [
        SimpleNamespace(nonce=4),
        SimpleNamespace(nonce=5),
    ]
    result = runner.invoke(
        cli,
        [
            "withdraw",
            "execute-approved",
            "--network",
            "ethereum:local:test",
            "--account",
            ape_account,
        ],
    )

    assert result.exit_code == 0, result.output
    assert "Executed nonces: 4, 5" in result.output
