# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.10.0] - 2026-12-19

### 新增

- `bean-sieve serve`：本地网页界面，上传账单即可对账
- 加密 PDF：`providers.<id>.pdf_password` 配置密码，或用 `--pdf-password`、`BEAN_SIEVE_PDF_PASSWORD`，终端里也可以直接输入
- 交通银行、工商银行、中国银行、招商银行信用卡：解析时与账单印出的汇总核对，对不上时报错
- 网商银行借记卡（`mybank_debit`）：账户收支明细 XLSX
- 微众银行借记卡（`webank_debit`）：客户交易明细表 PDF
- 东亚银行（中国）借记卡（`beacn_debit`）：个人交易明细、综合月结单 PDF
- 中银香港借记卡（`bochk_debit`）：综合月结单 PDF
- 建银亚洲借记卡（`ccbasia_debit`）：月结单 PDF
- 建银亚洲信用卡（`ccbasia_credit`）：月结单 PDF
- 工银亚洲借记卡（`icbcasia_debit`）：综合理财户口月结单 PDF
- 星展香港借记卡（`dbshk_debit`）：综合月结单 PDF
- 中信银行（国际）信用卡（`cncbi_credit`）：月结单 PDF
- SoFi 账户（`sofi_bank`）：Checking、Savings 月度对账单 PDF
- Capital One 信用卡（`capitalone_credit`）：月度账单 PDF
- N26 账户（`n26`）：月度对账单 PDF
- Revolut 账户（`revolut`）：对账单 PDF
- Wise（`wise`）：分币种余额账单 CSV
- Lemfi（`lemfi`）：交易明细 CSV
- 工商银行借记卡（`icbc_debit`）：新增借记账户历史明细 PDF
- 中国银行借记卡（`boc_debit`）：新增交易流水明细清单 PDF
- 中信银行信用卡（`cncb_credit`）：新增账单 PDF
- 中信银行（国际）借记卡（`cncbi_debit`）：新增综合月结单 PDF
- 汇丰香港借记卡（`hsbchk_debit`）：新增综合月结单 PDF
- 汇丰香港信用卡（`hsbchk_credit`）：新增月度账单 PDF

### 修复

- 输出：收款方、摘要、元数据含双引号或反斜杠时，生成的账本能被 Beancount 解析
- 输出：注释里的文字含换行符时仍写在同一行
- 规则建议、账户映射模板：值含引号或反斜杠时，生成的 YAML 能正确读回
- 京东、美团：按表头定位数据行，说明行数变化不再丢行；京东带引号且含逗号的字段不再错位
- 美团：解析失败和未知收/支的行计入丢弃行统计，`--strict` 可检出
- 交通银行信用卡：转分期消费的原额不再入账，只记每月分期扣款；「天使贷转分期」不再按消费重复计入
- 中国银行信用卡：外币明细段的交易按该外币入账
- 带 `order_id` 的账单行不再匹配到同一笔交易里其他账户的 posting
- 众安银行：PyMuPDF 2.x 下币种、正负号和余额读取正确；交易多的月结单也能识别；换汇后买入币种的余额断言正确
- 众安银行、汇立银行：没有交易的币种段也按账单期间检查 Extra
- 浦发银行借记卡：按表头文字定位各列，结果不再随 PyMuPDF 版本变化
- 中国银行信用卡：交易描述不再随 PyMuPDF 版本变化，折行描述按印刷顺序读出
- 使用 PyMuPDF 2.x 时不再提示 `fitz` 模块已弃用

### 其他

- PyMuPDF 最低版本升至 1.27

## [0.9.0] - 2026-12-04

### 新增

