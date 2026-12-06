# aiswap — User Guide / دليل الاستخدام

One local endpoint in front of **all** your AI accounts. You pick the model once, mark your
preferred account, and the gateway walks your account list automatically — swapping on rate
limits, errors and timeouts, and notifying you on every swap. Your keys never leave your
machine (Windows Credential Manager); nothing is sent anywhere except the provider calls
you configure.

---

## 1. Install (one command)

```powershell
cd "D:\AI agent Swaps"
.\setup.ps1
```

This installs dependencies, builds the dashboard, and registers the `aiswap` command
globally (`uv tool install`). Re-run it any time after code changes.

If your terminal blocks scripts once: `Set-ExecutionPolicy -Scope Process Bypass` first.

## 2. First run (5 minutes)

```powershell
aiswap init
```

The wizard asks for:
1. **Language** — English or Arabic (switchable later in the dashboard).
2. **Proxy token** — generated once; you paste it into your AI tools. Save it.
3. **First account** — provider (openai / anthropic / gemini / openrouter / groq / …),
   a label, your API key, and optionally a base URL (for OpenAI-compatible endpoints).
4. **First model group** — e.g. `gpt-5.1`; the account becomes the preferred entry.

## 3. Add more accounts (same provider? yes — as many as you want)

```powershell
aiswap accounts add --provider openai --label openai-2 --api-key sk-...
aiswap accounts add --provider openrouter --label or-main --api-key sk-or-... --base-url https://openrouter.ai/api/v1
aiswap accounts list
```

- Keys go straight into **Windows Credential Manager** — never into a file.
- `aiswap accounts verify <id>` runs a cheap test call; enable/disable any account instantly.
- Subscription logins (Claude Pro/Max, ChatGPT Plus, Gemini OAuth) are **planned (v0.2)** —
  they require a per-provider feasibility check first. The system tells you this honestly;
  nothing pretends to work.

## 4. Model pools — your swap sequences

Pick the model once, order the accounts:

```powershell
aiswap pools set glm-5.3 --order zhipu-main,zhipu-backup,or-glm
aiswap pools list
```

Now any tool asking for `glm-5.3` is served by `zhipu-main`; if it rate-limits, the gateway
**automatically** moves to `zhipu-backup`, then `or-glm`, and you get a notification:

```
swap  glm-5.3: zhipu-main → zhipu-backup (rate_limit)
```

Dashboard alternative: **Pools** page — drag to reorder, see suggestions from your catalog,
"Test chain" walks every account.

## 5. Point your tools at it — automatically

**One command configures everything it safely can** (backups are written before any change):

```powershell
aiswap configure all
```

| What it does | How |
|---|---|
| **Claude Code** — automatic | Writes `ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN` into `~/.claude/settings.json` `env` block (your existing settings preserved; backup saved) |
| **opencode** — automatic | Merges an `aiswap` provider into `~/.config/opencode/opencode.json` (`providers.aiswap`, OpenAI-compatible package); your pool names appear as models (`aiswap/glm-5.3`) |
| **Continue** — automatic | Appends a managed models block to `~/.continue/config.yaml` |
| **Cline / Roo / Kilo** — 30 s manual | They store keys in VS Code secret storage (not writable from outside): `aiswap configure vscode` prints the exact steps |
| **ChatGPT desktop / Claude Desktop chat** | Not possible — their endpoints are hard-wired (honest limitation) |

Individual commands: `aiswap configure claude-code`, `aiswap configure opencode`,
`aiswap configure continue`, `aiswap configure vscode`. Re-running is safe (updates in place).

## 5b. Scan your PC for credentials you already have

First run and every serve start **scan the PC** so you never re-type keys:

```powershell
aiswap scan              # import everything found
aiswap scan --dry-run    # just list what's found
```

