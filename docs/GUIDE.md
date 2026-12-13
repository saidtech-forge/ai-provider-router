# AI Provider Router (aiswap) — User Guide / دليل الاستخدام

One local endpoint in front of **all** your AI accounts. You pick the model once, mark your
preferred account, and the gateway walks your account list automatically — swapping on rate
limits, errors and timeouts, and notifying you on every swap. Your keys never leave your
machine (Windows Credential Manager); nothing is sent anywhere except the provider calls
you configure.

---

## 1. Install (one command, or the Windows installer)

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
- `aiswap accounts verify <id>` runs a cheap test call; enable/disable any account instantly. A new
  account is checked as it is added and is not routed while `unverified`. A provider the gateway
  cannot check stays unused: give it a URL with `aiswap accounts edit <id> --base-url URL`.
- `aiswap accounts edit <id> --label NAME | --base-url URL | --new-key` changes an account; `aiswap accounts disable <id>` takes it out of routing.
- `aiswap pools test <model>`, `aiswap usage show --day --account <label>`, `aiswap notifications list --unread`.
- `aiswap export backup.json` / `aiswap import backup.json`: keys are never in the file (enter each again), subscriptions are connected again, and nothing that already exists is changed.
- **Several accounts of the same provider** work: add as many keys as you like (two Claude keys,
  several OpenAI-compatible endpoints). Each has its own model list, so a model is routed to the
  accounts that list it, and a limit on one key moves the request to the next.
- **Subscription logins** are on the dashboard's Accounts page, in the **Subscriptions** panel
  (it shows each CLI, its version and whether it is signed in):
  - **ChatGPT / Codex plan** is built but **not working yet**: the browser approval succeeds and
    OpenAI returns a code, then OpenAI's token endpoint answers `invalid_grant` to every request
    shaped as its documentation describes (verified on two ports and four sign-ins). The flow is
    a preview on OpenAI's side; until they fix it or clarify, connecting fails with that message.
    When it works: click **connect ChatGPT**, approve in the browser
    tab that opens. This uses OpenAI's own "Sign in with ChatGPT" for open-source tools, with a
    separate login of its own, so your Codex CLI session is never read, refreshed or logged out.
    Add it again for another ChatGPT account. If its session ever expires, the account shows
    **sign in again**. ChatGPT usage counts against your plan's limits (Plus has a shared 5-hour
    limit), costs show as `$0` because the plan is flat, and when the plan limit is hit the
    gateway moves on to your other accounts and tries it again later.
  - **Claude Pro/Max plan, at your own risk.** Anthropic does not support plan logins through a
    gateway, and your Claude account could be limited or suspended. If you accept that, click
    **connect Claude** and tick the acknowledgement. How it works and what it costs:
    - Your **real `claude` CLI** serves each conversation, in an empty folder, with your hooks, plugins
      and personal `CLAUDE.md` off. The gateway never reads your login and never calls Anthropic's API
      with it.
    - **One live session per conversation.** Each new message of a conversation goes into the same
      running CLI, so nothing is replayed and the prompt cache keeps working: in tests each message
      took 1.1-1.8 s and the cached part grew with the conversation. A session waits 15 minutes for the
      next message; after that, after a gateway restart or when you edit an earlier message, the
      conversation is replayed once into a fresh session. One spare CLI is kept ready per kind of
      conversation, so a new chat skips the start-up.
    - **Agents work on the plan (tool relay).** When OpenCode, Cline or Claude Code send tools, the
      gateway offers those tools to the CLI; when Claude calls one, the call goes back to the app, which
      runs it as usual, and the result goes back to Claude. To the app the plan behaves like an API key.
    - **Images** reach Claude. **Effort**: the app's reasoning-effort setting (OpenAI
      `reasoning_effort`, Anthropic `output_config.effort` or a thinking budget) becomes the CLI's
      `--effort`. **Thinking** happens and its signature is passed on, but the CLI does not expose the
      thinking text for current models, so apps show a collapsed thinking block at most.
    - **Web search and fetch**: Claude may use its own web search and page fetch (they cannot touch
      files). Switch it off in **Settings** if you want Claude to use only your app's tools.
    - **Plan usage** shows on the account (5-hour and weekly windows, with reset times). A used-up
      window rests the account until its exact reset, and among your plans the one with the most room
      left is used first. Cost shows `$0` (flat plan).
    - **Updates sync by themselves.** The CLI updates itself; every 6 hours the gateway checks its
      version and, after a change, runs one small self-test (a tool round trip on haiku) and notifies
      you of the result (**check now** on the Claude card runs it on demand). New Claude models come in
      from your Anthropic key's model list daily, and any new model id the CLI reports is added within
      a minute; `opus`, `sonnet` and `haiku` always mean the newest of each.
    - **Extra Claude accounts:** run `claude setup-token`, sign in with that account, and paste
      the token in the connect dialog. It lasts a year, is saved in Windows Credential Manager and
      is only given to the CLI. Your normal Claude Code login is never touched.
    - Claude Code itself keeps using your plan directly; it does not need the gateway.
  - **Gemini (Google account) is not routed.** Google's terms call using Gemini CLI sign-in from
    other software a violation that can suspend the account. Add a Gemini **API key** instead.
