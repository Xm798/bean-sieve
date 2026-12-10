# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Agent skills

### Issue tracker

Issues live in Linear, team Apps (`APP-123`), project Bean-Sieve, via the `linear` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

The five canonical roles: `needs-triage` and `wontfix` are the `Triage` and `Canceled` states, the other three are labels of the same name. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` + `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## Project Overview

Bean-Sieve is a rule-based statement importer and reconciler for Beancount. It parses bank/payment statements (Alipay, WeChat, credit cards, etc.), matches them against existing Beancount ledger entries, and generates pending entries for missing transactions.

## Development Commands

```bash
# Install dependencies
uv sync
uv sync --extra dev  # with dev dependencies

# Install git hooks
uv run pre-commit install

# Run tests
uv run pytest                      # all tests
uv run pytest tests/test_rules.py  # single file
uv run pytest -k "test_name"       # by name pattern
uv run pytest tests/test_examples.py --update-examples  # rewrite examples/*/expected.bean

# Linting and formatting
uv run ruff check src/ tests/ scripts/
uv run ruff format src/ tests/ scripts/

# Type checking
uv run pyright src/

# Regenerate synthetic statements in examples/<id>/ (all, or the given ids)
uv run --group examples python scripts/examples/generate.py [provider_id ...]

# CLI usage
uv run bean-sieve reconcile <files> -l <ledger> -o pending.bean
uv run bean-sieve parse <files> -f table
uv run bean-sieve suggest-rules -l <ledger>
uv run bean-sieve providers
uv run bean-sieve serve            # local web UI on 127.0.0.1:8765

# Docs site (Fumadocs + Next.js static export, run inside website/)
pnpm install
pnpm dev           # http://localhost:3000/bean-sieve
pnpm types:check
pnpm build         # static export to website/out/
```

## Architecture

### Data Flow

```
Statement Files → Provider.parse() → [Transaction]
                                          ↓
                 Provider.coverage() → coverage.select() → rows of overlapping files dropped
                                          ↓
Ledger → Sieve.load_ledger() → Sieve.match() → MatchResult
                                          ↓
                        RulesEngine.apply() → processed transactions
                                          ↓
                        BeancountWriter.format_result() → .bean file
```

### Core Components

- **`api.py`**: Public API layer. Entry point for CLI/GUI. `full_reconcile()` orchestrates the complete workflow.
- **`core/types.py`**: `Transaction` (Pydantic model) is the universal internal representation. `MatchResult` and `ReconcileResult` hold reconciliation outputs.
- **`core/sieve.py`**: `Sieve` engine matches statement transactions against ledger entries using fuzzy date/amount matching.
- **`core/rules.py`**: `RulesEngine` applies user-defined regex rules to map transactions to accounts.
- **`core/output.py`**: `BeancountWriter` generates valid Beancount syntax from processed transactions.
- **`core/suggest.py`**: `suggest_rules()` scans ledger history and auto-generates rules from high-frequency payee→account mappings.
- **`web/`**: `bean-sieve serve`. A stdlib `ThreadingHTTPServer` bound to `127.0.0.1` (a lock runs one reconciliation at a time) serves `index.html` (one self-contained page, no external requests) and `POST /api/reconcile`, which takes base64 statements as JSON, writes them to a temporary directory under their original names (detection reads them) and runs `full_reconcile`; `describe_result` turns the `ReconcileResult` into the CLI summary's categories plus the `pending.bean` text. Requests must carry a loopback `Host` (against DNS rebinding) and, if any, a same-origin `Origin`; the reconcile endpoint accepts only `application/json`, so a cross-site page cannot post to it without a preflight the server never grants.

### Provider System

Providers parse statement files into `Transaction` objects:

```python
from bean_sieve.providers import register_provider
from bean_sieve.providers.base import BaseProvider

@register_provider
class MyProvider(BaseProvider):
    provider_id = "my_provider"
    provider_name = "My Provider"
    supported_formats = [".csv", ".xlsx"]

    # For auto-detection
    filename_keywords = ["keyword_in_filename"]
    content_keywords = ["keyword_in_file_content"]

    def parse(self, file_path: Path) -> list[Transaction]:
        # Parse and return transactions
        ...
```