Scanned sources: environment variables (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`,
`OPENROUTER_API_KEY`, `ZAI_API_KEY`, …), **opencode** `auth.json` (imports your existing
opencode provider keys with the right base URLs), **Codex** `auth.json` (API key when present),
**Claude** credentials (subscription logins are reported, not imported — see below).

- Found keys are imported as `unverified` accounts (keyring-protected, **never routed until
  you add them to a pool**) and shown on the dashboard Accounts page.
- The dashboard **Accounts → "scan PC"** button runs the same scan.
- Subscription logins found on disk (ChatGPT/Codex, Claude Pro/Max OAuth) are reported as
  `OAuth spike pending (v0.2)` — honestly gated, never silently imported.
- On this machine the scan finds your **zai / zai-coding-plan / opencode-go** keys from
  opencode and wires the Z.AI endpoints automatically.

Summary: original tools:

| Tool | Setting |

| Tool | Setting |
|---|---|
| **opencode** | custom provider, base URL `http://127.0.0.1:8787/v1`, your proxy token |
| **Claude Code** | `ANTHROPIC_BASE_URL=http://127.0.0.1:8787` + `ANTHROPIC_AUTH_TOKEN=<token>` |
| **VS Code (Cline/Roo/Continue/Kilo)** | Provider: OpenAI Compatible · Base URL `http://127.0.0.1:8787/v1` · Key: token |
| **Hermes / Multica agents** | their OpenAI-compatible base URL + token |
| **Generic / scripts** | `OPENAI_BASE_URL=http://127.0.0.1:8787/v1`, `OPENAI_API_KEY=<token>` |

**Honest limits:** ChatGPT desktop and Claude Desktop chat don't allow custom endpoints —
their chat models can't be swapped (Claude Desktop MCP integration is a later milestone).
**Automation:** `aiswap configure all` (section 5) does the safe ones for you.

## 6. Run it

```powershell
aiswap serve              # foreground; dashboard at http://127.0.0.1:8787
aiswap service install    # or: auto-start with Windows + tray icon
aiswap service uninstall --purge-keys   # removes autostart + wipes saved keys
```

Tray icon: live status, open dashboard, quick account enable/disable. **Steady state is
zero commands** — swaps happen and are announced; you watch the dashboard when curious.

## 7. Usage, spend and caps

- **Dashboard → Usage**: requests, tokens, estimated $ per day/month, per account/model,
  failover counts. **CLI**: `aiswap usage show --json`.
- **Caps** (dashboard → Accounts → caps, or API): per-account requests-per-minute,
  daily or monthly $ limit. When a cap is hit the account is demoted to last place or
  disabled (your choice) and you get an alert.
- Estimates come from bundled per-token prices; rows where the provider didn't report
  usage are flagged `estimated` so nothing silently undercounts.

## 8. Model catalog (always current)

A daily job refreshes each account's model list into your local catalog; brand-new models
appear flagged **new** on the dashboard and become routable once you map them into a pool.
`aiswap refresh` forces it now.

## 9. Languages

CLI and dashboard ship in **English and Arabic** (full RTL). Switch in the dashboard header;
the CLI follows the saved locale.

## 10. Security & privacy (what this product promises)

- All secrets only in Windows Credential Manager (oversized tokens are split automatically).
- Database, logs and dashboard live in `%LOCALAPPDATA%\aiswap` — your machine only.
- The endpoint binds to `127.0.0.1` and requires your proxy token; host checks reject
  anything non-local.
- Prompts and responses are **not** stored — only metadata (tokens, cost, latency, swaps).
- No telemetry, ever.
- **Provider respect:** official API shapes, standard headers, strict rate-limit compliance.
  Swaps are local — no other provider ever sees them. Note: consumer-subscription logins
  (when they arrive in v0.2) carry each provider's own terms; you acknowledge per account.
- `aiswap doctor` verifies database, keyring, accounts and catalog freshness.

## 11. Troubleshooting

| Symptom | Fix |
|---|---|
| Port already in use | `aiswap serve --port 8788`, or change it in dashboard → Settings |
| Tool gets 401 | Re-copy the proxy token (dashboard → Settings → copy) |
| Tool gets 404 model_not_found | Create the pool: `aiswap pools set <model> --order ...` |
| 429 "all accounts cooling" | Everything is rate-limited; it recovers automatically (cooldowns) |
| `doctor` shows keyring failure | Restart `aiswap serve` in your own user session (Credential Manager is per-user) |
| `aiswap` not found after setup | Reopen the terminal, or ensure `%USERPROFILE%\.local\bin` is on PATH |
| Dashboard blank | Rebuild SPA: `cd dashboard; npm run build` |

## 12. الدليل السريع (Arabic quick start)

```powershell
.\setup.ps1        # تثبيت وبناء كل شيء
aiswap init        # الإعداد الأول: اللغة، الرمز، أول حساب وقائمة التبديل
aiswap serve       # تشغيل الخدمة على http://127.0.0.1:8787
```

- **الحسابات:** `aiswap accounts add` — المفاتيح تُحفظ في Windows Credential Manager فقط.
- **قوائم التبديل:** `aiswap pools set glm-5.3 --order acc1,acc2` — عند حد أي حد استخدام
  ينتقل النظام تلقائياً للحساب التالي ويُعلمك بالتغيير.
- **الأدوات:** وجّه أي أداة (opencode، Claude Code، إضافات VS Code) إلى
  `http://127.0.0.1:8787/v1` مع رمز الوصول — `aiswap clients` يطبع الإعدادات جاهزة.
- **الاستخدام والتكلفة:** لوحة التحكم أو `aiswap usage show` — بالرموز والدولار مع تنبيهات
  الحدود الشهرية.
- **الخصوصية:** كل شيء محلي على جهازك؛ لا تُرسل بيانات لأي جهة خارج نداءات مزوّدي الخدمة أنفسهم.
- **مشاكل؟** `aiswap doctor` يفحص قاعدة البيانات ومخزن المفاتيح والحسابات والفهرس.
