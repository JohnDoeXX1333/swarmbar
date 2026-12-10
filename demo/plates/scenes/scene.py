#!/usr/bin/env python3
# Scene content for the Hyprland workspace plates (demo/plates/ws*.png).
# Launched in a mini-hypr realm as: kitty --config kitty.conf python3 scene.py <name>
# then captured, cropped to 1920x1040 and padded with a 40 px bar band.
# Synthetic terminal scenes for the Swarmbar demo plates. Pure ANSI output,
# no shell, no real data. Any key advances to the next stage.
import sys, os, termios, tty, time

E = "\x1b["
def c(code, s): return f"{E}{code}m{s}{E}0m"
fg = lambda hexs, s: c("38;2;%d;%d;%d" % tuple(int(hexs[i:i+2], 16) for i in (1, 3, 5)), s)
bold = lambda s: c("1", s)
TXT, SUB, DIM, FAINT = "#e8e3d8", "#c2bcb0", "#958f83", "#6f6a61"
AMB, RED, GRN, BLU, VIO, CYN, ORA, PNK = "#ffb02e", "#ff7a68", "#6dd492", "#82b1ff", "#c3a6ff", "#7fd4c1", "#f0a070", "#f29fc0"
t = lambda s: fg(TXT, s); s_ = lambda s: fg(SUB, s); d = lambda s: fg(DIM, s); f = lambda s: fg(FAINT, s)

def prompt(path, cmd=""):
    return fg(GRN, "dev@box") + f(" ") + fg(BLU, path) + fg(VIO, " ❯ ") + t(cmd)

def out(lines):
    sys.stdout.write("\x1b[2J\x1b[H\x1b[?25l" + "\n".join(lines))
    sys.stdout.flush()

def wait_key():
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        return os.read(fd, 1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)

def box(lines, color, width):
    top = fg(color, "╭" + "─" * (width - 2) + "╮")
    bot = fg(color, "╰" + "─" * (width - 2) + "╯")
    body = []
    for vis, raw in lines:
        body.append(fg(color, "│") + " " + raw + " " * max(0, width - 4 - vis) + " " + fg(color, "│"))
    return [top] + body + [bot]