- **Local servers (free):** pick **ollama** or **lmstudio** in the add dialog. The address is
  filled in (`http://localhost:11434/v1`, `http://localhost:1234/v1`) and no key is needed. Models
  you pull locally cost nothing; Ollama `:cloud` models are billed by Ollama and need credit on
  your Ollama account. Cloud models Ollama has retired are hidden automatically.
- **Free API tiers** (checked 2026-12-06; one account per provider, never extra accounts to get
  around limits, which these providers forbid): **Google AI Studio** (Gemini free tier; prompts may
  be used by Google and reviewed by people), **Groq** (about 1,000 requests/day per model),
  **OpenRouter** `:free` models (50/day, 1,000/day after one $10 credit purchase), **Cloudflare
  Workers AI** (10,000 Neurons/day; use **custom** with your account URL), **Z.AI** free
  `glm-4.7-flash`, **SambaNova** (20 requests/day, evaluation only). Pick them in the add dialog;
  the base URL is filled in.

## 4. Models — automatic routing

You never define routes. A tool just asks for a model by name; the gateway sends the request
to **every verified account whose catalogue lists that model**, cheapest to use first:

1. **Free and flat-rate accounts**: plan logins (Claude Max) and servers on this PC (Ollama,
   LM Studio).
2. **Pay-per-token accounts**, cheapest price for that model first.
3. Accounts whose price for that model is unknown.

If one account is rate-limited, out of quota or down, it moves to the next on its own and you
get a notification:

```
swap  glm-5.3: zhipu-main → zhipu-backup (rate_limit)
```

- The catalogue (which account offers which model) refreshes at startup and daily;
  `aiswap refresh` forces it.
- `GET /v1/models` lists exactly the models you can request, so a tool's model picker only
  ever shows routable names.
- A model no account lists returns a clear `404 model_not_found`. A mistyped model name never
  takes an account offline — only real account problems (rate limit, timeout, outage) do.
- Accounts you do not want used for routing: disable them (`aiswap accounts enable <id> --disable`
  or the dashboard toggle).

**Pinning (optional).** To force an order for one model — for example your subscription first
and the pay-as-you-go API only as a fallback:

```powershell
aiswap pools set glm-5.3 --order zhipu-main,zhipu-backup,or-glm
aiswap pools list
```

Dashboard: the **Pools** page shows pinned orders (reorder, remove, "test chain") and lists other
models your accounts offer, each with a **pin order** button.

**Tool calls** (what coding agents like Claude Code, opencode and Cline run on) pass through in
both the OpenAI and Anthropic protocols, streamed or not, including images and `count_tokens`.