- 可用 Homebrew 安装：`brew install xm798/tap/bean-sieve`
- 支付宝：解析网页版导出的 UTF-8 交易记录 CSV
- CLI 与 API：`reconcile`/`parse`/`check` 新增 `--strict`，出现未知交易类型或解析失败的行时报错退出
- CLI：汇总中按原因显示被丢弃的行，`--verbose` 逐行列出
- 民生银行借记卡 Provider（`cmbc_debit`）：解析个人账户对账单 PDF
- 中信银行借记卡 Provider（`cncb_debit`）：解析交易明细 XLS，按表头内容识别
- 浦发银行借记卡 Provider（`spdb_debit`）：解析交易流水 PDF 回单
- 浦发银行信用卡：解析 PDF 账单；同月传入交易明细和 PDF 时只采纳交易明细
- 工商银行信用卡数据源（`icbc_credit`）：解析电子邮件账单、补发对账单 PDF 和历史明细 PDF，同一账单周期多份文件只采纳一份
- 交通银行信用卡：同一账单周期传入邮件账单与补发账单时只采纳一份，不再重复入账
- 招商银行信用卡：解析补发账单 PDF；同月邮件账单与补发账单同时传入时只采纳邮件
- 招商银行信用卡：邮件账单的美元账户段也会解析，记为 USD
- 建设银行信用卡：解析补发账单 PDF；同一账单周期邮件账单与 PDF 同时传入时只采纳邮件
- 广发银行信用卡：解析补发账单 PDF；同一账单周期邮件账单与 PDF 同时传入时只采纳邮件
- 民生银行信用卡：同一账单周期的原始与补发邮件同时传入时只采纳靠前的一份
- 农业银行信用卡：解析补发账单 PDF；同一账单周期邮件账单与 PDF 同时传入时只采纳邮件
- 汇立银行：`balance: true` 时按各币种的账户结余生成余额断言，交易带 `balance` 元数据
- 配置项 `fee_account`（`defaults` 和 `providers.<id>` 下均可设置）：账单里单列的手续费另记一条 posting，默认记到 `Expenses:FIXME`
- 规则条件 `metadata`：按交易的 metadata 字段做正则匹配，例如按 `counterparty_account` 区分借记卡转账的去向
- 建设银行信用卡：解析网银导出的交易明细 CSV
- 工商银行信用卡：解析网银下载的明细文件（`.csv`、`.txt`）
- **按卡号筛选**：新增 `providers.<id>.card_filter.include` / `.exclude`，适用于单份账单含多张卡（如主附卡合并账单）但只想对账其中部分卡的场景；在解析后、重叠账单选择与匹配前按 `card_last4` 丢弃账单行，同时把被过滤卡从 `Extra` 覆盖范围中排除。`include` 是白名单（无卡号的行也丢弃），`exclude` 是黑名单（无卡号的行保留），两者同时配置时 `exclude` 优先；`context.parsed` 仍保留整份账单的解析结果；农业银行信用卡的账单卡号被过滤时，不再输出该账单的核对报告和刷卡金抵扣分录

### 修复

