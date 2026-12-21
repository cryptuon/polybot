# Security Policy

PolyBot handles wallet private keys and exchange API credentials and can place real orders, so security reports are taken seriously.

## Reporting a vulnerability

PolyBot is pre-launch. Security findings are tracked in **public issues** on purpose, so that fixes and discussion stay visible.

1. **Default:** open an issue with the `security` label: https://github.com/cryptuon/polybot/issues/new
2. **If a finding must stay private** (for example, it affects a deployment someone else runs), use **[Report a vulnerability](https://github.com/cryptuon/polybot/security/advisories/new)** instead, or email **contact@cryptuon.com** with the subject line `SECURITY: polybot`.

We aim to acknowledge reports within 3 working days.

When reporting, please include:

- A description of the vulnerability and its potential impact
- Steps to reproduce, or a proof of concept where possible
- The affected version (or commit) of the project
- Any mitigations or workarounds you've identified

## What we especially want to hear about

- Ways for an MCP client (AI agent) to place or approve live orders, change the AI trading mode, or take a strategy out of shadow mode without a human
- Paths where a strategy trades live when it should be in shadow (paper) mode
- Leakage of `POLYMARKET_PRIVATE_KEY`, API secrets or passphrases (logs, API responses, audit log, dashboard)
- Authentication bypass on the FastAPI server or WebSocket gateway
- Unsafe command execution through the MCP `run_cli` tool

## Coordinated disclosure

We'll work with you to understand the issue, assess severity, and prepare a fix. We ask that you:

- If you reported privately, give a reasonable window for a fix to land before disclosing it publicly
- Test only against your own deployment and shadow mode; do not place orders with other people's funds or test against Polymarket or other venues' infrastructure
- Don't use the vulnerability beyond what's needed to demonstrate it

Once a fix is shipped, we're happy to credit the reporter in release notes unless they prefer to remain anonymous.

## Scope

This policy covers the source code in this repository. It does not cover:

- Third-party dependencies such as `py-clob-client` or `mcp` (please report those upstream first)
- Issues in user infrastructure caused by misconfiguration (for example exposing the API without `AUTH_ENABLED`)
- Vulnerabilities that require physical access to the system

## Supported versions

PolyBot is alpha software. Security fixes land on `main` and in the next tagged release; older releases do not receive backports.

## Bounty

We don't operate a bug bounty program. Valid findings are credited, but we don't offer monetary rewards at this time.