# ───────────────────────── WS 2 · Claude Code ─────────────────────────
def claude(stage):
    L = [
        prompt("~/code/checkout-api", "claude"),
        "",
        fg(ORA, " ✻ ") + bold(t("Claude Code")) + d("  ·  ~/code/checkout-api  ·  branch fix/flaky-checkout"),
        "",
        fg(DIM, " > ") + t("The checkout e2e test fails about 1 in 5 runs on CI. Find out why and fix it."),
        "",
        fg(ORA, " ● ") + t("I'll reproduce it locally first, then look at the test and the cart service."),
        "",
        fg(GRN, " ● ") + bold(t("Bash")) + d("(npx vitest run test/checkout.e2e.ts --repeat 20)"),
        d("   ⎿  ") + s_("Tests  ") + fg(RED, "4 failed") + s_(" | ") + fg(GRN, "16 passed") + d(" (20)"),
        d("      ") + fg(RED, "AssertionError: expected 'pending' to be 'paid'"),
        d("      ") + d("at test/checkout.e2e.ts:88:31"),
        "",
        fg(GRN, " ● ") + bold(t("Read")) + d("(src/cart/finalize.ts)"),
        d("   ⎿  ") + s_("Read 142 lines"),
        "",
        fg(ORA, " ● ") + t("Found it. ") + s_("finalizeOrder() resolves before the payment webhook is persisted,"),
        "   " + s_("so the test sometimes reads the order while it is still ") + fg(AMB, "pending") + s_("."),
        "   " + s_("Fix: await the webhook write and poll with a bounded retry in the test."),
        "",
        fg(GRN, " ● ") + bold(t("Update")) + d("(src/cart/finalize.ts)"),
        d("   ⎿  ") + s_("Updated with ") + fg(GRN, "6 additions") + s_(" and ") + fg(RED, "2 removals"),
        d("      ") + f("41 ") + fg(RED, "-   void persistWebhook(evt)"),
        d("      ") + f("41 ") + fg(GRN, "+   await persistWebhook(evt)"),
        d("      ") + f("42 ") + fg(GRN, "+   await order.refresh({ timeoutMs: 2000 })"),
        "",
        fg(ORA, " ● ") + t("The lockfile is out of sync with node 22, so I need a clean install"),
        "   " + t("before rerunning the suite."),
        "",
    ]
    if stage == 0:
        W = 88
        L += box([
            (len(" Bash command"), bold(t(" Bash command"))),
            (0, ""),
            (len("   rm -rf node_modules && npm ci"), t("   rm -rf node_modules && npm ci")),
            (len("   Clean reinstall of dependencies"), d("   Clean reinstall of dependencies")),
            (0, ""),
            (len(" Allow: rm -rf node_modules && npm ci?"), fg(AMB, bold(" Allow: rm -rf node_modules && npm ci?"))),
            (0, ""),
            (len(" ❯ 1. Yes"), fg(AMB, " ❯ ") + t("1. Yes")),
            (len("   2. Yes, and don't ask again for npm ci"), s_("   2. Yes, and don't ask again for npm ci")),
            (len("   3. No, tell Claude what to do differently (esc)"), s_("   3. No, tell Claude what to do differently ") + d("(esc)")),
        ], AMB, W)
        L += ["", d("   [y/N] waiting for your reply")]
    else:
        L += [
            fg(GRN, " ● ") + bold(t("Bash")) + d("(rm -rf node_modules && npm ci)"),
            d("   ⎿  ") + s_("added 1,284 packages, audited 1,285 packages in 21s"),
            d("      ") + fg(GRN, "found 0 vulnerabilities"),
            "",
            fg(GRN, " ● ") + bold(t("Bash")) + d("(npx vitest run test/checkout.e2e.ts --repeat 20)"),
            d("   ⎿  ") + fg(AMB, "⠼ ") + s_("Running 20 iterations   ") + fg(GRN, "███████████████") + f("░░░░░░░░░░") + s_("  12/20"),
            d("      ") + fg(GRN, "✓ ") + s_("checkout > pays and marks the order paid ") + d("812ms"),
            d("      ") + fg(GRN, "✓ ") + s_("checkout > applies coupon before tax ") + d("644ms"),
            "",
            fg(ORA, " ✻ ") + fg(ORA, "Verifying fix… ") + d("(18s · esc to interrupt)"),
        ]
    out(L)

def devlog(stage):
    ts = lambda s: f("14:0" + s + " ")
    L = [
        prompt("~/code/checkout-api", "pnpm dev"),
        "",
        fg(GRN, " ▲ ") + bold(t("checkout-api")) + d(" dev server on ") + fg(BLU, "http://localhost:4100"),
        d("   watching src/ · 214 modules · ready in 612ms"),
        "",
        ts("4:12") + fg(GRN, "POST") + t(" /orders            ") + fg(GRN, "201") + d("  38ms"),
        ts("4:12") + fg(BLU, "GET ") + t(" /orders/ord_8f21   ") + fg(GRN, "200") + d("   6ms"),
        ts("4:13") + fg(GRN, "POST") + t(" /webhooks/stripe   ") + fg(GRN, "200") + d("  21ms"),
        ts("4:13") + fg(BLU, "GET ") + t(" /orders/ord_8f21   ") + fg(GRN, "200") + d("   5ms"),
        ts("4:31") + fg(GRN, "POST") + t(" /orders            ") + fg(GRN, "201") + d("  41ms"),
        ts("4:31") + fg(BLU, "GET ") + t(" /orders/ord_9a07   ") + fg(AMB, "200") + fg(AMB, "  status=pending"),
        ts("4:32") + fg(GRN, "POST") + t(" /webhooks/stripe   ") + fg(GRN, "200") + d("  19ms"),
        ts("4:48") + fg(GRN, "POST") + t(" /orders            ") + fg(GRN, "201") + d("  36ms"),
        ts("4:48") + fg(GRN, "POST") + t(" /orders            ") + fg(RED, "409") + fg(RED, "  idempotency key reused"),
        ts("5:02") + fg(BLU, "GET ") + t(" /health            ") + fg(GRN, "200") + d("   1ms"),
        ts("5:20") + fg(GRN, "POST") + t(" /cart/ct_31/coupon ") + fg(GRN, "200") + d("  12ms"),
        ts("5:21") + fg(BLU, "GET ") + t(" /cart/ct_31        ") + fg(GRN, "200") + d("   4ms"),
        "",
        d("   ↻ src/cart/finalize.ts changed, reloading"),
        fg(GRN, "   ✓ ") + d("reloaded in 88ms"),
        "",
        ts("6:40") + fg(BLU, "GET ") + t(" /health            ") + fg(GRN, "200") + d("   1ms"),
    ]
    out(L)