- 支付宝：按列名行定位交易表，表头行数变动时不再丢弃交易，找不到列名行时报错
- 支付宝：`收入` 类型的退款、收益发放等流入行能与账本的流入分录匹配，不再重复生成分录并列为 Extra
- 支付宝：同一秒的交易只在同一文件、同一张卡内合并，合并后保留退款关联
- `parse -f json` 不再因金额类元数据报错，并输出 `links` 和换汇价格；输出到 stdout 时是合法 JSON，`Total` 行改到 stderr（`-f csv` 同理）
- 返利 posting 按支付方式取 `rebate_account`，不再受账户来源影响；兜底账户改为 `Income:Rebate:FIXME`，可用 `defaults.rebate_account` 配置
- 汇丰香港：表头大小写不同时也能解析，不再静默返回零行
- 交通银行、华夏银行信用卡：02/29 的交易在非闰年账单上能正确解析
- 交通银行、华夏银行、民生银行信用卡：取不到账单日期时报错，不再按运行当天猜测年份
- 带 `@@` 价格的换汇 posting 不再误匹配同日同额的外币付款，换汇的对应分录行也不再误报缺失
- 汇立银行：折成多行的交易详情不再串到下一笔；繁体月结单也能解析
- 汇立银行：各币种的承上结余加各行金额对不上账户结余时打印警告
- 汇立银行：卡消费的 `Transaction Date` 作为入账日，不再输出为 `transaction_date` 元数据
- 汇立银行：`transaction_type` 不再重复币种前缀（如 `HKD HKD Deposit interest`），英文里的括号也保留
- 汇立银行：2026-09 起首页的「GoSave 2.0」改为「Time Deposit」，改按 `Global Wallet Core Account` 和 `Money Safe` 识别
- `bean-sieve --version` 不再报 `'bean-sieve' is not installed`
- 中信、浦发信用卡没有账单周期的导出（浦发含读不到账单日的 PDF）按入账日确定对账范围，分期和延迟入账的交易日不再拉宽范围
- 中信银行借记卡：外币账户按币种解析；币种识别不了的文件打印警告后跳过，不再中断整次运行
- 中信银行借记卡：正序导出的明细也按入账顺序输出
- 金额、余额存为数值单元格的 XLS/XLSX 导出补齐两位小数（建行/平安/中信/兴业/交行/农行借记卡，中信/浦发信用卡，微信）
- 同一时刻入账的几笔交易，余额断言固定取账单入账顺序里最后一笔之后的余额
- 一期没有交易的账单也按它的账单周期检查，账本里这段时间的分录列为 Extra
- 民生银行信用卡：读不到卡号的行记到各卡共用的账户，不再是 `Assets:FIXME`
- 民生、浦发、华夏、中国银行信用卡：账单周期从同时传入的上一期账单日次日算起，改账单日后两期不再脱节或重叠
- 中国银行信用卡账单周期起点后移一天，不再与上一期重叠
- 换汇行带手续费时输出手续费 posting
- 民生银行借记卡：被分页截断的交易行接上下一页的续行；同一张卡起止日期重叠的对账单只采纳一份，缺页的排在完整的之后，没有交易的对账单也参与
- 账本里的换汇另带手续费或返现 posting 时，账单只出现一侧，另一侧的外币 posting 不再列为 Extra
- 账本里用 `{}` 记成本的买卖只有资金一侧出现在账单里时，持仓一侧不再列为 Extra
- 工商银行信用卡：本期只有 0.00 行或没有交易的卡也计入账单覆盖范围，折行的英文商户名在折行处补空格
- 农业银行信用卡：核对报告按币种分别比较消费，有美元交易的账单不再误报差额
- 农业银行信用卡：账本漏记刷卡金抵扣时，核对状态显示「⚠️ 待补刷卡金抵扣」并计入 Missing，不再显示平账；已记录的刷卡金算作 Matched，不再列为 Extra；核对报告比对账单周期末的账本余额与账单余额，账本多记时报差额
- 多家银行的中文币种名改用同一张对照表，补全澳门元、韩元、新西兰元等
- 信用卡账单含分期或延迟入账的行时，账单周期之前的账本分录不再列为 Extra
- 信用卡账单与无账单周期的账单一起对账时，后者在信用卡周期外的交易不再被丢弃
- 招商银行信用卡：PDF 里不印卡号的利息、返现等行记到各卡共用的账户，不再是 `Assets:FIXME`
- 招商银行信用卡：同一文件的警告只打印一次；找不到账单月份的邮件改为跳过，不再按当前月份处理
- 账本里的 `@@` / `@` 换汇只有一侧出现在账单里时，另一侧的外币 posting 不再列为 Extra
- 招商银行信用卡：解析表头为图片的旧版账单邮件，邮件账单月份按正文、账单周期和标题识别
- 农业银行信用卡：早期版式的邮件账单（GBK 编码）能解析出交易和核对报告，不再是 0 笔；核对报告新增「未读出」一行列出缺项，读不出账单周期时不再生成按当天日期的刷卡金分录
- 建设银行信用卡：境外交易按结算币种和金额入账，原币金额记在 `original_amount`，不再按原币记账
- 中信银行（国际）、汇丰香港储蓄账户：交易记到配置里唯一的账户，不再输出 `Assets:FIXME`，`balance: true` 会生成余额断言
- 汇丰香港信用卡：文件名不带卡号后缀时，交易记到配置里唯一的账户
- 中国银行借记卡：`accounts` 唯一的键是 4 位数字时才作为交易的 `card_last4`，其他名称不再出现在卡号元数据里
- 余额断言：按入账日取最后一笔的余额，币种取账单的余额币种
- 民生银行信用卡：退货和还款区段有多行时全部解析，不再只取第一行
- 民生银行信用卡：解析单表版式的旧账单邮件
- 民生银行信用卡：退货、还款行写入入账日 `posting_date`，并解析奖励返还区段
- 交通银行信用卡：解析 2017–2021 年旧版账单邮件，人民币金额统一记为 CNY
- 中国银行借记卡：解析 UTF-16 编码的 CSV 导出文件
- 中国银行信用卡：不再把浦发信用卡 PDF 识别为中行账单
- 中信银行信用卡：不再把中信借记卡 XLS 识别为信用卡账单
- 广发银行信用卡：识别主题只写「广发信用卡」的账单邮件
- 广发银行信用卡：解析 2024 年及更早的邮件账单，交易、币种和账单周期不再读错或缺失
- 广发银行信用卡：摘要里含「数字 币种 数字」的交易按行尾的金额和币种入账，读不出金额的交易行给出警告
- 建设银行信用卡：卡号格印成 `1234/扫码`、`1234/5678` 时按前四位识别卡号，原文记在 `card_cell`；`accounts` 和规则里按整格写的卡号要改成四位
- 建设银行借记卡：支持只有一列带符号「交易金额」的 9 列导出格式
- 农业、建设、兴业、平安银行借记卡：按文件内容识别账单，不再依赖银行默认文件名
- 微信支付：零钱提现的服务费单独记账，零钱按提现总额扣减；账本里按扣费后金额记的提现仍能匹配
- `bean-sieve.example.yaml`：App Store 改用资产账户，众安银行各币种共用一个账户，汇立银行去掉不起作用的 `balance: true`
- 余额为 0.00 时也生成余额断言
- 中国银行借记卡：同一天有多笔交易时余额断言不再取错行；移除复制表格保存的 CSV 格式，只支持网银下载的文件
- 建设银行信用卡：分期退货行不再入账
- 工商银行借记卡：不再把信用卡的明细下载识别为借记卡账单

