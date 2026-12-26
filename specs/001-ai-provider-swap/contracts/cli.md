# Contract: CLI (`aiswap`)

Typer + Rich. the CLI prints English (no `--locale` flag yet); errors to stderr, data to stdout; `--json` on list commands for scripts.

| Command | Purpose |
|---|---|
| `aiswap init` | Wizard: paths, locale, generate proxy token, first account, first pool (FR-014) |
| `aiswap serve [--no-jobs] [--port]` | Run gateway in foreground |
| `aiswap tray` | Tray icon + embedded serve |
| `aiswap service install` / `uninstall [--purge-keys]` | Autostart register/remove (R7); purge wipes keyring entries (AC-27) |
| `aiswap accounts add|list|edit|enable|disable|remove|verify` | Account CRUD (AC-2); add prompts for key (hidden input) → keyring |
| `aiswap groups list|set|remove|suggest` | One model across providers: `<name> --order label:model,label:model --aliases a,b` (AC-24/AC-3 style; the order replaces a pin under those names) |
| `aiswap pools list|set|remove|test` | `set <group> --order a,b,c --preferred a` (AC-3); `test` walks chain |
| `aiswap usage show [--month|--day] [--group] [--account] [--client] [--json]` | Aggregates (AC-9); prints recent swap notices (AC-25) |
| `aiswap caps list` | Every cap with its account (AC-8) |
| `aiswap caps set <id> --kind rpm\|daily_requests\|monthly_requests\|daily_usd\|monthly_usd --limit N [--on-breach demote\|disable]` | Cap an account: requests, or dollars for the usd kinds (`--limit 2` = $2); the account returns at once when the new cap no longer holds it |
| `aiswap caps remove <id> <kind>` | Take one cap off |
| `aiswap notifications list|read` | Center feed in terminal |
| `aiswap clients` | Print config snippets per installed tool + limitation matrix (AC-18) |
| `aiswap refresh` | Catalog refresh now (AC-11) |
| `aiswap update-check` | Release check (FR-020); the guided `update` is deferred (see tasks.md) |
| `aiswap doctor` | One-screen diagnostics (AC-15) |
| `aiswap export [path]` / `aiswap import <path>` | Non-secret backup (FR-019); import only adds what is missing |

Exit codes: 0 ok; 1 not found or unreadable input (a missing or invalid option exits 2); 2 state conflict (e.g. keyring unavailable, port busy); doctor failures exit 2 with per-check report.