# ───────────────────────── WS 3 · editor + tests ─────────────────────────
def editor(stage):
    kw = lambda s: fg(VIO, s); fn = lambda s: fg(BLU, s); st = lambda s: fg(GRN, s); ty = lambda s: fg(AMB, s); cm = lambda s: fg(FAINT, s); nu = lambda s: fg(ORA, s)
    code = [
        kw("import") + t(" { db } ") + kw("from") + st(" '../db'"),
        kw("import") + t(" { persistWebhook } ") + kw("from") + st(" './webhooks'"),
        kw("import type") + t(" { Order, PaymentEvent } ") + kw("from") + st(" './types'"),
        "",
        cm("// Finalize an order once the payment provider confirms it."),
        cm("// The webhook write must land before callers read the order."),
        kw("export async function ") + fn("finalizeOrder") + t("(") ,
        t("  orderId: ") + ty("string") + t(","),
        t("  evt: ") + ty("PaymentEvent") + t(","),
        t("): ") + ty("Promise") + t("<") + ty("Order") + t("> {"),
        t("  ") + kw("const") + t(" order = ") + kw("await") + t(" db.orders.") + fn("get") + t("(orderId)"),
        t("  ") + kw("if") + t(" (!order) ") + kw("throw new ") + fn("Error") + t("(") + st("`unknown order ${orderId}`") + t(")"),
        "",
        t("  ") + kw("if") + t(" (order.status === ") + st("'paid'") + t(") ") + kw("return") + t(" order"),
        "",
        t("  ") + kw("await") + t(" ") + fn("persistWebhook") + t("(evt)"),
        t("  ") + kw("await") + t(" order.") + fn("refresh") + t("({ timeoutMs: ") + nu("2000") + t(" })"),
        "",
        t("  ") + kw("const") + t(" total = order.lines.") + fn("reduce") + t("("),
        t("    (sum, l) => sum + ") + fn("roundCents") + t("(l.unitPrice * l.qty),"),
        t("    ") + nu("0") + t(","),
        t("  )"),
        "",
        t("  ") + kw("return") + t(" db.orders.") + fn("update") + t("(orderId, {"),
        t("    status: ") + st("'paid'") + t(","),
        t("    total,"),
        t("    paidAt: ") + kw("new ") + fn("Date") + t("(evt.createdAt),"),
        t("  })"),
        t("}"),
        "",
        kw("function ") + fn("roundCents") + t("(v: ") + ty("number") + t(") {"),
        t("  ") + kw("return") + t(" Math.") + fn("round") + t("(v * ") + nu("100") + t(") / ") + nu("100"),
        t("}"),
    ]
    L = [fg(DIM, "  ") + fg(TXT, "\x1b[48;2;40;38;35m finalize.ts ") + "\x1b[0m" + d("  checkout.e2e.ts   webhooks.ts   types.ts"), ""]
    for i, ln in enumerate(code, 1):
        mark = fg(GRN, "▎") if i in (16, 17) else " "
        num = fg(AMB if i == 17 else FAINT, f"{i:>3} ")
        L.append(mark + num + " " + ln)
    L += [""] * 3
    L.append("\x1b[48;2;46;43;39m" + fg(TXT, bold(" NORMAL ")) + "\x1b[48;2;34;32;29m" + fg(SUB, "  fix/flaky-checkout  ") + fg(GRN, "+6 ") + fg(RED, "-2 ") + fg(DIM, "  src/cart/finalize.ts") + " " * 12 + fg(DIM, "ts  17:31 ") + "\x1b[0m")
    out(L)