## [0.8.0] - 2026-10-29

### 新增

- 配置项 `defaults.rebate_account_prefixes`：指定红包抵扣还款按总额匹配时计入的返利账户，默认 `["Income:Rebate:"]`；`rebate_account` 与 `rebate_income_account` 自动并入
- 外币交易的对方账户输出为 `原币 @@ 入账额`，涉及交通银行、浦发银行、广发银行信用卡

### 修复

- 招商银行、交通银行信用卡：境外交易金额取人民币入账金额，原币记入 `original_amount`；按原币导入的旧分录仍可匹配
- 广发银行信用卡：解析人民币、美元以外币种的交易
- 华夏银行信用卡：解析美元账户交易；账单月份优先取正文标题 `对账单(YYYY/MM)`
- 交通银行信用卡：支持日期为 YYYY-MM-DD 的新版账单
- 中国银行信用卡：合并账单中下一张卡的汇总不再混入上一张卡的交易
- 农业银行信用卡：刷卡金分录改用「本期调整金额」；重命名或显式指定数据源的账单也纳入核对报告
- 微信：解析 `零钱通转出-到XX` 与 `经营账户充值`
- App Store：交易日期按北京时间计；识别 `US$` 等带前缀的货币符号
- 支付宝：含红包抵扣的 `信用借还` 行可匹配银行卡与返利两条分录行合计等于账单金额的分录
- 预设规则：账户关键字优先匹配同名 pattern，`零钱` 不再误配到 `零钱通`
- Extra 判定：按户管理账单内的双向转账，匹配一侧分录行后，另一侧不再列为 Extra
- 借记卡：流水只覆盖本卡，同一数据源下其他卡的分录不再列为 Extra