Shared helpers live in one place each; import them rather than re-adding a private copy. `providers/_tabular.py` holds the tabular parsing steps (encoding detection, header search, `header_columns` for a lowercased column index, cell decoding, `parse_stamp`, `CURRENCY_CODES` / `currency_code` for Chinese currency names, `ENGLISH_MONTHS` for English month abbreviations, …). `providers/_pdf.py` holds the PyMuPDF readers (`pdf_layouts`, `pdf_lines`, `pdf_page_lines` for the same lines grouped by page, `span_runs`, `first_page_text`, `pdf_text` for the plain text of every page, `pdf_cells` for each page's `PdfCell`s with their position and size, and `cell_lines` to group cells into lines after filtering them by position, as `capitalone_credit` does to keep a side column out of its table lines, and `word_lines` for a page's lines of `PdfWord`s cut at whitespace or narrow gaps, which a fixed-pitch body needs, grouped by the same rule as `cell_lines`). `providers/banks/_icbc.py` holds the reader of ICBC's 明细查询文件下载, which `icbc_debit` and `icbc_credit` share and tell apart by `icbc_detail_layout`, and the reader of their rotated history PDFs (借记账户历史明细 / 信用卡历史明细: `history_cells` for cells of any direction, `history_table` banding rows by x and columns by the nearest header, `join_wrapped`, `HISTORY_RANGE_RE`). `BaseProvider` provides `resolve_month_day(month, day, latest)` for year-less MM/DD rows (the latest such date on or before `latest`, 02/29 stepping back to a leap year; used by `cmb_credit`, `bocom_credit`, `hxb_credit` and `capitalone_credit`), `_decode_payload` for mail bodies (MIME charset, else the HTML `<meta>` charset; gb2312/gbk decoded as gb18030), `stamp_cycle` (statement periods plus the printed `STATEMENT_CYCLE`), `stamp_closing_cycle` (for a statement printing only its closing date; every statement of the instance is a candidate anchor, on a per-card provider only those sharing a card; used by `cmbc_credit`, `cncbi_credit`, `spdb_credit` PDFs, `hxb_credit` when only 账单日 is printed and `boc_credit`: the cycle starts after the previous statement of the run, see its docstring; it restamps on every call, so cycles hold once a run has parsed all its files) and `cycle_coverages` (one `Coverage` per card over the stamped cycle; `uncycled_span=True` also covers an unstamped card over its booked dates, as `spdb_credit`'s XLS export needs).

**Statement selection** (optional, override `coverage(file_path, transactions)`): returns one `Coverage` (account key, inclusive period, rows, `itemized`, `source`, `clip`) per account the file reports. `api._select_coverage` runs `core/coverage.py:select()` once on the parse output, before date filtering and hooks: within one provider and account, overlapping files compete and only one is adopted. `itemized=False` files never compete; whole-period files compete first, the lower index of `source` in the provider's `coverage_priority` winning (unlisted kinds rank last) and ties going to the earlier file on the command line; a loser is dropped for its whole period. `clip` sources (arbitrary-range exports) compete afterwards by the same order and keep only rows booked (`post_date or date`) outside every adopted period, so an export never displaces a statement. A merged statement emits one coverage per card. Count/total differences between two itemized overlapping files are reported as mismatches; `ReconcileResult.coverage` holds the selection and the CLI prints it. `reconcile --keep-overlap` skips the step. A provider without `coverage()` keeps every row; `bocom_credit` implements it from the printed cycle, `spdb_credit` from the PDF cycle (`stamp_closing_cycle`) with its XLS export ranked first, `cmb_credit` from the statement month, one coverage per currency account (mailed `statement` over PDF `reissue`, a mail without a transaction table `itemized=False`), `ccb_credit`, `cgb_credit` and `abc_credit` from the printed cycle, one coverage per card (mail `statement` over PDF `reissue`); `ccb_credit`'s online-banking CSV adds a clipped `export` per card over its booked span (`cycle_coverages(..., uncycled_span=True)`), ranked after both. `icbc_credit` covers each card for the printed cycle (mail `statement` over PDF `reissue`) and adds clipped `export`s ranked after both: the history PDF over its printed 起止日期, the online-banking 明细查询文件下载 (`.csv`/`.txt`, which prints no range) over the span of every row's booked date, 0.00 rows included. `cmbc_credit` emits one coverage per mail for the cycle ending on the printed statement date (`stamp_closing_cycle`), with zero rows for a mail without transactions; none when the date only comes from the file name (which also never anchors a neighbour's start) or the layout is unrecognised; a re-sent mail is indistinguishable from the original, so both are `statement` and the earlier file wins. `icbc_debit` adds a clipped coverage from each of its sources: the history PDF (source `history`) over its printed 起止日期 for the header card, ranked first, and the 明细查询文件下载 CSV (source `export`) over the span of its rows (`cycle_coverages(..., uncycled_span=True)`), so a PDF and a CSV, or two CSVs, over the same days list each row once; a lone CSV keeps every row. `cncbi_credit` emits one coverage per card (the HKD and RMB accounts share it) over the cycle ending on the printed Statement Date (`stamp_closing_cycle`), with zero rows for an account without transactions; a re-download is one source kind, so the earlier file wins. `cmbc_debit` covers the printed 起止日期 for its account, with zero rows for a statement without transactions (so it still displaces a same-period copy), and `source="partial"` (ranked after `statement`) when a page was skipped for its layout, so a complete copy wins whatever the order. `sofi_debit` covers the printed period once per account section of the file (Checking, Savings), with zero rows for a section without transactions. `capitalone_credit` covers the printed cycle for the page header's card and each section heading's card, with zero rows for a statement without sections. `wise` emits one clipped `export` per currency file over its rows' span (`cycle_coverages(..., uncycled_span=True)`), so of two overlapping exports of one currency the earlier file keeps the overlap. `lemfi` emits one clipped `export` per wallet currency over its rows' span (`cycle_coverages(..., clip=True, uncycled_span=True)`), since the CSV prints no range. `mybank_debit` covers the printed 明细区间 for its card as a clipped `export`, zero rows included; the range is read as half-open, so a midnight end stamp makes the day before it the last covered day.