## 5. Point your tools at it — automatically

**One command configures what it safely can**, and one undoes it. A backup is written before
every change, and rollback removes only the gateway's entries, so edits you made in between stay:

```powershell
aiswap configure all              # opencode + Continue
aiswap configure all --rollback   # take them out again
```

| Tool | Configure | Roll back |
|---|---|---|
| **OpenCode** | `aiswap configure opencode` adds an `aiswap` provider to your existing `opencode.jsonc` / `opencode.json` (the V1 format, which every OpenCode version reads). Every routable model appears as `aiswap/<model>`; restart OpenCode. When models are added or retired, the list is updated by itself (a notification tells you; restart OpenCode to see it). Session titles go to the [side-task model](#7-usage-spend-and-caps) instead of the session's model | `aiswap configure opencode --rollback` |
| **Claude Code** (CLI and VS Code extension), **per project** | `aiswap configure claude-code --project D:\path\to\project --model glm-5.3` writes `.claude/settings.local.json` and adds it to that project's `.gitignore`; reload the VS Code window, check with `/status`. Background tasks (titles, summaries) use the [side-task model](#7-usage-spend-and-caps); `--small-model none` keeps them on the main model | `aiswap configure claude-code --project D:\path\to\project --rollback` |
| **Continue** | `aiswap configure continue` appends a managed block to `~/.continue/config.yaml` | `aiswap configure continue --rollback` |
| **Cline / Roo / Kilo** | Manual (keys live in VS Code secret storage): provider "OpenAI Compatible", base URL `http://127.0.0.1:8787/v1`, your proxy token, any model id. `aiswap configure vscode` prints it | Switch the provider back |
| **ChatGPT desktop / Claude Desktop chat** | Not possible: their endpoints are hard-wired | — |

**Claude models in OpenCode, Cline and Claude Code** are served by your connected Claude plan
through the tool relay, with failover to your other Claude accounts and then to an API key. Claude
Code on its own already uses your plan directly and faster, so the gateway is most useful there for
other models (GLM, Kimi, DeepSeek…). That is why `configure all` skips Claude Code and
`claude-code` needs `--project` (or an explicit `--global`).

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

- Found keys are imported as `unverified` accounts (keyring-protected) and shown on the
  dashboard Accounts page. **An unverified account is never used for routing.** Verify it there
  (Accounts → verify) and it takes part in routing as soon as it lists a requested model; disable
  any account you do not want used.
- The dashboard **Accounts → "scan PC"** button runs the same scan.
- Subscription logins found on disk (ChatGPT/Codex, Claude Pro/Max) are never imported; the
  Subscriptions panel reports them and says what can be done (see section 3).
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

## 5b2. ChatGPT plan
Dashboard -> **Accounts** -> **Connect ChatGPT** shows a code; open the link it names, enter the
code, and the gateway finishes the sign-in on its own. Requests then go to OpenAI's Codex
backend under your plan. This is the path OpenAI documents for third-party tools; adding the
same ChatGPT account twice gains no quota (OpenAI revokes the older grant). Gemini plans stay
unsupported: Google's terms do not allow it.

## 5b3. One model across providers (groups)
The same model is often listed under different names: `claude-opus-5-5` natively, `anthropic/claude-opus-5.5`
on OpenRouter. A **model group** is one name with an explicit account order, and each entry carries the
name that account serves. Requests for the group name, or any alias, walk that order until one answers;
a quota or rate limit moves to the next entry and rests the first, exactly like a pin.

- Dashboard **Model groups**: approve a suggestion (names that differ only by vendor prefix or
  separators, on two or more accounts), reorder with the arrows, remove.
- CLI: `aiswap groups suggest`, then
  `aiswap groups set claude-opus-5-5 --order claude-max:claude-opus-5-5,openrouter:anthropic/claude-opus-5.5 --aliases anthropic/claude-opus-5.5`.
- Creating a group replaces any pinned pool under the same names. Different versions are never merged
  automatically; approve only what is truly the same model.

## 5c. The Clients page
The **Clients** page prints one pastable setting per tool (token filled in) and, for opencode,
Continue and Claude Code, sets the tool up itself: **set up** rewrites that tool's own config
after taking a backup, **restore original** puts its previous config back. Claude Code needs the
project folder. Custom groups: `aiswap groups set`.

## 5d. Claude Code account features (Remote Control, cloud review)
Claude Code sends every Anthropic request through its base URL, so a routed session carries its
account-channel traffic too. The router forwards everything it does not serve itself to
api.anthropic.com untouched — inference (/v1/messages) is routed through your pools, and
**/remote-control**, ultra/cloud review, the feature-flag service and future endpoints work as
when the CLI talks to Anthropic directly.
The account channel needs a credential: connect your Claude plan with a `claude setup-token`
(`aiswap accounts` → the plan flow, or run `claude setup-token` and add the account) and the
router injects that token for channel calls, exactly what the CLI itself would send. The proxy
token never leaves your machine. Without a setup-token, unauthenticated channel endpoints still
work; authenticated ones answer Anthropic's own 401.

### 5e. ChatGPT plan through your own Codex CLI (`codex` accounts)
The gateway can serve a ChatGPT plan entirely through your real, unmodified `codex` CLI — it is
only a router in front of it. Nothing about OpenAI is reverse-engineered and the gateway holds
no OpenAI credential: each account gets its own `CODEX_HOME` folder, you sign in there once,
and the CLI keeps and renews the login itself, exactly as it does anywhere else.

```powershell
# connect (creates the account and its own CODEX_HOME, then checks the login)
# dashboard: Accounts -> Subscriptions -> Codex CLI, or:
aiswap accounts add --provider codex --kind oauth_subscription --label codex-plan

# sign in inside that account's home (the connect answer prints the exact commands):
$env:CODEX_HOME = "<the printed codex-home folder>"
codex login --device-auth     # enter the code in the browser, done once

# check it:
aiswap accounts verify <label>
```

Every request for a `codex` account runs `codex exec --json` inside that home (read-only
sandbox, an empty temp folder, none of your personal plugins or MCP servers), streams the
answer back, and resumes the same Codex thread for follow-up messages. Your coding tool's
functions are offered to Codex as a local MCP server hosted by the gateway; when Codex calls
one, the turn pauses inside the live process, your tool runs in your project, and the answer
resumes — one `codex exec` process serves a whole tool round-trip. Plan usage arrives in the
normal usage view (tokens from `turn.completed`).

| | Anthropic plan | ChatGPT plan |
|---|---|---|
| Real CLI used | `claude` (Claude Code) | `codex` (Codex CLI) |
| Login lives in | the CLI (or a `claude setup-token`) | the CLI, in the account's `CODEX_HOME` |
| Multi-account | own `CLAUDE_CONFIG_DIR` per account | own `CODEX_HOME` per account |
| Your tools reach the model | MCP server hosted by the gateway | MCP server hosted by the gateway |
| Files touched by the CLI | none (temp folder, no hooks) | none (read-only sandbox, temp folder) |

The older ChatGPT path (device sign-in with tokens in the credential store) stays available for
machines without the Codex CLI; prefer the `codex` account when the CLI is installed.

### Tray controls
The tray menu holds the gateway's quick switches (FR-017): **Pause proxy** / **Resume proxy**
(paused requests get a clear 503 in both OpenAI and Anthropic shapes; the port keeps
listening), **Accounts** with a tick per account (untick disables at once; ticking runs the same
check as the dashboard before the account returns), **Check for updates** (the same report as
`aiswap update --check`), **Open dashboard** and **Quit**.

## 6. Run it

```powershell
aiswap serve              # foreground; dashboard at http://127.0.0.1:8787
aiswap service install    # or: auto-start with Windows + tray icon
aiswap service uninstall --purge-keys   # removes autostart + wipes saved keys
```

Tray icon: live status, open dashboard, quick account enable/disable. **Steady state is
zero commands** — swaps happen and are announced; you watch the dashboard when curious.

## 7. Usage, spend and caps

- **Dashboard → Usage**: requests, token counts, and failover counts per day/month and per
  account/model. **CLI**: `aiswap usage show --json`.
- **Dollar costs are estimates at the model's list price.** Prices come from the provider's own
  model list when it publishes them (OpenCode does, per model) and otherwise from LiteLLM's
  maintained price table (covers Claude and most GLM models). They are shown on the **Models**
  page per 1M tokens. A model with no known price is listed on the Usage page as *unpriced*. On a
  pay-per-token account its cost is then counted at the account's dearest known price (an upper
  bound, flagged `estimated`), so a spend cap still sees it; on a flat plan it costs nothing. A
  flat-rate plan (for example a coding plan) is billed monthly by the provider, so its per-token
  estimate is an API-equivalent value, not a charge. Rows where the provider did not report usage
  are flagged `estimated`. Cached input is charged once, at its cache price (an unpublished cache
  price counts as the normal input price).