def tests(stage):
    L = [
        prompt("~/code/checkout-api", "npx vitest --watch"),
        "",
        fg(GRN, bold(" DEV ")) + d(" v3.2.4 ") + fg(BLU, "~/code/checkout-api"),
        "",
        fg(GRN, " ✓ ") + s_("test/cart/total.test.ts ") + d("(12 tests) 38ms"),
        fg(GRN, " ✓ ") + s_("test/cart/coupon.test.ts ") + d("(8 tests) 21ms"),
        fg(GRN, " ✓ ") + s_("test/orders/idempotency.test.ts ") + d("(5 tests) 64ms"),
        fg(GRN, " ✓ ") + s_("test/webhooks/persist.test.ts ") + d("(7 tests) 112ms"),
        fg(GRN, " ✓ ") + s_("test/checkout.e2e.ts ") + d("(9 tests) 2.41s"),
        d("   ✓ ") + d("pays and marks the order paid"),
        d("   ✓ ") + d("applies coupon before tax"),
        d("   ✓ ") + d("rejects a reused idempotency key"),
        d("   ✓ ") + d("retries a slow webhook write"),
        "",
        s_(" Test Files  ") + fg(GRN, bold("5 passed")) + d(" (5)"),
        s_("      Tests  ") + fg(GRN, bold("41 passed")) + d(" (41)"),
        s_("   Start at  ") + t("14:06:52"),
        s_("   Duration  ") + t("3.02s") + d(" (transform 88ms, setup 0ms, collect 410ms, tests 2.64s)"),
        "",
        fg(GRN, bold(" PASS ")) + d(" Waiting for file changes..."),
        d("        press ") + t("h") + d(" to show help, press ") + t("q") + d(" to quit"),
        "",
        "",
        d(" ─────────────────────────────────────────────────────"),
        s_(" coverage  ") + d("src/cart") + "   " + fg(GRN, "94.1%") + "   " + d("src/orders") + "   " + fg(GRN, "88.7%"),
        s_("           ") + d("src/webhooks") + " " + fg(AMB, "79.3%") + "   " + d("src/db") + "       " + fg(GRN, "91.0%"),
    ]
    out(L)

