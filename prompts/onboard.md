# Onboard to Tplus (legacy Codex prompt)

Use the repository skill from the tpluspy checkout: open `/skills` and choose
`onboard`, or enter `$onboard onboard me to Tplus`. Claude Code exposes `/onboard`.

For a legacy prompt installation, locate and read
`.agents/skills/onboard/SKILL.md` (or `.claude/skills/onboard/SKILL.md`) and follow
that complete workflow. It covers wallet and saved Ed25519 accounts, deposit
setup, Funding account transfer, signer setup, readiness and quote validation.
Read its `reference/tpluspy-primer.md` for SDK examples. Keep the selected User ID
through every step, report failed reads and pending validation, and obtain the
user's authorization before live transactions, signer changes or orders.

Never read, print or echo `.env` secrets or private keys; the helper scripts
consume them directly. Do not duplicate the workflow in this legacy prompt.