- **Prompt caching saves real money on API keys.** Claude Code marks what may be cached; the gateway
  passes those marks to an Anthropic key (other providers cache by themselves and never see them).
  Measured: the same 9,700-token prompt cost $0.0012 uncached and $0.0001 from cache.
- **The cache lasts an hour, not five minutes** (Settings, on by default). Every mark the app sends
  asks Anthropic for the hour-long cache, so a coffee break does not throw the cache away. An
  hour-long write costs 2x the input price instead of 1.25x; a read costs the same 0.1x. The Usage
  page charges both writes at their real prices. Should Anthropic ever refuse the hour-long marker,
  the gateway makes the call again without it, switches the setting off and tells you.
- **Side tasks run on a cheap model.** OpenCode's session titles and Claude Code's background tasks
  used to run on your main model. `aiswap configure` now points them at the *side-task model*:
  the cheapest model on a flat-rate plan, then on a local server, then the cheapest pay-per-token
  one (the main model's own family first). Pick your own under dashboard → Settings → *model for
  side tasks*. OpenCode's compaction summaries stay on the session's model.
- **Identical answers are reused.** A request without tools that is exactly the same as one
  answered in the last 10 minutes (Settings → *reuse identical answers*; 0 switches it off) gets
  that answer back without a call: no tokens, cost `$0`, shown as `reused` on the Usage page.
  Cut-off answers are never reused, and a caller can ask for a fresh one with
  `Cache-Control: no-cache`.
- **Caps** (dashboard → Accounts → caps, `aiswap caps set <id> --kind daily_usd --limit 2`, or
  API): `requests / minute`, `requests / day`,
  `requests / month`, `spend / day (USD)` and `spend / month (USD)` (days and months are UTC).
  When a cap is hit the account is demoted or disabled (your choice) and you get an alert. **It
  returns by itself** when the window rolls over (checked every minute) and you get an alert.
  A spend cap is also checked *before* a request goes out: when the input's estimated cost would
  use up what is left, the account is skipped for that request (it is not switched off; a smaller
  request may still fit). Measured on 6 Dec: three 720,000-token requests cost about $9 in 20
  seconds.
  - A cap kind the gateway does not know (for example one saved by an earlier version of the
    dashboard) is shown as `not enforced` and never acts as a limit.
- **An account with no balance** (the provider answers "insufficient balance", "credit balance is
  too low", "insufficient quota"): it is shown on the Accounts page as *out of balance* with the
  minutes left, rests 30 minutes while other accounts serve the request, and is tried again by the
  next request after that. Recharge it and it comes back with no action; **retry now** forces it.

## 7b. Updating the provider engine
`aiswap update --check` says whether a newer LiteLLM exists and links its release notes;
`aiswap update` lists it, then upgrades in one go and reports providers it newly supports.
Quit the gateway first (tray > Quit): Windows cannot replace a loaded compiled module. A failed
upgrade puts the previous version back. The packaged exe updates through a newer setup file.

## 8. Model catalog (always current)

A refresh at startup and a daily job pull each account's model list into your local catalog
(Anthropic, OpenAI and OpenAI-compatible endpoints such as Z.AI or OpenRouter). Models are
routable the moment a verified account lists them; a model stays flagged **new** until you pin it.
`aiswap refresh` forces a refresh now.

The **Models** page sorts by name, accounts, price in, price out and context (click a column),
filters by capability, and shows for each model whether it **thinks** (reasoning), its
capabilities (tools, images, PDF, JSON output, web search) and what it is **best for**. All of it
comes from the providers' own model lists (Ollama's `/api/show` for Ollama), with LiteLLM's model
table filling gaps; a model nobody describes shows `—` rather than a guess.

## 8b. Start at login
`aiswap service install` registers a user-session entry on each desktop: HKCU Run on Windows
(no console window), a LaunchAgent on macOS, a systemd user unit on Linux. Never a system
service: the credential store belongs to your user. `aiswap service uninstall` removes it;
`--purge-keys` also wipes every stored key and the proxy token.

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
  Swaps are local — no other provider ever sees them. A ChatGPT plan connects only through
  OpenAI's sanctioned sign-in; a Claude plan is used only through your own `claude` CLI after you
  acknowledge the risk; Gemini plan logins are never used.
- `aiswap doctor` verifies database, keyring, accounts and catalog freshness.

## 11. Troubleshooting

| Symptom | Fix |
|---|---|
| Port already in use | `aiswap serve --port 8788`, or change it in dashboard → Settings |
| Tool gets 401 | Re-copy the proxy token (dashboard → Settings → copy) |
| Tool gets 404 model_not_found | No enabled account lists that model: check the name against `GET /v1/models`, or run `aiswap refresh` |
| 429 "all accounts cooling" | Everything is rate-limited; it recovers automatically (cooldowns) |
| `upstream stream interrupted (idle)` | The model was silent longer than Settings → timeouts → *idle* (300 s). Some servers hold back a whole tool call while they write it: measured on z.ai, a 9 KB edit arrived as one piece after 50 s of silence. The gateway now keeps the stream open and sends the app a keep-alive every 15 s meanwhile. If you lowered *idle*, raise it again |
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
- **التوجيه التلقائي:** الأداة تطلب اسم النموذج فقط، والبوابة تجرّب كل حساب يدعمه — وعند بلوغ
  أي حساب حدّ الاستخدام ينتقل النظام تلقائياً للحساب التالي ويُعلمك بالتغيير.
  لتثبيت ترتيب محدد لنموذج واحد (اختياري): `aiswap pools set glm-5.3 --order acc1,acc2`.
- **الأدوات:** وجّه أي أداة (opencode، Claude Code، إضافات VS Code) إلى
  `http://127.0.0.1:8787/v1` مع رمز الوصول — `aiswap clients` يطبع الإعدادات جاهزة.
- **الاستخدام والتكلفة:** لوحة التحكم أو `aiswap usage show` — تُسجَّل الرموز وعدد التبديلات.
  تقدير التكلفة بالدولار غير متاح بعد (أسعار النماذج لم تُحمَّل)، لذلك لا تعمل حدود الإنفاق
  اليومية والشهرية حتى الآن؛ أما حدّ الطلبات في الدقيقة فيعمل.
- **الخصوصية:** كل شيء محلي على جهازك؛ لا تُرسل بيانات لأي جهة خارج نداءات مزوّدي الخدمة أنفسهم.
- **مشاكل؟** `aiswap doctor` يفحص قاعدة البيانات ومخزن المفاتيح والحسابات والفهرس.