### 其他

- Release workflow 升级到 `softprops/action-gh-release@v3`
- PyPI 发布改用 Trusted Publishing

## [0.7.0] - 2026-09-04

### 新增

- 规则：`target_payee: ""` 清除交易的 payee，原值记入 `original_payee`

### 修复

- 输出：无 payee 的交易省略空的 `""`
- 输出：`_` 开头的内部元数据键不再写入 .bean，生成的账本可通过 bean-check
- 多 Provider 对账时，每个 Provider 的 `post_output` 钩子都会执行，此前只执行第一个
- 账单周期按卡计算，延迟入账的交易只扩展所在卡的周期；涉及农业银行、上海银行、建设银行、广发银行、兴业银行、招商银行、民生银行、华夏银行、交通银行、邮储银行信用卡。Extra 结果可能变化
- Extra 判定按账户归属周期；同一账户配置多张卡时合并各卡周期
- 华夏银行、交通银行信用卡：仅含 MM/DD 的交易按账单周期推断年份，修正跨年与延迟入账行的年份

### 其他

- `ReconcileContext` 新增 `parsed` 字段，钩子可复用各账单的解析结果
- balance 指令格式化移入 `BeancountWriter.format_balance`
- `account_mappings` 解析逻辑集中到 `core/accounts.py`，行为不变

## [0.6.0] - 2026-07-29

### 新增

- 浦发银行信用卡 Provider（`spdb_credit`）：解析网银导出的 XLS 交易明细

## [0.5.0] - 2026-07-27

### 新增

- 歧义匹配诊断：一笔流水可匹配多个账本分录时给出提示，在输出中单列「Ambiguous matches」区块；由 `diagnostics.ambiguous_match` 控制，默认开启
- 美团 Provider（`meituan`）：按实付金额入账，订单原价记入 `order_amount`，退款打 `#refund` 标签
- 汇丰香港 Provider（`hsbchk`）：信用卡与借记卡
- 中信银行国际 Provider（`cncbi`）：借记卡
- 汇立银行数据源（`welab_debit`）：解析多币种电子月结单 PDF，换汇卖出与买入两条分录行分别输出，可与 `@@` 记法逐行匹配

### 修复

- `account_mappings` 改为单向子串匹配（`pattern` 包含于 `method`），泛化支付渠道不再误配到具体卡
- 支付宝：去除新格式退款订单号中的 `*REFUND` 标记，退款可关联原订单
- 支付宝：`交易关闭` 的交易仅在有配对退款时保留
- 支付宝：新增 `花呗还款` 预设规则，花呗分录行不再列为 Extra
- 农业银行信用卡：解析附属卡行（如 `1234附`）与卡号为空的账户级行；行解析失败时输出警告
- 中国银行信用卡：按交易日期分行，同日间距较近的多笔交易不再合并
- 兴业银行信用卡：解析带 `HH:MM` 时间的交易日期
- CLI：`extract-accounts` 改用 fzf 快捷键，Enter 选定，Esc 跳过，Ctrl-Q 退出并保留已选映射

### 其他

- Schema：`field_mapping` 移除 `transaction_status`
- README：更新交通银行网银入口链接

## [0.4.1] - 2026-04-29

### 修复

- 支付宝：`alipay_refund` 预设规则只作用于 `tx_type` 为 `收入` 或 `不计收支` 的交易，用户发起的退款不再被记为收入
- 民生银行信用卡：解析退货与还款区段
- 工商银行借记卡：交易按时间排序

