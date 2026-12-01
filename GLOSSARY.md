# Bean-Sieve

Bean-Sieve reconciles bank and payment statements against a Beancount double-entry ledger, identifying recorded entries and generating journal entries for missing transactions.

## Language

### Accounting & Double-Entry

**Ledger（账本）**:
A Beancount double-entry accounting book made up of **Directive** records.
_Avoid_: 账簿

**Account（账户）**:
A named ledger category that records value increases, decreases, and balances (for example, `Assets:Bank:CMB` or `Expenses:Food:Coffee`). 科目 is a standard Chinese accounting synonym, not an error; this project standardizes on 账户 to match Beancount's *Account*.
_Avoid_: 科目 (synonym, avoided for consistency), 帐户 (variant character)

**Balance Sheet Account（资产负债表账户）**:
An **Account** under `Assets`, `Liabilities`, or `Equity`. In Bean-Sieve **Reconciliation**, the reconciled balance sheet accounts are specifically `Assets` and `Liabilities`.
_Avoid_: 余额表, 余额表账户, 余额表分录

**Offsetting Account（对方账户）**:
The counterpart **Account** balanced against the primary funding account in a **Journal Entry** (such as an expense, income, or transfer destination account). 对方科目 is a standard Chinese accounting synonym, avoided here only for consistency with **Account**; in English accounting standards, *contra account* specifically means a valuation account that reduces a related account (such as Accumulated Depreciation), and the YAML key `contra_account` is retained only for configuration compatibility.
_Avoid_: 对方科目 (synonym, avoided for consistency), 备抵账户; in English prose, avoid using *contra account* to mean offsetting account

**Transaction（交易）**:
An underlying economic event or movement of funds (such as a purchase, refund, transfer, or currency exchange).

**Journal Entry（分录）**:
A complete, balanced double-entry record of a **Transaction** in a **Ledger**, consisting of a header (date, **Counterparty**, **Narration**) and two or more **Posting** lines. Beancount syntax calls this directive a `Transaction`.
_Avoid_: Using 分录 to refer to a single **Posting**; mixing 条目 and 记录 interchangeably with 分录

**Posting（分录行 / `posting`）**:
A single line within a **Journal Entry** that specifies one **Account** and its signed amount (with optional **Cost** or **Price**). Chinese prose may use 分录行 or keep `posting`. Qualify by role when needed: funding posting（资金分录行）, offsetting posting（对应分录行）, fee posting（手续费分录行）, rebate posting（返利分录行）. Distinct from the banking action of *posting* (入账) in **Posting Date**.
_Avoid_: leg, fund leg, rebate leg, card leg, opposite leg, 腿, 卡腿, 资金腿, 返利腿, 余额表分录, 付款方

**Directive（指令）**:
A top-level statement in a **Ledger**, such as a **Journal Entry**, **Balance Assertion**, account opening, or account closing.

**Balance Assertion（余额断言）**:
A **Directive** asserting that an **Account** holds an exact balance at the start of a given date.
_Avoid_: 平衡断言, `balance` 断言 (use `balance` 指令 when referring to syntax)

**Counterparty（交易对方）**:
The other party to a **Transaction**—a merchant, individual, employer, or financial institution—regardless of payment direction. Beancount syntax and configuration name this field `payee`, though *payee* strictly means a recipient.
_Avoid_: 收款方 (contradictory for inflows such as transfers in, salaries, and refunds)

**Narration（摘要）**:
The short descriptive text in a **Journal Entry** header explaining the **Transaction**.
_Avoid_: 旁白

**Fee（手续费）**:
A service charge levied by a bank or payment platform alongside a **Transaction**, recorded as a separate fee **Posting**.

**Rebate（返利）**:
Cashback, promotional discounts, or card credits earned on a **Transaction** or repayment and recorded to a rebate income **Account**. Channel-specific names (such as 微信立减优惠 or 农行刷卡金) may be quoted as examples, while the accounting concept is 返利.

### Currency & Valuation

**Currency（币种）**:
The monetary unit of an amount, expressed as an ISO 4217 code (such as `CNY`, `USD`, or `HKD`).
_Avoid_: 货币 (when referring to the currency attribute of an amount or account)

**Original Currency / Original Amount（原币 / 原币金额）**:
The **Currency** and amount in which a foreign-currency **Transaction** originally occurred.

**Billing Currency / Billing Amount（入账币种 / 入账金额）**:
The **Currency** and converted amount posted by the financial institution to the **Statement** or **Account** (also known as settlement currency / settlement amount，结算币种 / 结算金额).

**Cost（成本）**:
The acquisition cost basis recorded on a **Posting** for an asset **Lot** (Beancount `{}` notation).

**Price（价格 / 汇率）**:
The unit or total conversion rate recorded on a **Posting** for a currency exchange or priced trade (Beancount `@` / `@@` notation).

**Lot（批次）**:
A distinct holding of an asset tracked by its acquisition **Cost** or date.

### Statements & Institutions

**Statement（账单）**:
A periodic billing statement, monthly statement, or exported transaction history issued by a bank or payment platform. Depending on issuer format, multi-card statements may be a combined statement（合并账单）or separate-card statements（分卡账单）—a format choice independent of **Account-Level Billing** vs **Card-Level Billing**.

**Statement Transaction（账单交易）**:
A single **Transaction** row parsed from a **Statement**.