# ───────────────────────── WS 4 · OMP + Agy ─────────────────────────
def omp(stage):
    L = [
        prompt("~/code/landing-v3", "omp"),
        "",
        fg(PNK, " π ") + bold(t("omp")) + d("  ·  landing-v3  ·  gpt-6-codex  ·  ctx 38%"),
        "",
        d(" task ") + t("Migrate Tailwind 3 to 4, touch nothing else"),
        "",
        fg(GRN, " ✓ ") + s_("read ") + t("package.json") + d(", ") + t("postcss.config.js") + d(", ") + t("tailwind.config.ts"),
        fg(GRN, " ✓ ") + s_("ran ") + t("npx @tailwindcss/upgrade --dry-run"),
        d("     ") + d("47 class renames · 3 plugin changes · 1 config rewrite"),
        fg(GRN, " ✓ ") + s_("edit ") + t("src/styles/globals.css"),
        d("     ") + fg(RED, "- @tailwind base; @tailwind components; @tailwind utilities;"),
        d("     ") + fg(GRN, '+ @import "tailwindcss";'),
        fg(GRN, " ✓ ") + s_("edit ") + t("31 components") + d("  shadow-sm → shadow-xs, ring → ring-3"),
        fg(GRN, " ✓ ") + s_("ran ") + t("pnpm build") + d("   ") + fg(GRN, "built in 4.8s"),
        "",
    ]
    if stage == 0:
        L += [
            fg(BLU, " ⠼ ") + s_("rewriting ") + t("tailwind.config.ts") + d(" to the CSS-first @theme block"),
            d("     ") + fg(BLU, "████████████████████") + f("░░░░░░░░") + d("  71%"),
            "",
            d(" ──────────────────────────────────────────────"),
            d(" tokens 41.2k in · 9.8k out   ·   12m 04s   ·   ") + fg(BLU, "working"),
        ]
    elif stage == 1:
        L += [
            fg(AMB, " ? ") + bold(t("Overwrite tailwind.config.ts?")),
            d("     ") + s_("The v4 config moves into ") + t("globals.css") + s_(" (@theme)."),
            d("     ") + s_("The old file will be replaced by a 6 line shim."),
            "",
            d("     ") + fg(RED, "- 84 lines") + d("   ") + fg(GRN, "+ 6 lines"),
            "",
            "   " + fg(AMB, bold("[y/N] ")) + d("waiting for your reply"),
            "",
            d(" ──────────────────────────────────────────────"),
            d(" tokens 43.0k in · 10.1k out   ·   12m 31s   ·   ") + fg(AMB, "needs input"),
        ]
    else:
        L += [
            fg(GRN, " ✓ ") + s_("write ") + t("tailwind.config.ts") + d("  84 → 6 lines"),
            fg(BLU, " ⠦ ") + s_("ran ") + t("pnpm build && pnpm test") ,
            d("     ") + fg(GRN, "✓ build 4.6s   ✓ 62 tests   ") + fg(BLU, "▸ visual diff 9/14"),
            "",
            d(" ──────────────────────────────────────────────"),
            d(" tokens 44.7k in · 10.6k out   ·   12m 52s   ·   ") + fg(BLU, "working"),
        ]
    out(L)

def agy(stage):
    rows = [
        ("next", "15.1.4", "15.3.0", GRN), ("react", "19.0.0", "19.1.2", GRN), ("typescript", "5.6.3", "5.8.4", GRN),
        ("eslint", "9.12.0", "9.27.0", GRN), ("vitest", "2.1.4", "3.2.4", AMB), ("@aws-sdk/client-s3", "3.682.0", "3.812.0", GRN),
        ("prisma", "5.22.0", "6.8.2", AMB), ("zod", "3.23.8", "3.25.4", GRN), ("pino", "9.5.0", "9.7.0", GRN),
        ("undici", "6.20.1", "7.10.0", AMB), ("turbo", "2.2.3", "2.5.4", GRN), ("@types/node", "22.8.1", "22.15.21", GRN),
    ]
    L = [
        prompt("~/code/infra", "agy"),
        "",
        fg(CYN, " ⋀ ") + bold(t("agy")) + d("  ·  infra  ·  gemini-4-pro"),
        "",
        d(" goal ") + t("Bump 47 deps, keep CI green"),
        "",
        s_(" package                    from        to          ci"),
        d(" ─────────────────────────────────────────────────────"),
    ]
    for name, a, b, col in rows:
        L.append(" " + t(name.ljust(26)) + " " + d(a.ljust(11)) + " " + fg(col, b.ljust(11)) + " " + (fg(GRN, "✓") if col == GRN else fg(AMB, "◐")))
    L += [
        d(" … 35 more"),
        "",
        fg(GRN, " ✓ ") + s_("batch 1/4 green  ") + d("lint · typecheck · unit"),
        fg(GRN, " ✓ ") + s_("batch 2/4 green  ") + d("lint · typecheck · unit · e2e"),
        fg(CYN, " ⠧ ") + s_("batch 3/4 ") + d("prisma 6 codemod, regenerating client"),
        "",
        d(" ──────────────────────────────────────────────"),
        d(" 21m 10s   ·   +212 -198 so far   ·   ") + fg(BLU, "working"),
    ]
    out(L)