### 其他

- CI 与 Release workflow 升级到 `astral-sh/setup-uv@v8.1.0`

## [0.4.0] - 2026-04-29

### 新增

- 元数据诊断：从支付宝、微信的 `method` 提取卡号后四位，校验多卡共用的账户，不一致时输出到 diagnostics 区块
- 配置项 `diagnostics.meta_check`（默认开启）与 `meta_check_accounts`

### 修复

- 中国银行信用卡：从 PDF 读取账单截止日期
- 输出：Extra 条目保留原始文本

### 其他

- 整理借记卡 Provider 的 import

## [0.3.1] - 2026-04-20

### 修复

- 京东：元数据键 `payment_method` 改为 `method`，与支付宝、微信一致，`account_mappings` 与 `extract-accounts` 可识别其支付方式

## [0.2.0] - 2026-04-06

### 新增

- `suggest-rules` 命令：根据账本历史生成 payee → account 规则建议
- README 添加 LINUX DO 社区链接

### 变更

- 移除 smart-importer 依赖

## [0.1.0] - 2026-04-06

首次发布。

### 新增

- 对账引擎：按日期、金额模糊匹配，支持跨账单去重、按卡对账与 Extra 计算
- 规则引擎：正则规则，支持优先级、收支方向条件、`contra_account` 与 `target_description`
- 支付宝、微信常见交易的预设规则
- 对账后生成 balance 指令

#### 数据源

- 支付平台：支付宝、微信支付、京东、App Store
- 信用卡：农业银行、中国银行、交通银行、上海银行、建设银行、广发银行、兴业银行、招商银行、民生银行、中信银行、华夏银行
- 借记卡：农业银行、中国银行、交通银行、建设银行、兴业银行、招商银行、工商银行、平安银行
- 按扩展名、文件名关键词与文件内容关键词自动识别

#### 命令行

- `reconcile`：解析账单并与账本对账
- `parse`：解析账单，输出表格或 JSON
- `providers`：列出可用数据源
- `export`：导出为 CSV 或 XLSX
- 交互式账户提取
- Shell 补全（bash、zsh、fish）
- 自动查找当前目录下的配置文件

#### 配置

- YAML 配置文件与 JSON Schema
- 账户映射：支付方式 → 资产账户，可指定返现账户
- 按数据源配置输出与 posting 元数据
- 可配置默认交易标记、时间排序与元数据字段

#### 输出

- 生成 Beancount 语法，使用 beanfmt 格式化，4 空格缩进
- Extra 条目附源文件链接
- Provider 生命周期钩子（`pre_reconcile`、`post_output`）

[0.10.0]: https://github.com/Xm798/bean-sieve/releases/tag/v0.10.0
[0.9.0]: https://github.com/Xm798/bean-sieve/releases/tag/v0.9.0
[0.8.0]: https://github.com/Xm798/bean-sieve/releases/tag/v0.8.0
[0.7.0]: https://github.com/Xm798/bean-sieve/releases/tag/v0.7.0
[0.6.0]: https://github.com/Xm798/bean-sieve/releases/tag/v0.6.0
[0.5.0]: https://github.com/Xm798/bean-sieve/releases/tag/v0.5.0
[0.4.1]: https://github.com/Xm798/bean-sieve/releases/tag/v0.4.1
[0.4.0]: https://github.com/Xm798/bean-sieve/releases/tag/v0.4.0
[0.3.1]: https://github.com/Xm798/bean-sieve/releases/tag/v0.3.1
[0.2.1]: https://github.com/Xm798/bean-sieve/releases/tag/v0.2.1
[0.2.0]: https://github.com/Xm798/bean-sieve/releases/tag/v0.2.0
[0.1.0]: https://github.com/Xm798/bean-sieve/releases/tag/v0.1.0