**Reissue Statement（补发账单）**:
A historical **Statement** re-generated or re-sent by a financial institution (typically as a PDF).
_Avoid_: Mixing 补发 PDF 账单, PDF 补发账单, and 正本 inconsistently

**Transaction Date（交易日）**:
The date on which a **Transaction** actually occurred.

**Posting Date（入账日）**:
The date on which a financial institution posts a **Transaction** to an **Account** or **Statement** (as opposed to *pending* / 待入账); falls back to **Transaction Date** when the **Statement** does not report one. Here *posting* is the banking action of booking a transaction, distinct from a ledger **Posting** line. 过账 is the standard accounting translation of posting to a ledger and 记账日 appears on bank headers—neither is wrong, but 入账日 is preferred here to fit card statements and avoid colliding with user bookkeeping.
_Avoid_: 记账日 (except when quoting a bank's column header), 过账日 (synonym, avoided for consistency)

**Billing Cycle / Statement Period（账单周期）**:
The inclusive date span covered by a **Statement**: *Billing Cycle* for a recurring credit card cycle ending on its **Statement Date**, and *Statement Period* for any statement's date span.
_Avoid_: Statement Cycle, 账期 (in commerce, 账期 means a payment credit term)

**Statement Date（账单日）**:
The closing date on which a **Billing Cycle** ends and the **Statement** is issued (also *Closing Date*).

**Debit Card（借记卡）**:
A bank card linked to a deposit or savings account.
_Avoid_: 储蓄卡 (except when quoting a payment platform's raw payment method label)

**Credit Card（信用卡）**:
A revolving-credit bank card billed by **Billing Cycle**.

**Account-Level Billing（按户管理）**:
A credit card accounting model in which all cards under one issuing bank share a credit limit, balance, and repayment account, typically mapped to a single liability **Account** in the **Ledger**.
_Avoid_: 一份账单包含名下所有卡 (conflates accounting model with statement format)

**Card-Level Billing（按卡管理）**:
A credit card accounting model in which each card is accounted for and repaid independently and mapped to its own liability **Account** in the **Ledger**, even when the bank issues a combined statement（合并账单）listing multiple cards.
_Avoid_: 每张卡单独一份账单 (conflates accounting model with separate-card statements)

**Provider（数据源）**:
An adapter that detects and parses **Statement** files from a specific bank or payment platform. Use 数据源 in Chinese prose; use `provider` when referring to configuration keys or CLI identifiers.
_Avoid_: Mixing Provider, provider, and 数据源 arbitrarily in Chinese prose

### Reconciliation & Rules

**Reconciliation（对账）**:
The process of comparing **Statement Transaction** records against existing **Ledger** **Posting** lines to verify consistency (accounting *Bank Reconciliation*). In accounting, differences are *reconciling items*（未达账项：银行已记而账本未记、账本已记而银行未记）or recording errors; **Matched**, **Missing**, and **Extra** below are Bean-Sieve's own reconciliation statuses rather than formal accounting terms.

**Reconciliation Scope（对账范围）**:
The set of **Balance Sheet Account** records and inclusive date spans checked during **Reconciliation**; **Ledger** activity outside this scope is not evaluated for **Extra** items.
_Avoid_: 覆盖范围 (reserve 覆盖 for **Statement Selection**)

**Matched（已匹配）**:
A Bean-Sieve **Reconciliation** status indicating that a **Statement Transaction** corresponds to an existing **Ledger** **Posting** with consistent date, amount, and direction.

**Missing（账本缺失）**:
A Bean-Sieve **Reconciliation** status indicating that a **Statement Transaction** has no corresponding **Posting** in the **Ledger** (bank-recorded, book-unrecorded) and requires generating a new **Journal Entry**.

**Extra（账本多余）**:
A Bean-Sieve **Reconciliation** status indicating that a **Balance Sheet Account** **Posting** within the **Reconciliation Scope** has no matching **Statement Transaction** (for example, an item in transit / 未达账项, a duplicate entry, or a misclassified account).
_Avoid_: Mixing 报 Extra, 报为 Extra, and 列为 Extra inconsistently

**Offsetting Posting Exemption（对应分录行免报多余）**:
The **Reconciliation** rule that when a **Journal Entry** contains two offsetting **Balance Sheet Account** **Posting** lines within the same covered group (such as an internal transfer, currency exchange, or security trade), matching one **Posting** exempts the offsetting **Posting** from being flagged as **Extra**.

**Refund Pair（退款对）**:
A **Missing** purchase **Statement Transaction** and its matching full refund on the same **Provider**, **Account**, and **Billing Currency** whose **Billing Amount** values net to zero; when `ignore_refund_pairs` is enabled, both are omitted from generated **Journal Entry** output.

**Statement Selection（重叠账单选择）**:
The process of adopting one **Statement** and excluding overlapping rows from lower-priority **Statement** files for the same **Account** and period. When two itemized sources disagree on transaction count or total over their overlap, a **Discrepancy（差异）** is reported.
_Avoid_: 对手, 占住, 抢走

**Rule（规则）**:
A user-defined mapping that assigns an **Offsetting Account**, normalizes **Counterparty** or **Narration**, or adds tags to **Missing** transactions matching specified conditions.

**Preset Rule（预设规则）**:
A built-in **Rule** provided by Bean-Sieve for recurring transaction patterns of a **Provider**.
_Avoid_: 预置规则