# ───────────────────────── WS 7 · Codex ─────────────────────────
def codex(stage):
    L = [
        prompt("~/code/billing-svc", "codex"),
        "",
        fg(TXT, " >_ ") + bold(t("codex")) + d("  ·  billing-svc  ·  workspace-write"),
        "",
        d(" user ") + t("Add an orders.currency column, default EUR, backfill from invoices"),
        "",
        fg(VIO, " • ") + s_("Planned 3 steps"),
        d("   ") + fg(GRN, "✓ ") + s_("write migration ") + t("db/migrations/0042_orders_currency.sql"),
        d("   ") + fg(GRN, "✓ ") + s_("update ") + t("src/orders/schema.ts") + d(" and ") + t("src/invoices/backfill.ts"),
        d("   ") + fg(RED, "✗ ") + s_("run ") + t("pnpm db:migrate"),
        "",
        fg(VIO, " • ") + s_("Ran ") + t("pnpm db:migrate"),
        d("   │ ") + d("applying 0041_refund_events.sql ... ") + fg(GRN, "ok"),
        d("   │ ") + d("applying 0042_orders_currency.sql ..."),
        d("   │ ") + fg(RED, 'ERROR:  column "currency" of relation "orders" already exists'),
        d("   │ ") + d("CONTEXT:  ALTER TABLE orders ADD COLUMN currency char(3)"),
        d("   │ ") + d("         NOT NULL DEFAULT 'EUR'"),
        d("   └ ") + fg(RED, "exit 1"),
        "",
        fg(RED, bold(" ✗ Migration 0042 failed: column \"currency\" already exists")),
        "",
        fg(VIO, " • ") + s_("A manual hotfix on staging added the column last week."),
        d("   ") + s_("Options: make 0042 idempotent (ADD COLUMN IF NOT EXISTS) or"),
        d("   ") + s_("drop it and only backfill. Stopped so you can decide."),
        "",
        d(" ──────────────────────────────────────────────"),
        d(" 12m 18s   ·   3 files changed   ·   ") + fg(RED, "failed"),
    ]
    out(L)

def psql(stage):
    L = [
        prompt("~/code/billing-svc", "psql $STAGING_URL"),
        d("psql (17.2)"),
        "",
        fg(GRN, "billing") + d("=> ") + t(r"\d orders"),
        s_("                 Table \"public.orders\""),
        d("   Column    │     Type      │ Nullable │ Default"),
        d("─────────────┼───────────────┼──────────┼──────────"),
        t(" id          ") + d("│") + t(" uuid          ") + d("│") + t(" not null ") + d("│"),
        t(" customer_id ") + d("│") + t(" uuid          ") + d("│") + t(" not null ") + d("│"),
        t(" status      ") + d("│") + t(" text          ") + d("│") + t(" not null ") + d("│") + t(" 'pending'"),
        t(" total       ") + d("│") + t(" numeric(12,2) ") + d("│") + t(" not null ") + d("│") + t(" 0"),
        fg(AMB, " currency    ") + d("│") + fg(AMB, " char(3)       ") + d("│") + fg(AMB, "          ") + d("│") + fg(AMB, " 'EUR'"),
        t(" created_at  ") + d("│") + t(" timestamptz   ") + d("│") + t(" not null ") + d("│") + t(" now()"),
        t(" paid_at     ") + d("│") + t(" timestamptz   ") + d("│") + t("          ") + d("│"),
        "",
        fg(GRN, "billing") + d("=> ") + t("select count(*) from orders where currency is null;"),
        d(" count"),
        d("───────"),
        t("  1873"),
        d("(1 row)"),
        "",
        fg(GRN, "billing") + d("=> "),
    ]
    out(L)

SCENES = {"devlog": (devlog, 1), "claude": (claude, 2), "editor": (editor, 1), "tests": (tests, 1), "omp": (omp, 3), "agy": (agy, 1), "codex": (codex, 1), "psql": (psql, 1)}

if __name__ == "__main__":
    fn, n = SCENES[sys.argv[1]]
    stage = 0
    while True:
        fn(stage)
        try:
            wait_key()
        except Exception:
            time.sleep(3600)
        stage = min(stage + 1, n - 1)