Every registered provider needs a docs page `website/content/docs/providers/<id>.mdx` (sections: 账单下载方式, 支持的文件格式与识别方式 with `<ProviderFacts id="<id>" />`, 配置示例, 解析出的元数据字段, 已知限制, 输出样例 embedding `examples/<id>/` via `<include>`; copy `alipay.mdx` as the template). `website/scripts/export_providers.py` (run by `pnpm dev/build/types:check`) exports the registry facts to `website/generated/providers.json` (also category titles and detection facts such as `BaseProvider.CONTENT_HEADER_CHARS`, so `provider-facts.tsx` only renders data), UTF-8 copies of text example statements to `website/generated/examples/`, and the grouped sidebar `providers/meta.json` (支付平台 / 信用卡 / 借记卡, by module package; banks within a group follow `BANK_ORDER`: 中农工建交 first); it exits non-zero, and `tests/test_docs_providers.py` fails, when a provider has no page or a page has no provider.

**Lifecycle Hooks** (optional, override in provider):

- `pre_reconcile(transactions, context)` - transform before matching
- `post_output(content, result, context)` - append to output (e.g., settlement entries)

Both hooks run in first-seen order of the statement files. `post_output` runs once per provider in the run, receiving the whole output and passing it on to the next provider; it is dispatched from the statement paths, so a provider whose rows were all date-filtered still gets it. `pre_reconcile` runs once per provider that still has transactions, receiving that batch — or, when a provider is named explicitly, all of them. A `post_output` implementation that reads statement files must take them from `self.own_statement_paths(context)`, since `context.statement_paths` spans every provider in the run; it follows `context.provider_ids` (the run's actual assignment), so an explicitly named provider also owns files detection would not recognise.

`context.ledger_directives` holds every directive the ledger loaded, before the account and date filters, so a hook can read balances outside the reconciled window (`abc_credit` compares the card's balance at the cycle's end with the statement's); it stays empty when the hook runs without a ledger.

`context.parsed` maps each statement path to that file's parse output, captured before date filtering, hooks and rules run, so a hook can compare against the whole statement instead of re-parsing it. Amounts stay at their parsed values (the pipeline only changes them via `model_copy`); other fields are shared objects and may show later in-place edits.

`post_output` returns text by design: its only implementer emits a comment report, which no Beancount directive shape can carry. Directive formatting for hooks will be revisited when a second implementer needs real directives. A `post_output` that books an entry the ledger lacks appends a matching `Transaction` to `result.match_result.missing`, and an Extra ledger posting it recognises as settling a statement item moves to `matched`, so the CLI's counts show both (`abc_credit` does this for its 刷卡金 deduction); the CLI prints the counts after every hook has run.

### Configuration (bean-sieve.yaml)

```yaml
defaults:
  ledger: books/main.bean  # can be set here instead of CLI
  currency: CNY
  date_tolerance: 2

account_mappings:  # map payment methods to asset accounts
  - pattern: "建设银行信用卡"
    account: Liabilities:CreditCard:CCB

rules:  # map transactions to expense/income accounts
  - description: ".*瑞幸.*"
    target_payee: 瑞幸咖啡
    contra_account: Expenses:Food:Coffee

providers:
  hxb_credit:
    accounts:
      "1234": Liabilities:CreditCard:HXB
```

## 信用卡账单管理方式

| 管理方式 | 银行 | 特点 | 账户设置 |
| :--- | :--- | :--- | :--- |
| **按户管理** | 招商银行、民生银行、华夏银行、平安银行、浦发银行、北京银行、上海银行 | 信报、还款、积分按户**合并管理** | 一个账户 |
| **按卡管理** | 建设银行、广发 | 独立信报，**账单日合并**，**独立还款** | 按卡建账户 |
| **按卡管理** | 中信银行、光大银行、交通银行、农业银行、工商银行、兴业银行、中国银行、邮政储蓄 | 独立信报，独立账单，独立还款 | 按卡建账户 |

## Key Conventions

- **Privacy**: Code and comments must NOT contain any private account info (real account numbers, card numbers, personal data). Use generic examples only.
- **Test fixtures must be synthetic — NEVER copy from user-supplied files**: When writing tests for a provider, do NOT copy any field (date, amount, payee, description, summary, location, counterparty, account, order ID) from a user-provided sample file (anything under `~/Downloads/`, attached uploads, or files the user pasted/referenced). Even partially masked values (e.g. `支付宝-*张三`, real amounts paired with the user's actual dates) leak the user's data into the repo. Use clearly fake values: synthetic dates far from the real range (e.g. `2030-01-02`), round amounts (`10.00`, `20.00`), placeholder strings (`payee-a`, `loc-b`, `later-same-day`). Real-file content is for debugging only — it must never reach `tests/`.
  - **Build fixtures top-down from a synthetic template, never by editing a real failing row.** When a regression test comes from a real bug, reuse ONLY the structural shape that triggers it (e.g. "trans date carries a HH:MM time"); generate *every* value fresh. Editing the real row and keeping the fields that "look harmless" is the #1 leak vector — the harmless-looking field (a round amount like `10.00`, a generic description like `充电站消费`) is often the real transaction's actual value. A round amount is only safe if it does NOT coincide with any figure in the user's statement; if a chosen value matches a real figure, change it. The pre-commit PII scan will NOT catch this, because these fields are classified as non-sensitive — the only defense is not copying them in the first place.
- **Sensitive data check (pre-commit)**: Before completing any task and committing, MUST scan all changed/new files for sensitive information leaks — including but not limited to: real account numbers, card numbers, phone numbers, ID numbers, real names, addresses, transaction details from real statements, API keys/tokens. Any sensitive data found MUST be replaced with mock data or masked (e.g., `6222****1234`, `张*三`, `1390000****`). This applies to: source code, test fixtures, sample data, comments, commit messages, and PR descriptions.
- **Amount sign**: Expenses are positive, income is negative (in `Transaction.amount`)
- **Matching**: `Transaction.match_key` uses `order_id` if available, else `(date, abs_amount, card_suffix)`
- **Card filter**: `providers.<id>.card_filter.include` / `.exclude` drop statement rows by `card_last4` before coverage selection, date-range inference, hooks and matching. A dropped row produces no pending entry, does not constrain matching, and its card key is excluded from `Coverage` selection (`_select_coverage`) and `Extra` coverage (`ProviderConfig.filtered_accounts()` in `get_covered_ranges` / `get_covered_accounts`; non-card keys such as currency codes are kept, and an account still mapped to a kept card stays covered). `include` drops rows without `card_last4`, `exclude` keeps them, and `exclude` wins when both are set. `context.parsed` keeps the unfiltered parse, so `post_output` summaries still cover the whole statement; `abc_credit`'s `post_output` skips a statement whose own card the filter rejects (no summary, 刷卡金 entry or balance check).
- **Refund pair ignoring**: `defaults.ignore_refund_pairs` (default `false`) and per-provider `providers.<id>.ignore_refund_pairs` (unset = inherit) pair full refunds with their purchases inside `reconcile()` after `Sieve.match` and `RulesEngine`/`IGNORED` filtering, before `_apply_fixme_fallback` and `post_output` hooks (`api._ignore_refund_pairs`). Providers opt in via `BaseProvider`: overriding `is_refund(tx)`, setting `refund_by_tag = True` (matches `"refund"` tag), setting `refund_by_description = True` (searches `REFUND_DESCRIPTION_RE` in `original_description(tx)`, defaulting to `^(?:退货|退款)` and overridden with `^RETURN:` on `hsbchk_credit` and `退款` anywhere on `cmbc_debit` and `spdb_debit`), or declaring `refunds_netted = True` (`jd`, silences the unsupported warning). Other bank providers refine `is_refund`: `cmb_debit` matches transaction types (`metadata["type"]`) ending with `退款`, `cgb_credit` matches `退款`/`退货` in `metadata["trans_type"]`, `bocom_credit` requires `section == "payment"`, `ccb_credit` excludes `退税`, `icbc_credit` matches `退货`/`退款` types/summaries or negative `消费` summaries, `wise` flags a returned transfer (`metadata[IS_REFUND]`, `order_id` suffixed `:CREDIT`) and keys both rows on the transfer id, and `cmb_credit` PDFs and `cmbc_credit`'s sectioned template record `metadata[SECTION]` (`_section`), which `BaseProvider.is_refund` checks against the provider's `refund_sections` before any other rule. Optional `refund_key(tx)` enables exact pairing, `is_refunded(tx)` (`False` blocks fallback) tightens fallback pairing, and `refund_method(tx)` reads the statement `method` (`wechat` normalises `"/"` to empty while keeping `metadata["method"]`). Within `(provider, currency)`, `api._refund_account_key` keys rows by account and `card_last4`, or the statement `method` (`refund_method(tx)`) when no account was assigned: Pass 1 pairs rows sharing a non-None `refund_key` with equal booked amount, opposite sign, `purchase.date <= refund.date`, and matching `_refund_account_key` (allowing a refund whose statement left its payment method blank to pair with its keyed purchase); Pass 2 pairs unkeyed refunds (`is_refund(tx)` and `refund_key(tx) is None`) sharing `_refund_account_key` where `is_refunded(tx) is not False`. Ties pick the nearest preceding date, then statement order (`_row_seq`, preferring rows ordered before the refund on the same day), logging a warning naming the refund and chosen purchase when Pass 2 has multiple eligible candidates; each row pairs at most once. Paired rows are removed from `match_result.missing` and `result.processed`, recorded in `match_result.ignored_refund_pairs`, counted by the CLI, and emitted as a comment block by `BeancountWriter`; `_generate_balance_directives` still reads the full `transactions` list. Unsupported providers never pair and log a single warning per run only when `providers.<id>.ignore_refund_pairs` is explicitly `true`.
- **Dropped-row reporting**: Providers that track dropped statement rows set `BaseProvider.reports_drops = True` (`alipay`, `wechat`, `jd`, `abc_debit`), reset via `_reset_drops()` at the start of `parse()`, and record each skipped data row with `_record_drop(reason, raw, source_file, source_line, detail)` into `DroppedRow` using `DropReason` (`UNKNOWN_TX_TYPE` and `PARSE_ERROR`, where `reason.is_error` is `True`; deliberate filters `STATUS_FILTER`, `ZERO_AMOUNT`, `TYPE_FILTER`; and `IGNORE_RULE` for rows flagged with `metadata[IGNORED]` in `RulesEngine`). `api.parse_with_report()` returns `ParseResult(transactions, dropped_rows, unreported_providers)` without changing `parse_statement()` / `parse_statements()`, and `ReconcileResult` exposes `dropped_rows` (parse-stage drops plus `IGNORE_RULE` drops, excluding parse-stage drops of files wholly discarded by coverage selection; overlap drops stay in `coverage` only) and `unreported_providers`. The `reconcile`, `parse`, and `check` commands print per-reason counts when `dropped_rows` is non-empty, list each row's raw content and reason under `--verbose`, and note any `unreported_providers` so an absent section is not read as zero drops; `.bean` output is unchanged. Passing `--strict` to `reconcile`, `parse`, or `check` (and `strict=True` on `api.full_reconcile` / `api.parse_with_report`, raising `api.StrictDropError` before loading the ledger or writing `output_path`) lists every error-class dropped row (`DropReason.is_error`, i.e. `UNKNOWN_TX_TYPE` and `PARSE_ERROR`) to stderr and exits non-zero without writing `-o` output, while deliberate filters and `IGNORE_RULE` drops pass; `--strict` only covers providers with `reports_drops = True`.
- **Rebate top-up match**: An Alipay 信用借还 row whose combined method has a rebate-like segment after `&` (`红包|立减|优惠|补贴|满减`, e.g. `card&红包`) reports the gross amount and carries `_rebate_topup_match`. `Sieve` matches flagged rows after all other rows; a flagged row tries exact amounts first and only then a funding posting whose amount plus the ledger transaction's net rebate postings equals the row. Cross-statement dedup pairs every indirect row by exact amount first, then pairs each still-unpaired flagged row with the largest unused direct row of strictly smaller amount (same account, date and 5-minute rule). Purchases with combined methods already report the net card charge and keep exact matching. Rebate postings are those on an account listed in `defaults.rebate_account_prefixes` (default `["Income:Rebate:"]`) or on one of its sub-accounts, with any trailing colon ignored; `Config.rebate_account_prefixes()` also adds every configured `account_mappings[*].rebate_account`, `providers.*.rebate_income_account` and `defaults.rebate_account`, deduplicated in order.
- **Rebate posting**: a row carrying `metadata['rebate']` gets a rebate posting on the `rebate_account` of the `account_mappings` entry its `method` resolves to (`RulesEngine._apply_account_mapping`, whichever source placed the row's account), else on `defaults.rebate_account` (default `Income:Rebate:FIXME`).
- **Negate preset action**: `PresetRuleAction.negate` makes a row an inflow (`amount = -abs(amount)`), so a row the parser already made negative (an Alipay `收入` row) keeps its sign. `api._apply_negate_rules` applies it before matching, since the sign decides which postings a row can match; `RulesEngine` applies it again to the missing rows, which changes nothing for rows that went through matching.
- **Fees**: `Transaction.fee` is an unsigned charge taken out of the primary account alongside the transfer. The primary posting keeps `-amount`, the fee posts `+fee` to `metadata['_fee_account']` (set from `providers.<id>.fee_account`) or `defaults.fee_account` (default `Expenses:FIXME`), and the offsetting side gets `amount - fee`: an outflow sends the gross amount and the offsetting account receives it net, an inflow arrives net and the offsetting account sent it gross. A provider sets `fee`; it never folds the fee into `amount` on the paying side. `Sieve` also accepts an outflow's `amount - fee` as a fallback amount (after the exact amount, like `original_amount`), so ledgers that booked the transfer net still match. An exchange (`price_amount` / `price_currency`) with a fee follows the same rule: the account posts `-amount` without a price, the fee posts in `currency`, and the bought posting posts `price_amount` (signed like `amount - fee`) `@@ |amount - fee|` in `currency`; such an exchange goes through the general fee path with the account itself as the offsetting account, so posting metadata and a rebate posting apply like any other row; without a fee the writer keeps the price on the sold posting.
- **Extra exemption**: One statement row settles one two-sided transfer. An unmatched Assets/Liabilities posting is exempt from Extra when it is the offsetting posting of a matched posting of the same ledger transaction: another balance sheet posting (a different account, or the same account in a different currency) in the same coverage group whose amount in some currency negates the matched posting's amount in that currency within `amount_tolerance`, where a posting counts in its units currency and also at its Beancount weight: the total cost of a `{}` lot (also when it carries a price, as Beancount balances it), else the total price of `@` / `@@`. The two amounts carry opposite signs in that currency. When the two postings differ in units currency (an exchange or a lot trade), their sum may instead equal the negated total of the transaction's Expenses/Income postings in that currency (a fee or rebate booked beside the conversion); two postings of one currency must negate exactly, since an expense of any size balances such a transaction and a purchase looks the same as a fee. A conversion beside an Expenses/Income posting equal to its gap therefore settles too (`-700.00 CNY` / `50.00 USD @@ 350.00 CNY` / `Expenses:Fx 350.00 CNY`): that posting cannot be told apart from a fee. A currency exchange therefore settles in either direction: a matched `-700.00 CNY` posting exempts `100.00 USD @@ 700.00 CNY`, a matched priced posting exempts the plain posting, and a matched `-705.00 CNY` posting exempts `100.00 USD @@ 700.00 CNY` beside `Expenses:Fee 5.00 CNY`; a split payment's second funding posting has the matched posting's sign and stays Extra. Two foreign-currency postings pair through a shared price currency (`-100.00 USD @ 7.00 CNY` with `50.00 EUR @ 14.00 CNY`). A matched cash posting likewise exempts the lot it bought or sold (`10 STOCK {7.00 CNY}`, a sale's gain or loss counted as an Income/Expenses posting); that holding posting is the other side of the same settled trade. Each matched posting exempts at most one sibling, taken in posting order. `api._collect_covered_groups` puts all accounts of a statement-wide provider (`per_card_statement = False`) in one group and each account of a per-card provider in a group of its own; `Sieve.match(covered_groups=None)` treats `covered_accounts` as one group.
- **Statement period and ledger window**: `BaseProvider.assign_statement_periods(transactions, cycle)` gives each card the printed cycle joined with its rows' booked dates (`Transaction.booked_date`: `post_date or date`), so a row traded before the cycle that books it (an installment's original purchase date, a delayed settlement) leaves the period at the cycle, while a cycle a provider approximates (`cmb_credit`'s calendar month) still reaches the days its statement booked rows on. Without a cycle each card gets its own span: of booked dates when the provider sets `uncycled_export_is_statement = True` (its cycle-less file lists one billed cycle, so every row posts inside it: `cncb_credit`, `spdb_credit`), else of trade dates (a trade-dated history such as `hsbchk_credit`'s CSV may end with rows not yet posted, and `psbc_credit`, `cib_credit` and `bosc_credit` fall back to it when their printed period cannot be read). A provider with several sources picks per call with `by_booking=True`: `ccb_credit` keeps the trade-date fallback for its mail and PDF and gives its CSV export, which prints no range, each card's booked span. A provider that reads a posting date sets `Transaction.post_date` for this. `get_covered_ranges` turns the periods, and the periods of the run's adopted coverages (`api._coverage_scopes` pairs each provider with its rows and its adopted coverages, including providers whose adopted statements have no rows), into the per-account ranges that bound Extra: a coverage's account key places its period the way a row's `card_last4` does, so a statement without transactions still covers its account; a key the config does not list (`cmb_credit`'s currency) covers every configured account of a statement-wide provider and none of a per-card one, like a row with an unknown card. With an explicit `date_range`, only coverages overlapping it count. `--keep-overlap` adopts no coverage, so ranges then come from rows alone. Without an explicit `date_range`, `full_reconcile` loads the ledger over the span of every period (adopted coverages included) and every row date, widened by `date_tolerance`, so a row traded before its period still finds its ledger entry; Extra stays inside the periods, and `_bound_range_less_accounts` gives a covered account without a range of its own the span of the run's periods and of the dates of rows carrying none, or the explicit `date_range` when one is given.
- **Rows without a card on a shared account**: a provider whose rows without `card_last4` belong to one account sets `unkeyed_rows_share_account = True`: its file names no account or card (`boc_debit`, `cncbi_debit`, `hsbchk_debit`, `hsbchk_credit`), or the bank prints no card on account-level rows such as interest and rebates (`cmb_credit`), or a household statement leaves a row's card cell empty (`cmbc_credit`). Payment platforms key their config on the wallet and leave it False. When every `accounts` entry maps to the same account (one entry, or several card keys of one household account), `BaseProvider.sole_account()` returns it; `api._sole_accounts` collects these per run; `api._provider_account` gives it to rows without `card_last4`, so cross-statement dedup treats them as direct records and `_set_target_accounts` assigns it, while `get_covered_ranges` attributes their periods to it. `api._carry_sole_card_key` copies the key into `card_last4` when the config has exactly one entry and its key is four digits (a card suffix such as boc's `"1234"`), so rules, the card check in `Sieve` and the output see it; a label such as `"default"`, or one of several card keys, stays out of them. When the entries map to several accounts, those rows stay on `Assets:FIXME` and a warning per file names the count.
- **Row order**: `parse()` returns a file's rows in booking order, oldest first; a source listing newest first reads bottom-up or reverses (`boc_debit`, `cmb_debit`'s CSV, `cncb_debit`, `icbc_debit`'s CSV, `icbc_credit`'s 明细查询文件下载, `sofi_debit`, `wise`, `mybank_debit`). `api._stamp_row_order` stamps each parsed row with `_row_seq` = (index of its file on the command line, index in the parse output) before any step regroups rows, and `_generate_balance_directives` takes the balance of the last row by (`booked_date`, `time`, `_row_seq`), so rows booked at one moment follow their statement's order; a row without a sequence (created by a hook) sorts before the stamped rows of the same moment.
- **No run-date fallback**: parse output never depends on the day it runs. A provider that finds neither a printed date nor a file-name date to place its rows raises `ValueError` naming the file (`bocom_credit` without a statement period, `hxb_credit` without a period or file-name year, `cmbc_credit` without a printed statement date or file-name month).
- **Provider detection**: Checks extension first, then `filename_keywords`, then `content_keywords` (matched against the first 500 characters of a text file, or the first page of a PDF); a provider that overrides `_match_content` counts as having a content rule, so it needs no keywords to stop claiming every file with its extension
- **Rules priority**: Rules earlier in the YAML have higher priority
- **Internal metadata keys**: `Transaction.metadata` keys starting with `_` (named in `core/metadata_keys.py`) are bean-sieve internals and are never written to output, at either the transaction- or posting-level
- **`account_mappings` resolution**: All lookups live in `core/accounts.py` and take the first hit in YAML order, except that the two keyword resolvers first look for a pattern equal to the keyword (case-insensitive; `re.fullmatch` for the regex one) and only then fall back to their containment rule in YAML order, so keyword `零钱` resolves to a `零钱` mapping even when `零钱通` is listed first. Five rules coexist and must be picked by name, never merged: `resolve_by_method` (config `pattern` is a case-sensitive substring of `metadata['method']`; used by `api.py`), `resolve_by_method_ci` (same, case-insensitive; used by `RulesEngine` for `method` and for `contra_account_metadata_key` values), `resolve_by_bank_and_suffix` (a `bank(XXXX)` value is split, and config `pattern` must contain both the bank name and the 4-digit suffix, case-insensitive; used by `RulesEngine` as the fallback for `contra_account_metadata_key` values when `resolve_by_method_ci` misses, e.g. WeChat `零钱通转出-到bank(XXXX)` against a `bank储蓄卡(XXXX)` pattern), `resolve_by_keyword_substring` (preset `account_keyword` is a case-insensitive substring of `pattern`; used by `RulesEngine`), and `resolve_by_keyword_regex` (preset `account_keyword` is regex-searched against `pattern`, IGNORECASE; used by `api.py`). Direction matters: a generic method must not resolve to a card-specific pattern.
- **Formatting and linting**: MUST run `uv run ruff format`, `uv run ruff check`, and `uv run pyright src/` after modifying code, and fix all issues
- **Config sync**: When modifying `bean-sieve.example.yaml`, check if user's `bean-sieve.yaml` needs corresponding update. Also update JSON schema `bean-sieve.schema.json` if config structure changes.
- **Doc sync**: If code changes deviate from this CLAUDE.md, update this file accordingly
- **User docs**: The docs site lives in `website/` (pages in `website/content/docs/*.mdx`, published to GitHub Pages at `https://xm798.github.io/bean-sieve/` on push to master). When a change alters user-visible behaviour, CLI usage or config, update the matching page; README stays a short entry (intro, features, minimal install/usage, development commands) that links to the site, so feature docs go on site pages only. `website/` is excluded from the Python sdist/wheel.
- **LLM exports**: The site emits `/llms.txt`, `/llms-full.txt` and one Markdown file per page at `/llms.mdx/docs/<slug>/content.md` (static export has no rewrites, so there is no `/docs/<slug>.md`), which the "复制 Markdown" / "打开方式" page actions use. `lib/source.ts` builds them from the processed Markdown with `output: 'function'`: JSX in a page is rendered through `getMarkdownComponents()` (`components/mdx-markdown.tsx`), and a component without a Markdown form (one that never calls `asMarkdown()` from `fumadocs-core/server`) is kept as a JSX tag under its minified name. A new MDX component therefore needs a Markdown form there or an `asMarkdown()` call of its own, as `ProviderFacts` / `ProviderList` have. Links in the exports are rewritten to published `/bean-sieve/...` URLs.
- **Doc YAML snippets**: Every ```` ```yaml ```` fence in README.md and `website/content/**/*.mdx` carries one marker word after the language (other attributes such as `title="..."` may sit alongside): `config` (validated against `bean-sieve.schema.json` and loaded with `Config.from_dict`), `config-partial` (an excerpt: schema-validated with `required` skipped), or `not-config` (unchecked). `tests/test_doc_snippets.py` enforces this. The schema rejects unknown keys everywhere except the `providers` map (custom provider ids), so a new config field must be added to the schema before docs can use it.

## Test Structure

Tests use pytest with fixtures in `tests/conftest.py`. Sample data for providers is generated programmatically or uses minimal inline fixtures.

`examples/<provider_id>/` holds one golden example per provider: a synthetic statement file (any name, detected as that provider), `bean-sieve.yaml`, `ledger.bean`, and `expected.bean`. `tests/test_examples.py` runs `full_reconcile` on each directory and compares the output with `expected.bean` byte for byte, printing a unified diff on mismatch; the `; Date:` header is frozen to `2000-01-01 00:00:00` and the example directory prefix is stripped from Extra `; Source:` paths. Adding a directory adds a test case. The test also fails when a registered provider has no example directory or a directory names no registered provider, and validates each `bean-sieve.yaml` against the full `bean-sieve.schema.json` (provider pages embed it as a complete config). The example layout (reserved file names, statement listing) is defined once in `website/scripts/export_providers.py` and imported by the test. Statement files are built by `scripts/examples/generate.py` (one `@generator("<id>")` function per provider in `scripts/examples/gen_*.py`, shared eml/xls/xlsx/pdf writers in `_common.py`, deps in the `examples` dependency group); its output is deterministic, so regenerating an unchanged generator leaves the committed bytes alone. Examples without a generator (hand-written CSVs such as `wechat`) keep the committed file as the source of truth. After changing a statement or an intended output change, rerun with `--update-examples` and review the diff. Example values follow the synthetic-fixture rules above.
