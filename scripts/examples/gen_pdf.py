"""PDF statements drawn with PyMuPDF."""

import re
from datetime import date, timedelta
from decimal import Decimal
from itertools import accumulate, pairwise
from pathlib import Path

import pymupdf
from _common import PdfPage, generator
from gen_sheets import cncb_credit_xls, spdb_credit_xls


@generator("boc_credit")
def boc_credit(out_dir: Path) -> None:
    pdf = PdfPage(font_size=9)
    pdf.put(30, 40, "中国银行信用卡账单", 14)
    pdf.put(30, 70, "Payment Due Date / Statement Closing Date")
    # Due date then closing date on one line, as the real summary prints them.
    pdf.put(30, 90, "2030-03-25")
    pdf.put(170, 90, "2030-03-04")
    pdf.put(310, 90, "0.00")

    xs = [30, 100, 170, 210, 420, 520]
    headers = ["交易日", "银行记账日", "卡号后四位", "交易描述", "存入", "支出"]

    def section(
        y: float, card: str, summary: list[str], rows: list[list[str]]
    ) -> float:
        pdf.put(30, y, f"(卡号：000000000000{card})")
        # Previous balance, purchases, payments, new balance, installable.
        pdf.put(28, y + 20, "Account Type", 7)
        pdf.put(125, y + 20, "Previous Balance", 7)
        # Small enough that the font's wide glyphs keep every cell apart.
        pdf.put(30, y + 40, "人民币/RMB", 5)
        for x, cell in zip([120, 235, 330, 400, 515], summary, strict=True):
            pdf.put(x, y + 40, cell, 5)
        pdf.put(30, y + 60, "人民币交易明细/RMB Transaction Detailed List")
        y += 85
        for x, label in zip(xs, headers, strict=True):
            pdf.put(x, y, label)
        pdf.put(520, y + 25, "Expenditure", 7)
        y += 60
        for ri, row in enumerate(rows):
            for x, cell in zip(xs, row, strict=True):
                if cell:
                    pdf.put(x, y + ri * 25, cell)
        return y + len(rows) * 25 + 20

    y = section(
        160,
        "1234",
        ["欠款/DEBT 500.00", "155.00", "620.00", "欠款/DEBT 35.00", "9000.00"],
        [
            ["2030-02-06", "2030-02-07", "1234", "消费 store-a", "", "35.00"],
            ["2030-02-10", "2030-02-11", "1234", "网上消费 shop-b", "", "120.00"],
            ["2030-02-15", "2030-02-16", "1234", "退货 shop-b", "120.00", ""],
            ["2030-02-20", "2030-02-20", "1234", "还款", "500.00", ""],
        ],
    )
    y = section(
        y,
        "5678",
        ["0.00", "94.00", "28.00", "欠款/DEBT 66.00", "9000.00"],
        [
            ["2030-02-12", "2030-02-13", "5678", "消费 cafe-c", "", "28.00"],
            ["2030-02-27", "2030-02-28", "5678", "消费 market-d", "", "66.00"],
            ["2030-02-28", "2030-02-28", "5678", "消费返还", "28.00", ""],
        ],
    )
    pdf.put(30, y + 10, "积分奖励计划 Loyalty Plan")
    pdf.save(out_dir / "中国银行信用卡电子合并账单2030年03月账单.pdf")


@generator("spdb_credit")
def spdb_credit(out_dir: Path) -> None:
    spdb_credit_xls(out_dir)

    # An older template without the original-amount column, its table
    # running onto a second page, for a month the XLS export does not cover.
    spdb_credit_pdf(
        out_dir / "浦发银行信用卡电子账单2030年04月.pdf",
        "203004",
        [
            [
                ["20300325", "20300325", "消费 store-a", "1234", "￥45.00"],
                ["20300402", "20300403", "网上消费 shop-b", "1234", "￥260.00"],
                ["20300406", "20300407", "退货 shop-b", "1234", "￥-260.00"],
                ["20300410", "20300410", "分期付款-shop-e\n第01期共03期", "5678", "￥120.00"],
            ],
            [
                ["20300415", "20300415", "还款", "1234", "￥-400.00"],
                ["20300418", "20300419", "消费 cafe-c", "5678", "￥18.00"],
            ],
        ],
    )  # fmt: skip
    # A reissue of the month the XLS export covers, on the newer template.
    spdb_credit_pdf(
        out_dir / "浦发银行信用卡电子账单2030年05月.pdf",
        "203005",
        [
            [
                ["20300503", "20300504", "消费 store-a", "1234", "￥31.00", "31.00(CNY)"],
                ["20300505", "20300506", "网上消费 shop-b", "1234", "￥150.00", "150.00(CNY)"],
                ["20300508", "20300509", "退货 shop-b", "1234", "￥-150.00", "-150.00(CNY)"],
                ["20300510", "20300512", "境外消费 merchant-x", "5678", "￥36.00", "5.00(USD)"],
                ["20300515", "20300516", "消费 cafe-c", "5678", "￥22.00", "22.00(CNY)"],
                ["20300518", "20300518", "刷卡金返还", "5678", "￥-22.00", "-22.00(CNY)"],
                ["20300520", "20300520", "还款", "1234", "￥-600.00", "-600.00(CNY)"],
            ],
        ],
    )  # fmt: skip


def spdb_credit_pdf(out: Path, month: str, pages: list[list[list[str]]]) -> None:
    pdf = PdfPage(font_size=6)
    put = pdf.put
    put(40, 40, f"{month}信用卡账单", 14)
    put(40, 70, "您好!感谢您使用本行信用卡，现呈上您浦发个人信用卡对账单。")
    put(40, 95, "账单日：")
    put(40, 105, "Statement Due Date")
    put(40, 115, "20")
    put(40, 145, "本期账务明细(注：如明细未显示，请于隔天下载)")
    # The font's digits are full width; these gaps keep every cell its own
    # text line, as in the bank's PDF, where adjacent cells would merge.
    xs = [30, 95, 160, 330, 370, 440]
    headers = [
        ("交易日期", "Transaction Date"),
        ("记账日期", "Posting Date"),
        ("交易摘要", "Description"),
        ("卡号末四位", "Card No."),
        ("交易金额", "Amount"),
        ("原始交易金额&币种", "Original Trans Amount & Currency"),
    ]
    for x, (zh, en) in zip(xs, headers[: len(pages[0][0])], strict=False):
        put(x, 165, zh)
        put(x, 175, en, 5)

    y = 195.0
    for number, rows in enumerate(pages, start=1):
        if number > 1:
            pdf.new_page()
            put(40, 40, "温馨提示：")
            y = 70.0
        for row in rows:
            for x, cell in zip(xs, row, strict=False):
                # A long description wraps within its cell.
                for i, line in enumerate(cell.split("\n")):
                    put(x, y + i * 8, line)
            y += 18
        put(260, 820, f"第 {number} 页 共 {len(pages)} 页")
    pdf.save(out)


# Cell edges of WeLab's statement table. Every row outlines its own cells; a
# shaded balance row splits the width differently from a transaction row.
_WELAB_ROW_EDGES = (61, 69, 145, 249, 475, 535, 544)
_WELAB_BALANCE_EDGES = (61, 69, 145, 177, 430, 475, 535, 544)
_WELAB_LINE_H = 8.0


class _WelabTable:
    """Draws WeLab statement sections top-down on one page."""

    def __init__(self, pdf: PdfPage, top: float) -> None:
        self.pdf = pdf
        self.y = top

    def _border(self, y: float, edges: tuple[int, ...]) -> None:
        for x0, x1 in zip(edges, edges[1:]):
            self.pdf.page.draw_line((x0, y), (x1, y), color=(0.8, 0.8, 0.8), width=0.5)

    def _right(self, y: float, text: str, size: float = 6.0) -> None:
        width = pymupdf.get_text_length(text, fontname="china-s", fontsize=size)
        self.pdf.put(534 - width, y, text, size)

    def section(self, marker: str, unit: tuple[str, str]) -> None:
        self.pdf.put(94, self.y, marker)
        # An underline under the title, as on the real statement.
        self.pdf.page.draw_line((400, self.y + 4), (545, self.y + 4), width=0.5)
        top = self.y + 16
        self.pdf.page.draw_rect(
            pymupdf.Rect(60, top, 545, top + 30), color=None, fill=(0.9, 0.9, 0.9)
        )
        # The header labels do not start at the cell edges.
        for x, cn, en in ((70, "日期", "Date"), (145, "种类", "Type"), (265, "交易详情", "Transaction Description")):  # fmt: skip
            self.pdf.put(x, top + 12, cn)
            self.pdf.put(x, top + 21, en)
        self._right(top + 12, f"金额 ({unit[0]})")
        self._right(top + 21, f"Amount ({unit[1]})")
        self.y = top + 30

    def balance(self, day: str, cn: str, en: str, amount: str) -> None:
        top, bottom = self.y, self.y + 21
        edges = _WELAB_BALANCE_EDGES
        for x0, x1 in zip(edges, edges[1:]):
            self.pdf.page.draw_rect(
                pymupdf.Rect(x0, top, x1, bottom), color=None, fill=(0.95, 0.95, 0.95)
            )
        self._border(top, edges)
        self._border(bottom, edges)
        self.pdf.put(70, top + 11, day)
        self.pdf.put(145, top + 11, cn)
        self.pdf.put(177, top + 11, en)
        self._right(top + 11, amount)
        self.y = bottom

    def row(self, day: str, kind: list[str], detail: list[str], amount: str) -> None:
        top = self.y
        bottom = top + 14 + _WELAB_LINE_H * max(len(kind), len(detail))
        self._border(top, _WELAB_ROW_EDGES)
        self._border(bottom, _WELAB_ROW_EDGES)
        self.pdf.put(70, top + 11, day)
        # The built-in CJK font runs wider than the bank's, so wrapped lines
        # use a smaller size to stay inside their cells.
        for column_x, lines in ((146, kind), (250, detail)):
            for i, text in enumerate(lines):
                self.pdf.put(column_x, top + 11 + _WELAB_LINE_H * i, text, 6.0 if i == 0 else 4.0)  # fmt: skip
        self._right(top + 11, amount)
        self.y = bottom

    def gap(self, height: float) -> None:
        self.y += height


@generator("welab_debit")
def welab_debit(out_dir: Path) -> None:
    pdf = PdfPage(font_size=6.0)
    pdf.put(40, 75, "Your Bank Statement (1 Feb 2030 - 28 Feb 2030) 你的银行月结单")
    pdf.put(40, 90, "寰球钱包 核心账户 Global Wallet Core Account (包括智安存 Include Money Safe)")  # fmt: skip
    pdf.put(40, 100, "定期存款 Time Deposit（包括目标定期存款及智安存 Includes Target Time Deposit and Money Safe）")  # fmt: skip

    table = _WelabTable(pdf, 130)
    table.section("核心账户 Core Account (1010000000) - 港元 HKD (包括智安存 Include Money Safe)", ("港元", "HKD"))  # fmt: skip
    table.balance("1 Feb 2030", "承上结余", "Balance From Previous Statement", "400.00")
    table.row("3 Feb 2030", ["收款", "Receive money"], ["Receive money from employer-a", "Ref: FT30F001"], "10,000.00")  # fmt: skip
    table.row("6 Feb 2030", ["付款", "Send money"], ["Transfer to landlord-b", "Ref: FT30F002"], "-6,000.00")  # fmt: skip
    table.row("10 Feb 2030", ["外币兑换", "Foreign currency exchange"], ["CNY/HKD @ 1.10", "Ref: FX30F00003"], "-1,100.00")  # fmt: skip
    table.row("15 Feb 2030", ["服务收费", "Service Charge"], ["service-fee-a", "Ref: FT30F004"], "-20.00")  # fmt: skip
    table.row("28 Feb 2030", ["HKD 存款利息", "HKD Deposit interest"], ["GoSave interest", "Ref: FT30F005"], "12.00")  # fmt: skip
    table.balance("28 Feb 2030", "帐户结余", "Closing Balance", "3,292.00")

    table.gap(30)
    table.section("核心账户 Core Account (1010000000) - 人民币 CNY (包括智安存 Include Money Safe)", ("人民币", "CNY"))  # fmt: skip
    table.balance("1 Feb 2030", "承上结余", "Balance From Previous Statement", "250.00")
    # Traded on the last day of January, posted in February.
    table.row("31 Jan 2030", ["借记卡消费", "Debit Card spending"], ["WEIXIN*store-c CHN Online 5999", "Ref: FT30F009, Transaction Date: 2 Feb 2030"], "-60.00")  # fmt: skip
    table.row("10 Feb 2030", ["外币兑换", "Foreign currency exchange"], ["CNY/HKD @ 1.10", "Ref: FX30F00003"], "1,000.00")  # fmt: skip
    table.row("12 Feb 2030", ["借记卡消费", "Debit Card spending"], ["WEIXIN*shop-e CHN Online 5999", "Ref: FT30F010, Transaction Date: 13 Feb 2030"], "-80.00")  # fmt: skip
    table.row("14 Feb 2030", ["借记卡退款", "Debit Card Refund"], ["WEIXIN*shop-e CHN Online", "Ref: FT30F011"], "80.00")  # fmt: skip
    table.row("18 Feb 2030", ["借记卡消费", "Debit Card spending"], ["WEIXIN*store-c CHN Online 5999", "Ref: FT30F006, Transaction Date: 20 Feb 2030"], "-300.00")  # fmt: skip
    table.row("21 Feb 2030", ["借记卡退款", "Debit Card Refund"], ["WEIXIN*store-c CHN Online", "Ref: FT30F007"], "100.00")  # fmt: skip
    table.row("24 Feb 2030", ["借记卡消费", "Debit Card spending"], ["Alipay*shop-d CHN Online 5812", "Ref: FT30F008, Transaction Date: 26 Feb 2030"], "-45.00")  # fmt: skip
    table.row("27 Feb 2030", ["收款", "Receive money"], ["Receive money from friend-f", "Ref: FT30F012"], "45.00")  # fmt: skip
    table.balance("28 Feb 2030", "帐户结余", "Closing Balance", "990.00")

    pdf.put(280, 818, "Page 1 of 1")
    pdf.save(out_dir / "welab_203002.pdf")


@generator("zabank_debit")
def zabank_debit(out_dir: Path) -> None:
    size = 5.0
    line_h = 7.0
    rects = (46, 112, 329, 404, 480, 555)
    zebra = ((1.0, 1.0, 1.0), (0.95, 0.95, 0.96))
    date_x, details_x, amount_x1 = 50, 116, (400, 476, 551)
    pdf = PdfPage(font_size=size)

    def put(
        x: float, y: float, text: str, *, right: bool = False, page: int = -1
    ) -> None:
        if right:
            x -= pymupdf.get_text_length(text, fontname="china-s", fontsize=size)
        pdf.doc[page].insert_text((x, y), text, fontsize=size, fontname="china-s")

    def put_row(y: float, cells: list[str]) -> None:
        put(date_x, y, cells[0])
        put(details_x, y, cells[1])
        for x1, text in zip(amount_x1, cells[2:], strict=True):
            if text:
                put(x1, y, text, right=True)

    def table(top: float, rows: list[list[str]]) -> float:
        """Column header, then zebra rows; details lines are split by ``\\n``."""
        put_row(
            top, ["Date", "Transaction Details", "Deposit", "Withdrawal", "Balance"]
        )
        put_row(top + line_h, ["日期", "收支详情", "存入", "支出", "结余"])
        y = top + 2 * line_h + 4
        for i, row in enumerate(rows):
            details = row[1].split("\n")
            height = len(details) * line_h + 4
            for x0, x1 in pairwise(rects):
                pdf.page.draw_rect(
                    pymupdf.Rect(x0, y - 6, x1, y - 6 + height),
                    color=None,
                    fill=zebra[i % 2],
                )
            put_row(y, [row[0], details[0], *row[2:]])
            for j, line in enumerate(details[1:], start=1):
                put(details_x, y + j * line_h, line)
            y += height
        return y

    exchange = (
        "Currency exchange 货币兑换\n"
        "sell卖出 HKD 1,100.00 buy买入 CNY 1,000.00\n"
        "Transaction number 交易编号: 300310000001"
    )

    # The bank writes each page's header block last, so it ends the page's
    # text even though it is drawn at the top; the body comes first here too.
    put(40, 230, "Deposit Summary 存款摘要")
    put(225, 240, "HKD Savings 港元活期储蓄 (0.10%)")
    put(551, 240, "8,818.50", right=True)
    put(40, 260, "Transaction History 交易历史")
    put(48, 277, "HKD Savings 港元活期储蓄")
    table(
        287,
        [
            ["28 Feb 2030", "Opening balance 上期结余", "", "", "5,000.00"],
            ["03 Mar 2030", "Transfer in 转入\nEMPLOYER*A", "12,000.00", "", "17,000.00"],
            ["06 Mar 2030", "Transfer out 转出\nLANDLORD*B", "", "7,000.00", "10,000.00"],
        ],
    )  # fmt: skip

    # A section broken by a page repeats only its column header.
    pdf.new_page()
    y = table(
        210,
        [
            ["10 Mar 2030", exchange, "", "1,100.00", "8,900.00"],
            ["18 Mar 2030", "Card spending 消费\nSHOP*D HONG KONG", "", "85.00", "8,815.00"],
            ["31 Mar 2030", "Interest 利息", "3.50", "", "8,818.50"],
        ],
    )  # fmt: skip
    put(48, y + 12, "Foreign-Currency Savings 外币活期储蓄")
    put(48, y + 24, "CNY 人民币")
    y = table(
        y + 34,
        [
            ["28 Feb 2030", "Opening balance 上期结余", "", "", "0.00"],
            ["10 Mar 2030", exchange, "1,000.00", "", "1,000.00"],
            ["15 Mar 2030", "Card spending 消费\nALIPAY*STORE-C", "", "260.00", "740.00"],
            ["20 Mar 2030", "Card spending refund 消费冲正\nALIPAY*STORE-C", "60.00", "", "800.00"],
            ["22 Mar 2030", "Transfer in 转入\nFRIEND*F", "260.00", "", "1,060.00"],
            ["26 Mar 2030", "Card spending 消费\nWEIXIN*SHOP-E", "", "120.00", "940.00"],
            ["28 Mar 2030", "Card spending refund 消费冲正\nWEIXIN*SHOP-E", "120.00", "", "1,060.00"],
        ],
    )  # fmt: skip
    put(40, y + 12, "Important Notice 重要提示")
    put(40, y + 22, "1. Please examine this statement.")

    pages = pdf.doc.page_count
    for page in range(pages):
        put(139, 91, "CONSOLIDATED MONTHLY STATEMENT 综合月结单", page=page)
        put(218, 110, "01 Mar 2030 - 31 Mar 2030", page=page)
        put(379, 164, "Account Number 账户号码: 000000000", page=page)
        put(398, 182, "Statement Date 结单日期: 31 Mar 2030", page=page)
        if page == 0:
            put(40, 182, "TEST USER", page=page)
            put(40, 200, "FLAT A, 1 SAMPLE ROAD", page=page)
        # The bank prints U+2F8F (a Kangxi radical) for 行; the built-in font
        # reads it back as U+884C.
        put(40, 771, "ZA Bank Limited 众安银\u2f8f有限公司", page=page)
        put(40, 782, "1 SAMPLE ROAD, HONG KONG", page=page)
        put(498, 782, f"P.{page + 1} of {pages}", page=page)
        put(40, 795, "香港样例道1号", page=page)
        put(40, 805, "bank.za.group", page=page)
    pdf.save(out_dir / "zabank_203003.pdf")


@generator("spdb_debit")
def spdb_debit(out_dir: Path) -> None:
    # Wider than the bank's columns so the built-in font fits each cell; cells
    # are pre-wrapped the way the bank's PDF wraps them at the column width.
    cols = [20 + 62 * i for i in range(10)]
    line_h = 9.0
    pdf = PdfPage(font_size=5.0)
    put = pdf.put

    put(138, 50, "上海浦东发展银行个人客户交易流水专用回单")
    put(126, 70, "Transaction Statement of Shanghai Pudong Development Bank")
    put(90, 92, "户名: 测试用户  账号: 6200000000001234  起止日期: 20300301-20300331")
    put(90, 112, "Name: TEST USER  Account No:  Start & End Date")
    put(90, 132, "币种: 人民币  钞汇标志: 钞户  交易类型: 全部")
    put(90, 152, "Currency: CNY  Cash/Exchange: Cash  Transaction Type: ALL")

    card = "62000000000\n01234"
    rows = [
        ["交易日期\nDate", "交易时间\nTime", "交易账号\nTransaction\nAccount", "交易名称\nTransaction\nName", "交易金额\nTransaction\nAmount", "账户余额\nBalance", "对手姓名\nCounter\nParty", "对手账号\nOpponent\nAccount", "交易摘要\nSummary"],
        ["20300305", "093000", card, "代发工资\n30030500000\n001", "8000.00", "9000.00", "雇主甲有限\n公司", "100000001", "工资"],
        ["20300308", "121500", card, "网上支付-渠\n道", "-35.00", "8965.00", "商户乙有限\n公司", "100000002", ""],
        ["20300312", "190000", card, "网上支付-渠\n道", "-24.00", "8941.00", "餐厅丙", "100000003", ""],
        ["20300315", "101000", card, "网上支付-渠\n道退款", "15.00", "8956.00", "商户乙有限\n公司", "100000002", ""],
        ["20300316", "142000", card, "网上支付-渠\n道", "-80.00", "8876.00", "商户丁有限\n公司", "100000004", ""],
        ["20300318", "110500", card, "网上支付-渠\n道退款", "80.00", "8956.00", "商户丁有限\n公司", "100000004", ""],
        ["20300319", "160000", card, "汇入汇款\n30031900000\n002", "35.00", "8991.00", "亲友戊", "620000000\n0009999", ""],
        ["20300320", "200000", card, "信用卡还款\n5678", "-300.00", "8691.00", "测试用户", "400000000\n0005678", ""],
        ["20300321", "020000", card, "结息", "1.20", "8692.20", "", "", "利息"],
    ]  # fmt: skip

    y = 161.0
    for row in rows:
        h = line_h * max(c.count("\n") + 1 for c in row) + 6
        for i, cell in enumerate(row):
            rect = pymupdf.Rect(cols[i], y, cols[i + 1], y + h)
            pdf.page.draw_rect(rect, color=(0, 0, 0), width=0.5)
            for j, line in enumerate(cell.split("\n")):
                put(cols[i] + 2, y + 9 + j * line_h, line)
        y += h
    put(250, 800, "第1页/共1页，Page 1 of 1")
    pdf.save(out_dir / "spdb_debit_203003.pdf")


def cmb_credit_reissue(
    out: Path,
    year: int,
    month: int,
    closing_day: int,
    sections: list[tuple[str, list[tuple[str, ...]]]],
    summary: tuple[str, str, str, str, str, str],
) -> None:
    """Draw a CMB reissued statement (补发账单) at the bank's column positions.

    A section is (label, rows); the label sits in the 交易日 column, on its own
    line when the first row carries a 交易日 and on that row otherwise. A row
    is (trans, post, description, amount, card, original), "" for an empty cell.
    summary holds the account summary below the table, as printed: New
    Balance, Balance B/F, Payment, New Charges, Adjustment, Interest.
    """
    pdf = PdfPage(font_size=8)
    # The bank's page is wider than A4; the 交易地金额 column needs the room.
    pdf.page.set_mediabox(pymupdf.Rect(0, 0, 624, 863))
    pdf.put(45, 60, "账单日")
    pdf.put(45, 72, f"{year}年{month:02d}月{closing_day:02d}日")
    pdf.put(45, 84, "Statement Date")
    pdf.put(42, 120, "人民币账户 RMB A/C")
    xs = [43, 92, 140, 369, 455, 542]
    headers = ["交易日", "记账日", "交易摘要", "人民币金额", "卡号末四位", "交易地金额"]
    for x, label in zip(xs, headers, strict=True):
        pdf.put(x, 134, label)
    y = 150
    for label, rows in sections:
        pdf.put(xs[0], y, label)
        if rows and rows[0][0]:
            y += 13
        for row in rows:
            for x, cell in zip(xs, row, strict=True):
                if cell:
                    pdf.put(x, y, cell)
            y += 13
    # Each value is centred under its label.
    summary_labels = [
        (55, "本期应还金额", "New Balance"),
        (146, "上期账单金额", "Balance B/F"),
        (239, "上期还款金额", "Payment"),
        (335, "本期账单金额", "New Charges"),
        (430, "本期调整金额", "Adjustment"),
        (531, "循环利息", "Interest"),
    ]
    y += 14
    for (x, label, english), value in zip(summary_labels, summary, strict=True):
        centre = x + pymupdf.get_text_length(label, "china-s", 8) / 2
        pdf.put(x, y, label)
        pdf.put(x, y + 8, english)
        text = f"¥ {value}"
        pdf.put(centre - pymupdf.get_text_length(text, "china-s", 8) / 2, y + 30, text)
    pdf.put(
        40, 820, f"招商银行信用卡对账单（个人消费卡账户 {year}年{month:02d}月）（补）"
    )
    pdf.put(40, 832, f"CMB Credit Card Statement ({year}.{month:02d})")
    pdf.save(out)


# The ccb_credit generator in gen_eml writes this next to its eml.
def ccb_credit_reissue(
    out: Path, cycle: str, rows: list[tuple[str, str, str, str, str, str]]
) -> None:
    """Draw a CCB reissue (龙卡信用卡对账单): a summary page, then the table.

    As on the bank's page, the cycle also appears in the notes with Chinese
    dates, and the summary prints it as a cell under a header row. A row is
    (trans, post, card, description, original, settled), each amount as
    "CUR amount".
    """
    start, end = (date.fromisoformat(d.replace("/", "-")) for d in cycle.split("-", 1))

    def cjk(day: date) -> str:
        return f"{day.year}年{day.month:02d}月{day.day:02d}日"

    pdf = PdfPage(font_size=7.5)
    pdf.put(332, 147, f"以下为您{cjk(start)}至{cjk(end)}信用卡账户变动情况。")
    pdf.put(332, 158, f"我们已收到您上一账单周期（{cjk(start)}-{cjk(end)}）的还款。")
    pdf.put(38, 224, "龙卡信用卡对账单", 14)
    pdf.put(150, 226, "Credit Card Statement", 11)
    pdf.put(41, 383, "本期账单日")
    pdf.put(245, 383, "账单周期")
    pdf.put(423, 383, "本期到期还款日")
    pdf.put(141, 387.5, end.isoformat())
    pdf.put(310, 387.5, cycle)
    pdf.put(512, 387.5, (end + timedelta(days=20)).strftime("%Y/%m/%d"))
    pdf.font_size = 8
    pdf.new_page()
    pdf.put(27, 104, "【交易明细】", 9.5)
    for x, label in zip(
        [40, 87, 142, 281, 427, 512],
        [
            "交易日",
            "银行记账日",
            "卡号后四位",
            "交易描述",
            "交易币/金额",
            "结算币/金额",
        ],
        strict=True,
    ):
        pdf.put(x, 117, label)
    pdf.put(27, 139, "[人民币账户] RMB Account")
    y = 151
    for trans, post, card, description, original, settled in rows:
        cells = [trans, post, card, description, *original.split(), *settled.split()]
        for x, cell in zip([30, 85, 153, 192, 400, 430, 495, 525], cells, strict=True):
            pdf.put(x, y, cell)
        y += 12
    pdf.put(252, y, "***　结束　The　End　***")
    pdf.save(out)


# The abc_credit generator in gen_eml writes this next to its eml.
def abc_credit_reissue(
    out: Path,
    month: str,
    card: str,
    cycle: str,
    balance: str,
    rows: list[tuple[str, str, str, str, str]],
) -> None:
    """Draw an ABC reissue (农业银行信用卡对账单…（补）).

    A row is (trans, post, card cell, description, bank-signed amount), the
    amount printed as both 交易金额 and 入账金额; an empty card cell prints
    nothing, as the bank's does.
    """
    pdf = PdfPage(font_size=8)
    pdf.put(198, 259, f"农业银行信用卡对账单{month}（补）", 12)
    pdf.put(64, 321, "卡号")
    pdf.put(239, 321, "账单周期")
    pdf.put(127, 327, f"620000******{card}")
    pdf.put(310, 327, cycle)
    pdf.put(35, 366, "本期应还款额(欠款为-) New Balance")
    pdf.put(36, 394, "人民币(CNY)")
    pdf.put(240, 394, balance)
    pdf.put(28, 524, "交易明细")
    y = 625
    for trans, post, card_cell, description, amount in rows:
        cells = [trans, post, card_cell, description, f"{amount}/CNY", f"{amount}/CNY"]
        for x, cell in zip([38, 89, 140, 200, 360, 470], cells, strict=True):
            if cell:
                pdf.put(x, y, cell)
        y += 21
    pdf.save(out)


# The cgb_credit generator in gen_eml writes this next to its eml.
def cgb_credit_reissue(
    out: Path, cycle: tuple[str, str], cards: list[tuple[str, list[tuple[str, ...]]]]
) -> None:
    """Draw a CGB reissue; like the bank's, it names the issuer only in a logo.

    A card is (suffix, rows); a row is (trans, post, "(type)summary", amount,
    currency, booked, currency), every cell written on its own.
    """
    pdf = PdfPage(font_size=9)
    pdf.put(34, 278, "信用卡账户信息", 14)
    pdf.put(46, 314, "账单周期", 10)
    pdf.put(171, 314, f"{cycle[0]} - {cycle[1]}", 10)
    pdf.put(28, 387, "注：您可通过发现精彩、手机银行等官方渠道查询账单详情。")
    xs = [32, 86, 138, 300, 400, 440, 540]
    for x, label in zip(
        xs,
        [
            "交易日期",
            "入账日期",
            "交易摘要",
            "交易金额",
            "交易货币",
            "入账金额",
            "入账货币",
        ],
        strict=True,
    ):
        pdf.put(x, 448, label, 10)
    pdf.put(28, 465, "交易明细")
    y = 477
    for card, rows in cards:
        pdf.put(28, y, f"卡号：6200********{card}")
        y += 11
        for row in rows:
            for x, cell in zip(xs, row, strict=True):
                pdf.put(x, y, cell)
            y += 11
    pdf.put(28, y + 20, "本期账单金额情况", 10)
    pdf.put(290, 814, "1/1", 10)
    pdf.save(out)


# The icbc_credit generator in gen_eml writes these next to its eml.
def icbc_credit_reissue(out: Path) -> None:
    pdf = PdfPage(font_size=6)
    # The print-time watermark comes first in the page's text, in large type.
    for y in (120, 400, 680):
        pdf.put(60, y, "2030-03-05 10:00:00 中国工商银行", 13)
    pdf.put(40, 200, "账单周期 2030年2月1日—2030年2月28日")
    pdf.put(40, 212, "对账单生成日 2030年2月28日")
    summary_xs = [20, 120, 200, 280, 360]
    summary = [
        ("卡号后四位", "上期余额", "本期收入", "本期支出", "本期余额"),
        ("---人民币(本位币)---",),
        ("1111", "-100.00/RMB", "300.00/RMB", "152.00/RMB", "48.00/RMB"),
        ("合计", "-100.00/RMB", "300.00/RMB", "152.00/RMB", "48.00/RMB"),
    ]
    for y, cells in zip((216, 224, 232, 240), summary, strict=True):
        for x, text in zip(summary_xs, cells, strict=False):
            pdf.put(x, y, text)
    pdf.put(40, 252, "人 民 币 交 易 明 细", 13)
    xs = [20, 55, 120, 185, 240, 360, 460]
    for x, label in zip(
        xs,
        [
            "卡号后四位",
            "交易日",
            "记账日",
            "交易类型",
            "商户名称/城市",
            "交易金额/币种",
            "记账金额/币种",
        ],
        strict=True,
    ):
        pdf.put(x, 266, label)
    pdf.put(37, 280, "---主卡明细---")
    rows = [
        (
            "2030-02-03",
            "2030-02-03",
            "消费",
            ["财付通-market-e"],
            "64.00/RMB",
            "64.00/RMB(支出)",
        ),
        # A long merchant name wraps inside its cell.
        (
            "2030-02-10",
            "2030-02-11",
            "消费",
            ["支付宝-restaurant-f-", "branch-g"],
            "88.00/RMB",
            "88.00/RMB(支出)",
        ),
        (
            "2030-02-14",
            "2030-02-14",
            "年费减免",
            ["年费减免23.40元"],
            "0.00/RMB",
            "0.00/RMB(存入)",
        ),
        (
            "2030-02-18",
            "2030-02-18",
            "信用卡还款",
            ["支付宝"],
            "300.00/RMB",
            "300.00/RMB(存入)",
        ),
    ]
    y = 296.0
    for trans, post, kind, merchant, amount, booked in rows:
        for x, text in zip(xs[:4], ["1111", trans, post, kind], strict=True):
            pdf.put(x, y, text)
        for i, line in enumerate(merchant):
            pdf.put(xs[4], y + i * 12, line)
        pdf.put(xs[5], y, amount)
        pdf.put(xs[6], y, booked)
        y += 12 * len(merchant) + 10
    pdf.put(40, 700, "信用卡对账单（补）", 13)
    pdf.put(400, 800, "网站www.icbc.com.cn 服务热线 95588")
    pdf.save(out)


def icbc_credit_export(out: Path) -> None:
    # The export is a landscape table printed on a portrait page turned a
    # quarter: every line runs up the page, rows advance along x and columns
    # along y.
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.set_rotation(90)

    def put(x: float, y: float, text: str, size: float = 5) -> None:
        _put_rotated(page, x, y, text, size)

    put(30, 400, "中国工商银行信用卡历史明细（电子版）", 12)
    put(55, 760, "卡号: 6222000000001111")
    put(55, 560, "户名：cardholder-a")
    put(55, 330, "起止日期：2030-03-20 — 2030-04-10")
    columns = [
        ("入账日期", 790),
        ("交易卡号", 720),
        ("收支", 650),
        ("交易币种", 610),
        ("交易金额", 560),
        ("入账币种", 510),
        ("入账金额", 460),
        ("账户余额", 400),
        ("对方户名", 340),
        ("对方账号", 280),
        ("摘要", 220),
        ("交易场所", 160),
    ]
    for label, y in columns:
        if label == "收支":
            put(76, y, "收")
            put(83, y, "支")
        else:
            put(80, y, label)
    rows = [
        (
            "2030-03-20",
            "10:20:30",
            "贷",
            "人民币",
            "1200.00",
            "人民币",
            "1200.00",
            "-311.00",
            "cardholder-a",
            "6222****8888",
            "转帐",
            ["支付宝"],
        ),
        (
            "2030-04-03",
            "12:00:00",
            "借",
            "人民币",
            "52.00",
            "人民币",
            "52.00",
            "-363.00",
            "",
            "",
            "消费",
            ["财付通-bakery-h-", "station-i"],
        ),
        (
            "2030-04-06",
            "09:15:00",
            "贷",
            "人民币",
            "300.00",
            "人民币",
            "300.00",
            "-63.00",
            "cardholder-a",
            "6222****9999",
            "转帐",
            ["手机银行"],
        ),
        (
            "2030-04-08",
            "18:40:00",
            "借",
            "港币",
            "50.00",
            "人民币",
            "46.00",
            "-109.00",
            "",
            "",
            "消费",
            ["overseas-shop-c"],
        ),
    ]
    # Column-major writes keep each cell its own line in the extracted text,
    # as in the bank's export; row-major writes would merge neighbouring cells.
    xs = [100.0]
    for row in rows[:-1]:
        xs.append(xs[-1] + 7 * max(2, len(row[-1])) + 4)
    for x, (day, clock, *_) in zip(xs, rows, strict=True):
        put(x, 790, day)
        put(x + 7, 790, clock)
    for x in xs:
        put(x + 3.5, 720, "6222000000001111")
    for col, (_, y) in enumerate(columns[2:11], start=2):
        for x, row in zip(xs, rows, strict=True):
            if row[col]:
                put(x + 3.5, y, row[col])
    for x, row in zip(xs, rows, strict=True):
        for i, line in enumerate(row[-1]):
            put(x + i * 7, 160, line)
    x = xs[-1] + 18
    put(x + 20, 400, "支出合计：143.00 收入合计：300.00")
    doc.set_metadata({})
    doc.save(out, garbage=4, deflate=True, no_new_id=True)
    doc.close()


# Column label and the y its cells centre on, as icbc_debit's history PDF prints them.
ICBC_DEBIT_COLUMNS = {
    "交易日期": 733.4,
    "账号": 669.9,
    "储种": 614.6,
    "序号": 582.1,
    "币种": 549.5,
    "钞汇": 521.1,
    "摘要": 488.5,
    "地区": 451.9,
    "收入/支出金额": 391.75,
    "余额": 303.8,
    "对方户名": 231.5,
    "对方账号": 163.9,
    "渠道": 104.5,
}


def icbc_debit_history(
    out: Path,
    pages: list[list[tuple[str, str, str, str, str, str, str, str]]],
    *,
    card: str,
    period: str,
) -> None:
    """Write a 借记账户历史明细（电子版）, one list of rows per page.

    A row is (date, time, 摘要, signed amount, balance, 对方户名, 对方账号,
    渠道); "|" marks where a cell wraps. Each page's footer is computed from
    its rows.
    """
    doc = pymupdf.open()
    for number, rows in enumerate(pages, start=1):
        # The PDF prints a landscape table on a portrait page turned a quarter:
        # every line runs up the page, rows advance along x, columns along y.
        page = doc.new_page(width=595, height=842)
        page.set_rotation(90)

        def put(x: float, y: float, text: str, size: float = 7, page=page) -> None:
            _put_rotated(page, x, y, text, size)

        put(10.2, 421.0, "中国工商银行借记账户历史明细（电子版）", 16)
        put(21.0, 148.5, "请扫描二维码")
        put(28.0, 148.5, "识别明细真伪")
        put(33.7, 683.8, f"卡号 {card}", 12)
        put(33.7, 552.1, "户名：holder-a", 12)
        put(33.7, 303.5, f"起止日期：{period}", 12)
        # The QR code and the logo.
        page.insert_image(pymupdf.Rect(20, 40, 60, 80), pixmap=_blank_pixmap())
        page.insert_image(pymupdf.Rect(10, 760, 40, 820), pixmap=_blank_pixmap())
        for label, y in ICBC_DEBIT_COLUMNS.items():
            put(57.0, y, label)
        xs = [71.5 + 18 * i for i in range(len(rows))]
        # Column-major writes keep each cell its own span, as in the bank's PDF.
        for x, row in zip(xs, rows, strict=True):
            put(x, ICBC_DEBIT_COLUMNS["交易日期"], row[0])
            put(x + 7, ICBC_DEBIT_COLUMNS["交易日期"], row[1])
        # Long digit runs shrink to 4pt so china-s keeps them off their
        # neighbours; the bank prints them half as wide at 7pt.
        cells = [
            ("账号", None, "6222000000000000101", 4),
            ("储种", None, "活期", 7),
            ("序号", None, "00000", 7),
            ("币种", None, "人民币", 7),
            ("钞汇", None, "钞", 7),
            ("摘要", 2, "", 7),
            ("地区", None, "9917", 7),
            ("收入/支出金额", 3, "", 7),
            ("余额", 4, "", 7),
            ("对方户名", 5, "", 6.5),
            ("对方账号", 6, "", 4),
            ("渠道", 7, "", 7),
        ]
        for label, col, fixed, size in cells:
            y = ICBC_DEBIT_COLUMNS[label]
            for x, row in zip(xs, rows, strict=True):
                lines = [fixed] if col is None else row[col].split("|")
                if len(lines) == 1:
                    put(x + 3.5, y, lines[0], size)
                else:
                    for i, line in enumerate(lines):
                        put(x + 7 * i, y, line, size)
        amounts = [Decimal(row[3].replace(",", "")) for row in rows]
        x = (xs[-1] if xs else 53.5) + 22.5
        put(x, 710.3, f"本页支出算术合计：{-sum(a for a in amounts if a < 0):,.2f}")
        put(x, 137.0, "下单时间：2030-12-01 08:00:00")
        put(x, 407.2, f"本页收入算术合计：{sum(a for a in amounts if a > 0):,.2f}")
        put(x + 14, 729.6, f"本页交易笔数：{len(rows)}")
        put(x + 14, 98.5, f"第 {number} 页")
        put(x + 14, 142.3, f"共 {len(pages)} 页")
        for i in range(4):
            # The watermark runs at a slant across the page.
            _put_slanted(
                page,
                300 + 120 * i,
                150 + 160 * i,
                "中国工商银行 87654321 2030-12-01 08:00:00 0123456789AB",
            )
    doc.set_metadata({})
    doc.save(out, garbage=4, deflate=True, no_new_id=True)
    doc.close()


def _put_rotated(
    page: pymupdf.Page, x: float, y: float, text: str, size: float
) -> None:
    # Centred on y, as ICBC centres its cells; china-s advances every
    # character, ASCII included, by one em.
    page.insert_text(
        (x, y + len(text) * size / 2),
        text,
        fontname="china-s",
        fontsize=size,
        rotate=90,
    )


def _put_slanted(page: pymupdf.Page, x: float, y: float, text: str) -> None:
    pivot = pymupdf.Point(x, y)
    page.insert_text(
        pivot, text, fontname="china-s", fontsize=20, morph=(pivot, pymupdf.Matrix(120))
    )


def _blank_pixmap() -> pymupdf.Pixmap:
    pixmap = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 8, 8), False)
    pixmap.clear_with(0)
    return pixmap


@generator("cmbc_debit")
def cmbc_debit(out_dir: Path) -> None:
    # Landscape like the bank's; columns are wider than the bank's so the
    # built-in font fits each cell, and cells are pre-wrapped the way the
    # bank's PDF wraps them at the column width.
    widths = [30, 50, 100, 80, 60, 60, 30, 50, 30, 150, 130]
    cols = list(accumulate(widths, initial=20.0))
    labels = ["凭证类型", "凭证号码", "交易时间", "摘要", "交易金额", "账户余额", "现转标志", "交易渠道", "交易机构", "对方户名/账号", "对方行名"]  # fmt: skip
    card = "62000000000\n01111"
    pages = [
        [
            ["卡", card, "2030/04/03 09:30:00", "代发工资", "8,800.00", "9,800.00", "转账", "网络银行", "8101", "雇主甲有限\n公司/100000001", "测试银行甲支行"],
            ["卡", card, "2030/04/08 12:15:00", "快捷支付", "-65.00", "9,735.00", "转账", "网络银行", "8101", "商户乙/100000002", "测试银行乙"],
            ["卡", card, "2030/04/12 19:00:00", "跨行转出", "-2,600.00", "7,135.00", "转账", "手机银行", "8102", "测试用户/620000000", "测试银行丙"],
        ],
        [
            # The page break cuts the row above off its account number's tail.
            ["", "", "", "", "", "", "", "", "", "0002222", ""],
            ["卡", card, "2030/04/15 10:10:00", "快捷支付退款", "15.00", "7,150.00", "转账", "网络银行", "8101", "商户乙/100000002", "测试银行乙"],
            ["卡", card, "2030/04/16 14:20:00", "快捷支付", "-90.00", "7,060.00", "转账", "网络银行", "8101", "商户戊/100000004", "测试银行乙"],
            ["卡", card, "2030/04/18 18:40:00", "扫码付款", "-28.00", "7,032.00", "转账", "手机银行", "8102", "餐厅丁/100000003", ""],
            ["卡", card, "2030/04/19 11:05:00", "快捷支付退款", "90.00", "7,122.00", "转账", "网络银行", "8101", "商户戊/100000004", "测试银行乙"],
            ["卡", card, "2030/04/20 16:00:00", "跨行转入", "65.00", "7,187.00", "转账", "手机银行", "8102", "亲友己/620000000\n0003333", "测试银行丁"],
            ["", "", "2030/04/21 02:00:00", "结息", "0.60", "7,187.60", "", "", "", "", ""],
        ],
    ]  # fmt: skip

    pdf = PdfPage(font_size=5.0, width=842, height=595)
    put = pdf.put
    for number, rows in enumerate(pages, start=1):
        if number > 1:
            pdf.new_page()
        put(380, 30, "个人账户对账单", 10)
        put(22, 60, "客户姓名:测试用户")
        put(300, 60, "客户账号:6200000000001111")
        put(500, 60, "产品名称:活期")
        put(620, 60, "币  种:人民币")
        put(22, 75, "开户机构:中国民生银行股份有限公司测试支行")
        put(300, 75, "账户账号:0000000000000000001")
        put(500, 75, "起止日期:2030/04/01-2030/04/30")
        put(620, 75, "筛选条件:全部")
        for i, label in enumerate(labels):
            pdf.page.draw_rect(pymupdf.Rect(cols[i], 88, cols[i + 1], 103), width=0.5)
            put(cols[i] + 2, 97, label)
        y = 112.0
        for row in rows:
            for x, cell in zip(cols, row, strict=False):
                for j, line in enumerate(cell.split("\n")):
                    put(x + 2, y + j * 7, line)
            y += 20
        put(20, y, "_" * 160)
        if number == len(pages):
            amounts = [Decimal(r[4].replace(",", "")) for p in pages for r in p if r[4]]
            outflow = -sum(a for a in amounts if a < 0)
            inflow = sum(a for a in amounts if a > 0)
            put(
                22,
                y + 10,
                f"支出交易总额:{outflow:,.2f}   收入交易总额:{inflow:,.2f}   "
                f"合计笔数:{len(amounts)}",
            )
        put(22, 570, "打印渠道:手机银行")
        put(400, 580, f"第 {number} 页 / 共 {len(pages)} 页")
    pdf.save(out_dir / "cmbc_debit_203004.pdf")


class _SoFiStatement:
    """SoFi's Letter-size statement: one block of pages per account."""

    FOOTER = "SoFi Checking and Savings accounts are offered through SoFi Bank, N.A., Member FDIC"  # fmt: skip
    PERIOD = "Mar 1, 2030 - Mar 31, 2030"
    ROW_STEP = 24.4

    def __init__(self) -> None:
        # Latin text in the CJK font runs wider than the bank's columns.
        self.pdf = PdfPage(font_size=8, width=612, height=792, fontname="helv")
        self.started = False

    def right(self, x_end: float, y: float, text: str) -> None:
        width = pymupdf.get_text_length(
            text, fontname=self.pdf.fontname, fontsize=self.pdf.font_size
        )
        self.pdf.put(x_end - width, y, text)

    def footer(self, page: int, pages: int) -> None:
        self.pdf.put(20.9, 745, self.FOOTER, 6)
        self.pdf.put(560, 745, f"Page {page} of {pages}", 6)

    def rows(self, y: float, rows: list[tuple[str, ...]]) -> None:
        put = self.pdf.put
        for day, kind, description, amount, balance, txn_id in rows:
            put(20.9, y, day)
            put(105.9, y, kind)
            put(218.9, y, description)
            self.right(501.3, y, amount)
            self.right(591.4, y, balance)
            put(218.9, y + 9.5, f"Transaction ID: {txn_id}")
            y += self.ROW_STEP

    def block(
        self,
        title: str,
        number: str,
        summary: tuple[str, str, str, str, str],
        rows: list[tuple[str, ...]],
        first_page_rows: int = 7,
    ) -> None:
        """Rows newest first, as printed; ``summary`` is current balance,
        monthly interest paid, APY, beginning balance and YTD interest."""
        pdf, put = self.pdf, self.pdf.put
        current, interest, apy, beginning, ytd = summary
        pages = [rows[:first_page_rows]]
        pages += [rows[i : i + 10] for i in range(first_page_rows, len(rows), 10)]
        total = len(pages) + 1

        if self.started:
            pdf.new_page()
        self.started = True
        put(23.9, 38, "Primary Account Holder")
        put(167.7, 38, "Address")
        put(311.7, 38, "Account Number")
        put(23.9, 52, "TEST USER")
        put(167.7, 52, "1 Example St")
        put(311.7, 52, number)
        put(23.9, 66, "Member since Jan 5, 2030")
        put(311.7, 66, "Monthly Statement Period")
        put(167.7, 80, "Sampletown, CA 90000-0000")
        put(311.7, 80, self.PERIOD)
        put(23.9, 125, title, 12)
        put(23.9, 148, "Current Balance")
        put(167.7, 148, "Monthly Interest Paid")
        put(311.7, 148, "Annual Percentage Yield Earned")
        put(23.9, 166, current, 18)
        put(167.7, 166, interest, 18)
        put(311.7, 166, apy, 18)
        put(23.9, 179, "as of Mar 31, 2030")
        put(23.9, 200, "Beginning Balance")
        put(167.7, 200, "Year-to-date Interest Paid")
        put(23.9, 218, beginning, 18)
        put(167.7, 218, ytd, 18)
        put(23.9, 231, "as of Mar 1, 2030")
        put(23.9, 269, "Current balances include the amount of interest paid.")
        put(18.1, 307, "Transaction Details", 11)
        put(18.1, 318, "Balances below are the total funds resulting from the transaction(s) posted on that day.")  # fmt: skip
        put(20.9, 355, title, 12)
        for x, label in [(20.9, "DATE"), (105.9, "TYPE"), (218.9, "DESCRIPTION"), (466, "AMOUNT"), (554, "BALANCE")]:  # fmt: skip
            put(x, 372, label, 7.5)
        self.rows(386, pages[0])
        put(18.1, 580, "Contact Information", 11)
        put(18.1, 600, "Website")
        put(167.7, 600, "Mailing Address")
        put(311.7, 600, "Contact Us")
        put(18.1, 612, "www.example.com")
        put(167.7, 612, "SoFi Bank, N.A.")
        put(311.7, 612, "(000) 000-0000")
        self.footer(1, total)

        for page, page_rows in enumerate(pages[1:], start=2):
            pdf.new_page()
            put(20.9, 30, title, 12)
            self.rows(47, page_rows)
            self.footer(page, total)

        pdf.new_page()
        put(18.1, 26, "Important Information", 11)
        put(18.1, 50, "placeholder-legal-text: terms and disclosures for this account.")
        put(18.1, 70, "SoFi Bank, N.A. Member of FDIC and Equal Housing Lender")
        self.footer(total, total)


@generator("sofi_bank")
def sofi_bank(out_dir: Path) -> None:
    statement = _SoFiStatement()
    statement.block(
        "Checking Account - 1111",
        "100000001111",
        ("$4,273.57", "$2.96", "1.00%", "$3,210.00", "$3.05"),
        [
            ("Mar 31, 2030", "Interest Earned", "Interest earned", "$2.96", "$4,273.57", "309-1"),
            ("Mar 24, 2030", "Debit Card", "STORE-E", "-$19.85", "$4,270.61", "308-900008001"),
            ("Mar 20, 2030", "Bonus", "promo-d bonus", "$147.94", "$4,290.46", "307-900007001"),
            ("Mar 17, 2030", "Deposit", "From Savings - 2222", "$235.38", "$4,142.52", "306-900006002"),
            ("Mar 9, 2030", "Withdrawal", "To Savings - 2222", "-$1,640.00", "$3,907.14", "304-900004001"),
            ("Mar 5, 2030", "Direct Payment", "utility-c payment", "-$87.65", "$5,547.14", "303-900003001"),
            ("Mar 5, 2030", "Debit Card", "MERCHANT B", "-$43.21", "$5,634.79", "302-900002001"),
            ("Mar 2, 2030", "Direct Deposit", "employer-a salary", "$2,468.00", "$5,678.00", "301-900001001"),
        ],
    )  # fmt: skip
    statement.block(
        "Savings Account - 2222",
        "100000002222",
        ("$2,147.35", "$8.19", "4.15%", "$734.54", "$15.26"),
        [
            ("Mar 31, 2030", "Interest Earned", "Interest earned", "$8.19", "$2,147.35", "53-1"),
            ("Mar 17, 2030", "Withdrawal", "To Checking - 1111", "-$235.38", "$2,139.16", "52-900006001"),
            ("Mar 9, 2030", "Deposit", "From Checking - 1111", "$1,640.00", "$2,374.54", "51-900004002"),
        ],
    )  # fmt: skip
    statement.pdf.save(out_dir / "sofi_203003.pdf")


@generator("capitalone_credit")
def capitalone_credit(out_dir: Path) -> None:
    # Tops and x positions follow the bank's US Letter layout. Helvetica keeps
    # the labels about as narrow as the bank's font; china-s Latin glyphs are a
    # full em wide and would run the summary labels into their amounts.
    pdf = PdfPage(font_size=9, width=612, height=792, fontname="helv")
    ascender = pymupdf.Font(pdf.fontname).ascender

    def put(x: float, top: float, text: str, size: float = 9) -> None:
        pdf.put(x, top + ascender * size, text, size)

    def right(x1: float, top: float, text: str, size: float = 9) -> None:
        put(x1 - pymupdf.get_text_length(text, pdf.fontname, size), top, text, size)

    cycle = "12/27/2030 - 01/26/2031"

    def header(number: int) -> None:
        put(553.7, 11.8, f"Page {number} of 2", 8)
        put(115.2, 18.1, "Discover it Card ending in 2468", 8)
        put(115.2, 32.9, "CARDMEMBER SINCE 2030", 8)
        put(115.2, 47.3, f"OPEN TO CLOSE DATE: {cycle}", 8)

    header(1)
    put(41.8, 66.0, "Account Summary", 13)
    put(288.0, 67.0, "Payment Information", 13)
    put(175.7, 70.2, cycle, 8)
    put(288.0, 88.8, "New Balance")
    put(378.2, 88.8, "Minimum Payment")
    put(488.2, 88.8, "Payment Due Date")
    summary = [
        (89.5, "Previous Balance", "$213.46"),
        (117.4, "Transactions", "+ $1,192.18"),
        (131.3, "Cash Advances", "+ $0.00"),
        (145.2, "Fees Charged", "+ $0.00"),
        (159.1, "Interest Charged", "+ $0.00"),
        (219.1, "Credit Line", "$2,647.83"),
        (232.8, "Credit Line Available", "$1,422.33"),
    ]
    for top, label, value in summary:
        put(38.2, top, label)
        right(274.5, top, value)
    # The bank prints this sign as a span of its own, left of the amount.
    put(38.2, 103.4, "Payments and Credits")
    right(274.5, 103.4, "$180.14")
    right(274.5 - pymupdf.get_text_length("$180.14", pdf.fontname, 9) - 2, 103.4, "-")
    # Payment Information values on the summary's lines.
    put(288.0, 103.5, "$1,225.50")
    put(378.2, 103.5, "$37.99")
    put(488.2, 103.5, "02/20/2031")
    put(38.2, 174.3, "New Balance:", 11)
    right(274.5, 174.3, "$1,225.50", 11)
    put(38.2, 380.0, "Pay or manage your account at", 8)
    put(160.0, 380.0, "discover.capitalone.com", 8)

    pdf.new_page()
    header(2)
    put(41.8, 66.7, "Transactions", 13)
    put(418.1, 66.7, "Rewards Summary", 13)
    put(102.5, 90.8, "Visit discover.capitalone.com  to see detailed transactions.")
    # The Rewards Summary column shares tops with the table: CASHBACK BONUS
    # BALANCE sits within a line's tolerance of the column header below it.
    rewards = [
        (87.2, "PREVIOUS BALANCE", "$27.94"),
        (102.3, "EARNED THIS PERIOD", "$14.24"),
        (117.4, "REDEEMED THIS PERIOD", "$0.00"),
        (134.5, "CASHBACK BONUS BALANCE", "$42.18"),
    ]
    for top, label, value in rewards:
        put(414.5, top, label)
        put(575.0, top, value)
    put(418.1, 169.7, "JAN-MAR")
    put(557.5, 169.8, "Activated")

    def section(top: float, title: str, rows: list[tuple[str, str, str]]) -> float:
        put(38.2, top, f"CARDHOLDER A #2468: {title}", 8)
        put(38.2, top + 14.9, "TRANS.", 8)
        put(38.2, top + 24.7, "DATE", 8)
        put(74.2, top + 24.7, title, 8)
        put(371.0, top + 24.7, "AMOUNT", 8)
        top += 37.6
        for day, description, amount in rows:
            put(38.2, top, day)
            put(74.2, top, description)
            right(406.0, top, amount)
            top += 13.9
        return top

    top = section(
        108.6,
        "PAYMENTS AND CREDITS",
        [("01/08", "PAYMENT-A", "- $164.39"), ("01/20", "CREDIT-B", "- $15.75")],
    )
    top = section(
        top - 0.6,
        "PURCHASES",
        [
            # Traded the day before the cycle that posts it.
            ("12/26", "MERCHANT A 800-000-0000 CA", "$42.17"),
            ("12/29", "MERCHANT B 800-000-0000 CA", "$6.58"),
            ("01/03", "MERCHANT C CA", "$125.38"),
            ("01/14", "MERCHANT D 800-000-0000 CA", "$1,018.05"),
        ],
    )
    put(41.8, top + 5.6, "Fees and Interest Charged", 13)
    put(38.2, top + 26.0, "TOTAL FEES FOR THIS PERIOD")
    right(406.0, top + 26.0, "$0.00")
    put(38.2, top + 53.6, "TOTAL INTEREST FOR THIS PERIOD")
    right(406.0, top + 53.6, "$0.00")
    put(41.8, top + 80.9, "Interest Charge Calculation", 13)
    put(38.2, top + 105.4, "TYPE OF BALANCE", 8)
    put(38.2, top + 118.0, "Purchases", 8)
    put(494.4, 759.7, "Continued on next page", 8)
    pdf.save(out_dir / "capitalone_203101.pdf")


@generator("cncbi_credit")
def cncbi_credit(out_dir: Path) -> None:
    # Courier at 8.5pt advances 5.1pt per character, the pitch of the bank's
    # fixed-width body, so each body line is one string padded to its columns.
    size = 8.5
    pitch = 5.1
    origin = 45.5
    ascender = {name: pymupdf.Font(name).ascender for name in ("cour", "helv")}

    def put(x: float, top: float, text: str, font: str = "cour", sz: float = size):
        pdf.put(x, top + ascender[font] * sz, text, sz, fontname=font)

    def right(x1: float, top: float, text: str) -> None:
        put(x1 - pitch * len(text), top, text)

    def row(
        post: str,
        trans: str,
        description: str,
        amount: str,
        city: str = "",
        country: str = "",
        reference: str = "",
    ) -> str:
        cells = [" "] * 98
        for col, text in (
            (0, post),
            (10, trans),
            (19, description),
            (44, city),
            (56, country),
            (60, reference),
        ):
            cells[col : col + len(text)] = text
        number = amount.removesuffix("CR")
        cells[96 - len(number) : 96 + len(amount) - len(number)] = amount
        return "".join(cells).rstrip()

    rates = [
        f"{'':19}*** FINANCE CHARGE ***",
        f"{'':42}ANNUAL RATE{'':10}APR",
        f"{'':19}RETAIL PURCHASE{'':11}29.23%{'':11}33.96%",
        f"{'':19}CASH ADVANCE{'':14}26.70%{'':11}35.10%",
        f"{'':19}*-*-*-*-*-*-* LAST ITEM *-*-*-*-*-*-*",
    ]
    pages = [
        [
            "HKD ACCOUNT NUMBER 6200-0000-1111-3006",
            row("12/02/31", "11/02/31", "SHOP ALPHA LTD", "83.70", "HONG KONG", "HKG", "100000021131000001"),
            row("20/02/31", "20/02/31", "IBANKING PAYMENT FROM 000011112222", "136.80CR"),
            row("09/03/31", "09/03/31", "Card Welcome Offer", "256.64CR"),
            row("09/03/31", "09/03/31", "LAST STATEMENT MONTHLY CASH REBATE", "3.15CR"),
            *rates,
            f"{'':10}{'*' * 73}",
            f"{'':10}*{'':8}PROMO NOTICE A{'':42}7,777  *",
            f"{'':10}{'*' * 73}",
            f"{'':19}CUSTOMER ALERT: PROMO MESSAGE B",
            "RMB ACCOUNT NUMBER 8800-0000-1111-3006",
            row("15/02/31", "14/02/31", "MERCHANT B", "268.40", "CITY-D", "CHN", "100000021431000002"),
            row("28/02/31", "28/02/31", "FPS FUND TRANSFER PAYER-A", "455.09CR"),
            row("03/03/31", "02/03/31", "MERCHANTCWITHAVERYLONGNAMEINCITYXYZ", "1,236.55", "", "CHN", "100000030231000003"),
            row("09/03/31", "09/03/31", "ODD DOLLARS", "1.26CR"),
            f"{'':30}CONTINUE TO NEXT PAGE",
        ],
        rates,
    ]  # fmt: skip
    summaries = [
        ("HKD Account", "6200-0000-1111-3006", 278.5, ["136.80", "396.59", "83.70", "0.00", "0.00", "176.09CR"]),
        ("RMB Account", "8800-0000-1111-3006", 333.0, ["0.00", "456.35", "1,504.95", "0.00", "0.00", "1,048.60"]),
    ]  # fmt: skip
    labels = ["Previous Balance", "Payments/Credits", "Purchases/Debits", "Cash Advance", "Finance Charges", "Statement Balance"]  # fmt: skip
    label_x = [50.0, 150.0, 230.0, 315.0, 395.0, 480.0]
    right_edges = [111.0, 208.5, 290.1, 371.2, 452.9, 535.0]

    pdf = PdfPage(font_size=size)
    for number, body in enumerate(pages, start=1):
        if number > 1:
            pdf.new_page()
        put(220.5, 36.0, "CNCBI GBA DUAL CURRENCY", "helv", 9)
        put(220.5, 46.3, "CREDIT CARD MONTHLY STATEMENT", "helv", 9)
        put(485.2, 63.9, "www.cncbinternational.com", "helv", 7)
        put(500.1, 72.1, f"Page {number} OF {len(pages)}")
        put(377.3, 113.0, "6200000011113006")
        put(474.2, 113.0, "8800000011113006")
        put(101.3, 150.0, "CARDHOLDER A")
        put(335.7, 217.6, "Statement", "helv", 7)
        put(335.7, 224.0, "Date", "helv", 7)
        put(437.9, 215.0, "9 MAR 2031")
        put(335.7, 244.9, "Payment Due Date", "helv", 7)
        put(432.8, 242.3, "30 MAR 2031")
        put(443.0, 269.5, "HKD27600")
        for label, account, top, amounts in summaries:
            put(73.3, top + 3.0, label, "helv", 7)
            put(126.7, top, account)
            for x, text in zip(label_x, labels, strict=True):
                put(x, top + 23.2, text, "helv", 5.4)
            for x1, amount in zip(right_edges, amounts, strict=True):
                # CR prints past the column's right edge.
                right(x1 + pitch * 2 * amount.endswith("CR"), top + 36.3, amount)
        for x, text in ((50.6, "Post Date"), (103.1, "Trans Date"), (237.0, "Description"), (391.0, "Transaction Reference"), (511.4, "Debit/Credit")):  # fmt: skip
            put(x, 394.0, text, "helv", 7)
        for index, text in enumerate(body):
            put(origin, 414.6 + 18.1 * index, text)

    pdf.new_page()
    for index, text in enumerate(
        [
            "Information regarding making minimum payments",
            "MINIMUM PAYMENT",
            "Payment made before 5:00 p.m. is credited on the same day.",
            "12/03/31 A credit limit of HK$9,999 applies to example cards.",
        ]
    ):
        put(45.5, 60.0 + 14.0 * index, text, "helv", 7)
    pdf.save(out_dir / "CNCBI_3006_statement.pdf")


class _HsbcStatement:
    """The HSBC HK card statement, positioned by each cell's top edge.

    Cells are drawn in the PDF base fonts (Courier for the table, Helvetica
    for labels), whose metrics give the bank's column geometry: the table
    font is 4.8pt per character, and continuation pages shift it 1.9pt left.
    """

    pitch = 8.4

    def __init__(self, pages: int) -> None:
        self.pdf = PdfPage(font_size=8.0, width=595.44, height=841.68)
        self.pages = pages
        self.number = 1

    def new_page(self) -> None:
        self.pdf.new_page()
        self.number += 1

    def put(self, x: float, top: float, text: str, font: str = "cobo") -> None:
        size = 6.7 if font == "helv" else 8.0
        baseline = top + pymupdf.Font(font).ascender * size
        self.pdf.put(x, baseline, text, size, fontname=font)

    def words(self, x: float, top: float, text: str) -> None:
        offset = 0
        for word in text.split(" "):
            if word:
                self.put(x + offset * 4.8, top, word)
            offset += len(word) + 1

    def right(self, x1: float, top: float, text: str) -> None:
        self.put(x1 - pymupdf.get_text_length(text, "cobo", 8.0), top, text)

    def heading(self, title: str) -> None:
        self.put(64.3, 56.8, title, "helv")
        self.put(490.0, 112.7, "Page", "helv")
        self.put(515.0, 112.7, f"{self.number} / {self.pages}", "helv")

    def table_header(self, top: float, dx: float, card: str, sub: str, balance: str) -> None:  # fmt: skip
        ccy = _hsbc_currency(sub)
        self.put(66.4 + dx, top, "Account number", "helv")
        self.words(158.6 + dx, top, card)
        self.put(254.6 + dx, top, f"{sub} Sub-account", "helv")
        self.put(360.7 + dx, top, "Statement balance", "helv")
        self.put(499.4 + dx, top, f"{ccy}{balance}")
        top += 25.4 if dx == 0 else 24.9
        for x, label in ((65.7, "Post date"), (97.9, "Trans date"), (266.6, "Description of transaction"), (495.1, f"Amount ({ccy})")):  # fmt: skip
            self.put(x + dx, top, label, "helv")

    def row(self, top: float, dx: float, cells: tuple[str, ...]) -> float:
        post, trans, merchant, city, country, amount, credit, channel = cells
        p = 70.5 + dx
        self.put(p, top, post)
        self.put(p + 32.2, top, trans)
        self.words(p + 66.3, top, merchant)
        if city:
            self.put(p + 191.1, top, city)
            self.put(p + 263.1, top, country)
        self.right(558.0 + dx, top, amount)
        if credit:
            self.put(558.7 + dx, top, "CR", "cour")
        top += self.pitch
        if channel:
            self.words(p + 66.3, top, channel)
            top += self.pitch
        return top

    def closing(self, top: float, dx: float, card: str, balance: str, summary: tuple[str, str] | None) -> None:  # fmt: skip
        p = 70.5 + dx
        if summary:
            self.words(p + 95.1, top, 'Note: "CR" means Credit transaction / balance')
            top += 2 * self.pitch
        self.words(p + 66.3, top, f"**** REWARDCASH SUMMARY FOR CARD NUMBER {card.replace(' ', '')} ****")  # fmt: skip
        self.words(p + 66.3, top + self.pitch, "REWARDCASH EARNED")
        self.put(p + 243.9, top + self.pitch, ":")
        self.put(p + 371.5, top + self.pitch, "5")
        top += 3 * self.pitch
        self.words(p + 66.3, top, "STATEMENT BALANCE")
        self.right(558.0 + dx, top, balance)
        if summary:
            self.words(p + 152.7, top + self.pitch, "***** TRANSACTION SUMMARY *****")
            lines = [("CREDIT/PAYMENT", f"{summary[0]}CR"), ("PURCHASES AND INSTALMENTS", summary[1]), ("TOTAL ACCOUNT BALANCE", balance)]  # fmt: skip
            for i, (label, value) in enumerate(lines, start=2):
                self.words(p + 66.3, top + i * self.pitch, label)
                self.put(p + 243.9, top + i * self.pitch, ":")
                self.put(p + 344.7, top + i * self.pitch, value)

    def first_page(self, card: str, sub: str, previous: str, balance: str) -> float:
        """Draw a sub-account's first page down to its card line; return the next top."""
        ccy = _hsbc_currency(sub)
        self.heading("Statement of HSBC UnionPay Dual Currency Card")
        self.put(64.3, 140.0, "CARDHOLDER A", "helv")
        self.put(64.3, 157.1, "FLAT 1 SAMPLE ROAD", "helv")
        self.put(410.8, 157.1, "Statement Date", "helv")
        self.put(64.3, 168.4, "SAMPLE DISTRICT", "helv")
        for x, part in ((420.0, "03"), (434.4, "JUN"), (453.6, "2030")):
            self.put(x, 168.4, part)
        self.put(344.1, 179.6, "Account Number", "helv")
        self.put(474.7, 179.6, "Credit Limit", "helv")
        self.table_header(236.0, 0.0, card, sub, balance)
        self.words(136.8, 289.6, "PREVIOUS BALANCE")
        self.right(558.0, 289.6, previous)
        self.words(136.8, 314.8, f"{card} CARDHOLDER A")
        self.put(88.0, 712.6, "Statement date", "helv")
        self.put(197.0, 712.6, "Statement balance", "helv")
        self.words(101.0, 721.3, "03 JUN 2030")
        self.put(232.5, 721.3, f"{ccy}{balance}")
        self.put(88.0, 740.0, "Please pay by", "helv")
        self.words(101.0, 750.0, "28 JUN 2030")
        return 323.2

    def information_page(self) -> None:
        self.new_page()
        self.heading("Information about your statement of HSBC UnionPay Dual Currency card(s)")  # fmt: skip
        self.put(64.3, 140.0, "Payment methods", "helv")
        self.put(64.3, 150.0, "Cheques should be crossed and made payable to the Bank", "helv")  # fmt: skip


def _hsbc_currency(sub: str) -> str:
    return "HKD" if sub == "HKD" else "CNY"


@generator("hsbchk_credit")
def hsbchk_credit(out_dir: Path) -> None:
    # Only the PDF is generated; TransactionHistory_8888.csv is hand-written.
    hkd, rmb = "0000 1234 5678 8888", "0000 1234 5678 5555"
    doc = _HsbcStatement(pages=5)

    top = doc.first_page(hkd, "HKD", "317.46", "38.00")
    top = doc.row(top, 0.0, ("20MAY", "19MAY", "IFS PAYMENT - THANK YOU", "", "", "317.46", "CR", ""))  # fmt: skip
    top = doc.row(top, 0.0, ("03JUN", "02JUN", "CAFE-A", "HKG", "HK", "38.00", "", "APPLE PAY-MOBILE:4321"))  # fmt: skip
    doc.closing(top + doc.pitch, 0.0, hkd, "38.00", ("317.46", "38.00"))
    doc.put(562.0, 800.0, "6")
    doc.information_page()

    doc.new_page()
    top = doc.first_page(rmb, "RMB", "528.34", "192.98")
    top = doc.row(top, 0.0, ("08MAY", "07MAY", "IFS PAYMENT - THANK YOU", "", "", "528.34", "CR", ""))  # fmt: skip
    top = doc.row(top, 0.0, ("16MAY", "14MAY", "MERCHANT E", "CHN", "CN", "136.27", "", "UNIONPAY QR"))  # fmt: skip
    top = doc.row(top, 0.0, ("22MAY", "21MAY", "SHOP-F", "CHN", "CN", "91.48", "", "REWARD+ QR"))  # fmt: skip
    doc.put(562.0, 800.0, "7")
    doc.information_page()

    # The RMB table continues on a page that sets it 1.9pt further left.
    doc.new_page()
    dx = -1.9
    doc.heading("Statement of HSBC UnionPay Dual Currency Card")
    doc.table_header(145.3, dx, rmb, "RMB", "192.98")
    top = doc.row(190.0, dx, ("25MAY", "24MAY", "SHOP-F", "CHN", "CN", "91.48", "CR", "REWARD+ QR"))  # fmt: skip
    top = doc.row(top, dx, ("30MAY", "29MAY", "MERCHANT G", "CHN", "CN", "56.71", "", ""))  # fmt: skip
    doc.closing(top + doc.pitch, dx, rmb, "192.98", ("619.82", "284.46"))
    doc.pdf.save(out_dir / "Statement_2030-06.pdf")


@generator("bochk_debit")
def bochk_debit(out_dir: Path) -> None:
    # china-t draws every glyph one em wide, so amounts are placed by their
    # right edge, as the bank right-aligns them; the parser reads that edge.
    pdf = PdfPage(font_size=7.5, fontname="china-t")

    def put(x: float, top: float, text: str, size: float = 7.5) -> None:
        pdf.put(x, top + size, text, size)

    def right(x1: float, top: float, text: str) -> None:
        put(x1 - pymupdf.get_text_length(text, pdf.fontname, pdf.font_size), top, text)

    def page(number: int, footer_top: float) -> None:
        put(57, 113.4, "CUSTOMER NAME", 11)
        put(404, 113.4, "綜合月結單", 15)
        put(404, 135.2, "「理財」客戶號碼")
        right(566, 135.2, "00000000")
        put(404, 149.0, "月結單日期")
        right(566, 149.0, "2030/03/25")
        put(404, 162.1, "頁數")
        right(566, 162.1, f"{number}/2")
        put(57, footer_top, "地址：BANK ADDRESS")
        put(220, footer_top, "「理財」熱線：HOTLINE")
        put(440, footer_top, "網址：www.bochk.com")
        put(500, 820.4, "I/00000000", 6)

    def heading(top: float, name: str, number: str) -> None:
        put(57, top, f"{name} ({number})", 10.5)
        for x, label in [(61, "日期"), (113, "交易摘要"), (346, "存入"), (448, "提取"), (535, "原幣結餘")]:  # fmt: skip
            put(x, top + 17.3, label)

    def row(top: float, day: str, kind: str, deposit: str = "", withdrawal: str = "", balance: str = "") -> None:  # fmt: skip
        put(61, top, day)
        put(113, top, kind)
        for x1, amount in [(359, deposit), (461, withdrawal), (563, balance)]:
            if amount:
                right(x1, top, amount)

    page(1, 805.0)
    put(57, 283.6, "賬戶交易詳情", 13.5)
    put(57, 315.6, "存款", 13.0)
    put(61, 344.2, "儲蓄賬戶", 11.5)
    heading(374.5, "港元儲蓄", "000-000-0-000001-0")
    row(406.2, "2030/02/25", "承前結餘", balance="3,086.52")
    row(419.3, "2030/02/27", "POS轉賬交易", withdrawal="54.29", balance="3,032.23")
    put(113, 428.3, "MCI:2030/02/25/ MERCHANT A")
    put(113, 437.3, "REF0001")
    row(450.5, "2030/02/27", "轉賬交易", deposit="7.93", balance="3,040.16")
    put(113, 459.5, "REBATE MCI:2030/02/25/ HKD")
    put(113, 468.5, "7.93/MERCHANT A REF0001")
    row(481.7, "2030/03/02", "轉賬交易", deposit="9,418.60", balance="12,458.76")
    put(113, 490.7, "FPS/EMPLOYER B")
    put(113, 499.7, "NAME/FRN20300302PAYC00")
    put(113, 508.7, "01")
    row(
        521.9,
        "2030/03/05",
        "自動櫃員機現金交易",
        withdrawal="1,470.00",
        balance="10,988.76",
    )
    put(113, 530.9, "ATM")
    row(544.1, "2030/03/09", "轉賬交易", withdrawal="1,093.45", balance="9,895.31")
    put(113, 553.1, "FPS DD/UTILITY C/REF02")
    row(566.3, "2030/03/20", "利息", deposit="46.27", balance="9,941.58")
    row(579.5, "2030/03/25", "今期結餘", balance="9,941.58")
    heading(598.6, "外幣儲蓄", "000-000-0-000002-0")
    put(113, 630.2, "CNY")
    row(643.4, "2030/03/12", "轉賬交易", deposit="1,742.83", balance="1,742.83")
    put(113, 652.4, "FPS/PAYEE D/FRN203003")
    put(113, 661.4, "12PAYC000000")

    pdf.new_page()
    page(2, 807.9)
    heading(190.3, "外幣儲蓄", "000-000-0-000002-0")
    put(113, 222.0, "CNY")
    row(235.1, "2030/03/18", "轉賬交易", withdrawal="237.61", balance="1,505.22")
    put(113, 244.1, "FPS/PAYEE E/F2030031800")
    row(257.3, "2030/03/20", "利息", deposit="38.64", balance="1,543.86")
    row(270.5, "2030/03/25", "今期結餘", balance="1,543.86")
    put(113, 282.2, "USD")
    row(295.4, "2030/02/25", "承前結餘", balance="4.83")
    row(308.6, "2030/03/25", "今期結餘", balance="4.83")
    put(57, 320.2, "以中銀卡或中銀信用卡於銀行賬戶進行交易時：", 6.5)
    put(57, 365.0, "重要事項", 13.5)
    put(57, 390.0, "placeholder notice text")
    pdf.save(out_dir / "bochk_203003.pdf")


@generator("ccbasia_debit")
def ccbasia_debit(out_dir: Path) -> None:
    # china-t draws every glyph one em wide, so Latin-only cells use helv to
    # keep their real width; amounts are placed by their right edge, which
    # the parser reads.
    pdf = PdfPage(font_size=7, fontname="china-t")

    def put(x: float, top: float, text: str, size: float = 7) -> None:
        font = "helv" if text.isascii() else "china-t"
        pdf.put(x, top + size, text, size, font)

    def right(x1: float, top: float, text: str) -> None:
        put(x1 - pymupdf.get_text_length(text, "helv", 7), top, text)

    def header(number: int) -> None:
        put(63, 126.5, "CUSTOMER NAME", 8)
        put(300, 132.7, "日期 Statement Date", 8)
        put(450, 132.7, "March 31, 2030", 8)
        put(300, 161.7, "頁數 Page", 8)
        put(450, 161.7, f"{number} of", 8)
        put(480, 161.7, "3", 8)
        put(300, 190.7, "客戶熱線 Cust. Hotline", 8)
        put(450, 190.7, "HOTLINE", 8)

    def title() -> None:
        put(72, 335.2, "戶口進支記錄 Detailed Account Activities", 10)

    def row(top: float, day: str, text: str, deposit: str = "", withdrawal: str = "", balance: str = "") -> None:  # fmt: skip
        put(80, top, day)
        put(177, top, text)
        for x1, amount in [(416, deposit), (494, withdrawal), (572, balance)]:
            if amount:
                right(x1, top, amount)

    header(1)
    put(63, 137.1, "ADDRESS LINE 1", 8)
    put(72, 333.6, "財務總結(港元等值)", 10)
    put(200, 340.2, "戶口結餘綜合概況 Consolidated Account Summary", 8)
    put(72, 346.9, "Financial Summary(HKD Equiv.)", 10)

    pdf.new_page()
    header(2)
    title()
    for x, label in [(95.8, "帳戶/交易日期"), (218, "詳情"), (299, "生效日"), (372, "存入"), (450, "支出"), (528, "結餘")]:  # fmt: skip
        put(x, 365.8, label, 8)
    for x, label in [(83.3, "Account/Trans. Date"), (204.4, "Description"), (290.5, "Value Date"), (365.4, "Deposit"), (436.5, "Withdrawal"), (521.5, "Balance")]:  # fmt: skip
        put(x, 376.5, label, 8)
    put(80, 397.0, "多種貨幣儲蓄戶口")
    put(80, 406.3, "Multi-Currency Statement Savings Account")
    put(80, 421.6, "000000000300 - HKD")
    row(436.3, "Feb 28, 30", "上次結餘 BALANCE B/F", balance="4,726.58")
    row(456.3, "Mar 3, 30", "FPS OUT CR:PERSONAL", withdrawal="1,384.27", balance="3,342.31")  # fmt: skip
    put(177, 465.6, "PYMT//PAYEE A")
    put(177, 474.9, "轉帳Fund Transfer")
    row(483.3, "Mar 12, 30", "FPS IN CR:PERSONAL", deposit="8,957.46", balance="12,299.77")  # fmt: skip
    put(177, 492.6, "PYMT//EMPLOYER C")
    put(177, 501.9, "轉帳Fund Transfer")
    row(510.3, "Mar 31, 30", "結息Interest Payment", deposit="0.62", balance="12,300.39")  # fmt: skip
    row(530.3, "Mar 31, 30", "結餘 ENDING BALANCE", balance="12,300.39")
    put(80, 555.6, "000000000300 - CNY")
    row(570.3, "Feb 28, 30", "上次結餘 BALANCE B/F", balance="46.52")
    row(590.3, "Mar 14, 30", "FPS IN CR:PERSONAL", deposit="7,618.35", balance="7,664.87")  # fmt: skip
    put(177, 599.6, "PYMT//PAYEE B")
    put(177, 608.9, "轉帳Fund Transfer")
    row(617.3, "Mar 21, 30", "劃款Transferral", withdrawal="6,904.73", balance="760.14")  # fmt: skip
    row(637.3, "Mar 31, 30", "結餘 ENDING BALANCE", balance="760.14")
    put(80, 657.0, "月結單儲蓄戶口")
    put(80, 667.3, "Statement Savings Account")
    put(80, 682.6, "000000000400 - HKD")
    row(697.3, "Feb 28, 30", "上次結餘 BALANCE B/F", balance="319.76")
    row(717.3, "Mar 31, 30", "結餘 ENDING BALANCE", balance="319.76")
    put(88.2, 741.5, "存款類別/號碼/保證利率", 8)
    for x, label in [(212.5, "生效日"), (279.5, "到期日"), (354.5, "利率"), (414.3, "到期/下期利息"), (519.5, "本金")]:  # fmt: skip
        put(x, 746.8, label, 8)
    put(74.6, 752.2, "Deposit Type/No./Guaranteed", 8)
    for x, label in [(198.7, "Effective Date"), (265.6, "Maturity Date"), (338.8, "Interest Rate"), (417.0, "Interest Due"), (494.8, "Principal Account")]:  # fmt: skip
        put(x, 757.5, label, 8)
    put(123, 762.8, "Rate", 8)

    pdf.new_page()
    header(3)
    title()
    put(77, 397.0, "定期存款")
    put(77, 406.3, "Time Deposit")
    put(77, 421.6, "0000000000000000000*2 - CNY")
    put(197, 421.6, "Mar 21, 30")
    put(264, 421.6, "Jun 21, 30")
    put(369, 421.6, "2.8500%")
    right(477, 421.6, "49.63")
    right(572, 421.6, "6,904.73")
    put(77, 456.5, "如需要提供本行存款戶口號碼予其他機構，請參考以下填寫方法：", 8)
    put(77, 477.8, "You may follow the below instructions when providing the Bank's deposit account number to other institutions.", 8)  # fmt: skip

    # The bank appends a page without any text.
    pdf.new_page()
    pdf.save(out_dir / "ccbasia_203003.pdf")


@generator("cncbi_debit")
def cncbi_debit(out_dir: Path) -> None:
    # Only the PDF is generated; CNCBI_2030_09.csv is hand-written. Its period
    # ends before the CSV's begins, as the two sources are not deduplicated.
    pdf = PdfPage(font_size=7.0, fontname="helv")

    def put(x: float, top: float, text: str, size: float = 7.0) -> None:
        font = "china-t" if any(ord(char) > 0xFF for char in text) else "helv"
        pdf.put(x, top + size, text, size, font)

    def right(x1: float, top: float, text: str, size: float = 7.0) -> None:
        put(x1 - pymupdf.get_text_length(text, "helv", size), top, text, size)

    def page(number: int) -> None:
        put(56.7, 88.1, "綜合月結單", 11.0)
        put(56.7, 102.7, "CONSOLIDATED STATEMENT", 11.0)
        put(389.8, 105.7, "截數及發出", 8.0)
        put(442.9, 105.7, "Statement and", 8.0)
        right(565.5, 105.7, "30 Aug, 2030", 8.0)
        put(389.8, 116.3, "日期", 8.0)
        put(442.9, 116.3, "Issue Date", 8.0)
        put(389.8, 129.5, "頁數", 8.0)
        put(442.9, 129.5, "Page Number", 8.0)
        right(565.5, 129.5, f"{number} of 2", 8.0)
        put(56.7, 785.8, "FORM-CODE-0", 6.0)
        put(248.9, 785.8, "00000000", 6.0)

    def title(top: float, cn: str, en: str) -> None:
        put(56.7, top, cn, 10.0)
        put(56.7 + 10.0 * len(cn), top, en, 10.0)

    def block(top: float, number: str, currency: str) -> float:
        put(58.7, top, "綜合貨幣結單儲蓄戶口", 8.0)
        put(58.7, top + 12.0, "Multi-currencies Statement Savings Account", 8.0)
        put(58.7, top + 40.7, "賬戶號碼")
        put(86.7, top + 40.7, f"Account No: {number}")
        put(204.1, top + 40.7, "貨幣")
        put(218.1, top + 40.7, f"CCY : {currency}")
        put(280.3, top + 40.7, "賬戶持有人")
        put(315.3, top + 40.7, "Account Holder(s) : CUSTOMER NAME")
        for x, label in [(75.2, "日期"), (194.0, "進支詳情"), (344.2, "支出"), (430.2, "存入"), (516.6, "結餘")]:  # fmt: skip
            put(x, top + 54.0, label)
        for x, label in [(74.8, "Date"), (178.0, "Transaction Details"), (333.9, "Withdrawal"), (425.3, "Deposit"), (510.9, "Balance")]:  # fmt: skip
            put(x, top + 63.4, label)
        return top + 75.8

    def row(top: float, day: str, cn: str, en: str, withdrawal: str = "", deposit: str = "", balance: str = "") -> float:  # fmt: skip
        put(58.7, top, day)
        put(109.7, top, cn)
        put(218.4, top, en)
        for x1, amount in [(388.5, withdrawal), (474.5, deposit), (561.3, balance)]:
            if amount:
                right(x1, top, amount)
        return top + 11.2

    def line(top: float, x: float, text: str) -> float:
        put(x, top, text)
        return top + 10.8

    def summary(top: float, withdrawal: str, deposit: str) -> float:
        put(109.7, top, "進支摘要")
        put(137.7, top, "Transaction Summary")
        right(388.5, top, withdrawal)
        right(474.5, top, deposit)
        return top + 29.4

    page(1)
    put(56.7, 140.0, "CUSTOMER NAME", 8.0)
    title(249.6, "您的財務概況", "Your Portfolio Summary")
    put(84.9, 447.6, "Deposits")
    right(303.9, 447.6, "12,827.66")

    pdf.new_page()
    page(2)
    title(159.8, "賬戶進支記錄", "Account Activities")
    title(185.9, "存款", "Deposits")
    top = block(215.3, "000-0-00000900", "HKD")
    top = row(top, "01/08/2030", "承上結餘", "B/F BALANCE", balance="7,346.91")
    top = row(top, "01/08/2030", "轉數快", "FPS Local/Overseas", deposit="5,927.48", balance="13,274.39")  # fmt: skip
    top = line(top, 218.4, "TRF CR")
    top = line(top, 109.7, "FICT3008010000000011 EMPLOYER A")
    top = row(top, "07/08/2030", "多幣扣賬卡", "MCY Debit Card", withdrawal="314.27", balance="12,960.12")  # fmt: skip
    top = line(top, 109.7, "(Apple Pay: 0000)")
    top = line(top, 110.5, "MERCHANT C CITY D HKG TRAN DATE 06/08/2030")
    top = row(top, "07/08/2030", "現金回贈", "Cash Rebate", deposit="3.65", balance="12,963.77")  # fmt: skip
    top = line(top, 110.5, "MERCHANT C CITY D HKG")
    top = row(top, "15/08/2030", "本行內部轉賬支出", "Int. Transfer W/D", withdrawal="869.53", balance="12,094.24")  # fmt: skip
    top = row(top, "30/08/2030", "利息存入", "Interest Credit", deposit="1.97", balance="12,096.21")  # fmt: skip
    top = row(top, "30/08/2030", "賬戶結餘", "C/F BALANCE", balance="12,096.21")
    top = summary(top + 1.5, "1,183.80", "5,933.10")
    top = block(top, "000-0-00000700", "CNY")
    top = row(top, "01/08/2030", "承上結餘", "B/F BALANCE", balance="731.45")
    top = row(top, "30/08/2030", "賬戶結餘", "C/F BALANCE", balance="731.45")
    top = summary(top + 1.5, "0.00", "0.00")
    title(top, "信用卡", "Credit Cards")
    put(58.7, top + 25.6, "Credit Card Account", 8.0)
    put(87.5, top + 65.4, "Account No: 0000-0000-0000-0000")
    put(229.4, top + 65.4, "CCY : HKD")
    title(top + 116.0, "", "Relationship Balance")
    put(260.7, top + 176.0, "***** END OF STATEMENT *****")
    put(59.5, top + 196.0, "Bank Service Fees & Charges posted at our website www.cncbinternational.com")  # fmt: skip

    pdf.new_page()
    put(56.7, 100.0, "Important notices placeholder www.cncbinternational.com")
    pdf.save(out_dir / "CNCBI_2030-08_statement.pdf")


@generator("ccbasia_credit")
def ccbasia_credit(out_dir: Path) -> None:
    # Latin cells use helv: china-t draws every glyph one em wide, so the
    # fixed-width New Activity cell would run into the reference column.
    # Each cell is one insert_text call, so it stays one span.
    card = "0000 0000 0000 0386"
    product = "TRAVO World Mastercard"
    bank_notice = "Please read the CCB (Asia) Credit Card cardmember agreement before using the card."  # fmt: skip
    rows = [
        (
            "Mar 03,2030",
            "Mar 05,2030",
            "MERCHANT-A",
            "CITY-X",
            "CN",
            "HKD 73.84",
            "CNY 64.09",
            "1.1521",
        ),  # fmt: skip
        (
            "Mar 08,2030",
            "Mar 09,2030",
            "SHOP B",
            "City-Y",
            "CN",
            "HKD 2,317.46",
            "CNY 2,011.51",
            "1.1521",
        ),  # fmt: skip
        (
            "Mar 11,2030",
            "Mar 12,2030",
            "REBATE-C",
            "CASHBACK",
            "HK",
            "HKD 12.67 CR",
            "CNY 11.03 CR",
            "1.1487",
        ),  # fmt: skip
    ]
    summary_values = ["0.00", "12.67", "2,391.30", "0.00", "0.00", "2,378.63", "2,378.63"]  # fmt: skip
    summary_centres = [87.0, 164.5, 244.5, 321.0, 395.0, 468.5, 532.0]
    pdf = PdfPage(font_size=7, fontname="china-t")

    def put(x: float, top: float, text: str, size: float = 7) -> None:
        font = "helv" if text.isascii() else "china-t"
        pdf.put(x, top + size, text, size, font)

    def centred(centre: float, top: float, text: str) -> None:
        put(centre - pymupdf.get_text_length(text, "helv", 7) / 2, top, text)

    def marker(number: int) -> None:
        put(517.8, 12.6, f"Page  {number}  of  3")

    def activity_header(top: float) -> None:
        for x, text in [(67.4, "Trans Date"), (125.3, "Post Date"), (253.7, "New Activity"), (406.7, "Reference No."), (500.5, "Amount(HKD)")]:  # fmt: skip
            put(x, top, text)
        for x, text in [(71.5, "交易日期"), (128.5, "過賬日期"), (257.5, "本月之賬項"), (416.5, "參考編號"), (503.5, "金額（港幣）")]:  # fmt: skip
            put(x, top + 9.3, text)

    def summary_title(top: float) -> None:
        put(57, top, f"Transaction Summary 交易摘要   {card}", 8)
        put(217, top + 18.6, "Purchase/ Other")
        put(504, top + 18.6, "BALANCE  TO BE")
        for x, text in [(58.5, "Previous Balance"), (137.8, "Payment/Credit"), (297.4, "Cash Advance"), (367.4, "Finance Charges"), (446.8, "New Balance")]:  # fmt: skip
            put(x, top + 23.3, text)
        for x, text in [(123, "-"), (201.9, "+"), (230.7, "Charges"), (281.9, "+"), (354.9, "+"), (429.9, "="), (523.5, "PAID")]:  # fmt: skip
            put(x, top + 27.9, text)
        for x, text in [(62.5, "上次月結單結欠"), (138.5, "已繳付款額/進賬"), (307, "現金透支"), (381, "財務費用"), (454.5, "本月結餘")]:  # fmt: skip
            put(x, top + 32.6, text)
        put(222, top + 37.3, "消費/其他費用")
        put(518, top + 37.3, "應付結欠")

    lines: list[list[tuple[float, str]]] = []
    for reference, (trans, post, merchant, city, country, amount, fx, rate) in enumerate(rows, start=1):  # fmt: skip
        lines.append([(63, trans), (120, post), (176, f"{merchant:<25}{city:<13}{country}"), (384, str(reference) * 23), (487, amount)])  # fmt: skip
        lines.append([(176, "FOREIGN CURRENCY AMOUNT"), (384, fx)])
        lines.append([(176, f"EXCHANGE RATE *(INCL. FEES): {rate}")])

    marker(1)
    put(494.0, 22.6, "000000000000000000")
    put(327.0, 79.0, "PPS Merchant Code 繳費靈編號")
    put(57.0, 84.5, "Credit Card Statement 信用卡月結單", 8)
    put(327.0, 109.6, "Statement Date 月結單截數日：Mar 17,2030")
    put(66.0, 126.3, "CARDHOLDER A")
    put(66.0, 136.3, "ADDRESS LINE 1")
    # The labels sit left of the bank's 325pt, as china-t draws them wider.
    for top, label, value in [
        (129.3, "Combined Credit Limit綜合信用額*：", "HKD 9,300.00"),
        (140.3, "Available Credit Limit尚餘信用額：", "HKD 6,921.37"),
        (151.3, "Total Outstanding Balance總結欠：", "HKD 2,378.63"),
        (161.6, "", "RMB 0.00"),
        (181.3, "Overlimit Amount超額部份", "HKD 0.00"),
    ]:
        if label:
            put(235.0, top, label)
        put(452.0, top, value)
    put(57.0, 244.3, "Please settle the HKD and RMB card accounts separately.")
    put(57.0, 373.2, "Summary of Your Credit Card Account (s) 閣下之信用卡戶口總覽", 8)
    for x, text in [(90.7, "Card Account"), (176.9, "Account"), (216.9, "Statement Balance"), (287.4, "Balance  to be paid"), (358.3, "Minimum Payment"), (432.3, "Autopay Amount"), (500.8, "Payment Due Date")]:  # fmt: skip
        put(x, 389.3, text)
    for x, text in [(95.5, "信用卡戶口"), (175.8, "Currency"), (230.0, "月結單結餘"), (304.5, "應付結欠"), (372.0, "最低還款額"), (439.5, "自動轉賬金額"), (514.0, "到期還款日")]:  # fmt: skip
        put(x, 398.6, text)
    put(176.5, 408.0, "戶口幣種")
    put(62.0, 420.5, product)
    for x, text in [(174.0, "HKD"), (217.0, "2,378.63"), (288.0, "2,378.63"), (359.0, "147.29"), (430.0, "0.00"), (501.0, "Apr 06,2030")]:  # fmt: skip
        put(x, 425.1, text)
    put(62.0, 429.8, card.replace(" ", "-"))
    put(57.0, 456.2, "Summary of Your Consolidated Bonus Points 閣下之綜合積分總覽", 8)
    for x, text in [(71.9, "Previous Balance"), (162.0, "Points Earned"), (240.6, "Points Redeemed"), (328.7, "Points Adjusted"), (404.3, "Total Points Available"), (494.9, "Points Expiry Date")]:  # fmt: skip
        put(x, 472.3, text)
    for x, text in [(65.0, "0"), (150.0, "230"), (235.0, "0"), (320.0, "0"), (405.0, "230"), (490.0, "Dec 31,2030")]:  # fmt: skip
        put(x, 508.1, text)
    put(62.0, 587.2, "Your Card Activities  閣下之信用卡進支記錄", 8)
    put(379.0, 593.6, f"7-11(CMC){card} 000")
    put(62.0, 618.6, f"{product}  {card}")
    activity_header(636.0)
    put(176.0, 660.3, f"{card} CARDHOLDER A")
    # The page break falls inside the second row, as on the bank's statement.
    for index, line in enumerate(lines[:4]):
        for x, text in line:
            put(x, 677.3 + 17.0 * index, text)

    pdf.new_page()
    marker(2)
    activity_header(74.0)
    for index, line in enumerate(lines[4:]):
        for x, text in line:
            put(x, 98.3 + 17.0 * index, text)
    put(57.0, 200.9, "A 1% handling fee applies to HKD transactions processed outside Hong Kong.")  # fmt: skip
    put(57.0, 210.2, "*Fees relating to foreign currency transaction are included in the amount.")  # fmt: skip
    summary_title(732.2)

    pdf.new_page()
    marker(3)
    summary_title(57.6)
    for centre, value in zip(summary_centres, summary_values, strict=True):
        centred(centre, 130.6, value)
    put(57.0, 149.2, f"Fees & Charges, Finance Charges Summary 收費及費用、財務費用摘要   {card}", 7)  # fmt: skip
    for x, text in [(123.7, "Transaction Type"), (189.7, "Balance Amount"), (256.3, "Fees & Charges"), (384.6, "Per Annum Rate"), (456.5, "APR Rate"), (503.6, "Program End Date")]:  # fmt: skip
        put(x, 172.1, text)
    for x, text in [(73.5, "Standard"), (195.4, "HKD 2,378.63"), (267.3, "HKD 0.00"), (333.3, "HKD 0.00"), (400.0, "13.47%"), (460.0, "22.22%"), (527.8, "N/A")]:  # fmt: skip
        put(x, 204.1, text)
    put(57.0, 256.2, "*** End of Statement***")
    put(57.0, 284.1, bank_notice)
    pdf.save(out_dir / "2030-03_ccbasia_credit_statement.pdf")


@generator("icbcasia_debit")
def icbcasia_debit(out_dir: Path) -> None:
    # china-s draws every glyph one em wide, so Latin-only cells use helv to
    # keep their real width; amounts are placed by their right edge, which
    # the parser reads.
    pdf = PdfPage(font_size=8.0, fontname="china-s")
    account = "000-000-00000-0"
    customer = "000000000000000"
    statement_date = "2030/07/23"
    opening = "2030/06/24"

    def put(x: float, top: float, text: str, size: float = 8.0) -> None:
        font = "helv" if text.isascii() else "china-s"
        pdf.put(x, top + size, text, size, font)

    def right(x1: float, top: float, text: str) -> None:
        put(x1 - pymupdf.get_text_length(text, "helv", 8.0), top, text)

    def page_header(number: int) -> None:
        put(368.5, 28.4, "中國工商銀行（亞洲）有限公司", 7.0)
        put(368.5, 36.7, "BANK ADDRESS LINE", 6.5)
        put(368.5, 82.8, "www.icbcasia.com", 6.5)
        for x, text in [(56.7, "客户号码"), (170.1, customer), (353.8, "结单日期"), (389.8, statement_date), (521.7, "页数"), (541.7, str(number)), (549.7, "of"), (560.4, "2")]:  # fmt: skip
            put(x, 136.5, text)

    def columns(top: float) -> None:
        for x, label in [(77.3, "日期"), (173.1, "摘要"), (251.1, "货币"), (308.7, "支出"), (401.0, "存入"), (493.4, "结余"), (553.6, "注")]:  # fmt: skip
            put(x, top, label)

    def row(top: float, day: str, text: str, currency: str, deposit: str = "", balance: str = "") -> None:  # fmt: skip
        put(68.0, top, day)
        x = 114.0
        for word in text.split(" "):
            put(x, top, word)
            x += pymupdf.get_text_length(word + " ", "helv" if word.isascii() else "china-s", 8.0)  # fmt: skip
        put(251.1, top, currency)
        for x1, amount in [(451.7, deposit), (545.4, balance)]:
            if amount:
                right(x1, top, amount)

    def quiet(top: float, name: str, currency: str, balance: str) -> None:
        put(59.5, top, name)
        row(top + 14.2, opening, "承上结余", currency, balance=balance)
        row(top + 28.4, statement_date, "户口结余", currency, balance=balance)

    page_header(1)
    put(56.7, 150.7, "CUSTOMER NAME")
    put(56.7, 159.8, "ADDRESS LINE 1")
    put(56.7, 339.4, "户口摘要")
    put(56.7, 360.5, "综合理财户口")
    # A machine string printed up the right margin, as the bank does.
    pdf.page.insert_text((585, 650), f"0-0+-E-N-000-{customer}", fontname="helv", fontsize=7, rotate=90)  # fmt: skip
    put(56.7, 582.6, "户口进支")
    put(56.7, 603.8, "综合理财户口")
    columns(620.2)
    put(59.5, 632.7, "綜合賬戶        账户号码：")
    put(163.5, 632.7, account)
    quiet(646.9, "港元往來", "HKD", "0.00")
    put(59.5, 717.8, "港元儲蓄")
    row(732.0, opening, "承上结余", "HKD", balance="65.26")

    # The bank inserts a form between the two statement pages.
    pdf.new_page()
    put(29.2, 43.4, "更改地址通知书", 12.0)
    put(29.2, 68.5, "请填妥下列表格并寄回", 10.0)
    put(242.6, 257.8, "存户核对收支项目对账表", 10.0)
    put(28.5, 522.5, "各种交易代码：", 12.0)
    put(31.3, 700.9, "IND", 10.0)
    put(92.3, 700.9, "利息存入", 10.0)

    pdf.new_page()
    page_header(2)
    columns(156.5)
    row(169.0, statement_date, "户口结余", "HKD", balance="65.26")
    quiet(211.5, "美元往來", "USD", "0.00")
    quiet(282.4, "人民幣往來", "CNY", "0.00")
    put(59.5, 353.2, "人民幣儲蓄")
    row(367.4, opening, "承上结余", "CNY", balance="4,182.56")
    row(381.6, "2030/07/09", "FPS Transfer", "CNY", deposit="905.43", balance="5,087.99")  # fmt: skip
    put(114.0, 390.7, "(FRN20300709PAYC0000000000005)")
    row(398.7, "2030/07/20", "利息存入", "CNY", deposit="2.37", balance="5,090.36")
    row(412.9, statement_date, "户口结余", "CNY", balance="5,090.36")
    put(114.0, 441.2, "进支摘要")
    right(360.6, 441.2, "0.00")
    right(451.7, 441.2, "907.80")
    put(56.7, 485.8, "备注：")
    put(79.4, 513.2, "DR - 负结余")

    # The bank appends a page without any text.
    pdf.new_page()
    pdf.save(out_dir / "icbcasia_203007.pdf")


@generator("dbshk_debit")
def dbshk_debit(out_dir: Path) -> None:
    # The bank writes one span per word: CJK runs use china-t, Latin runs helv
    # (china-t draws every glyph one em wide), and a CJK run touching a Latin
    # one forms one word. Amounts are placed by their right edge.
    pdf = PdfPage(font_size=7, width=842, height=595, fontname="china-t")
    account = "000-000-000000600"
    statement_date = "30-APR-2030"
    pages = 5

    def put(x: float, top: float, text: str, size: float = 7) -> float:
        font = "helv" if text.isascii() else "china-t"
        pdf.put(x, top + size, text, size, font)
        return x + pymupdf.get_text_length(text, font, size)

    def words(x: float, top: float, text: str, size: float = 7) -> None:
        gap = False
        for piece in re.findall(r"[^\x00-\x7f]+|[\x00-\x7f]+", text):
            if gap or piece.startswith(" "):
                x += 2.3
            x = put(x, top, piece.strip(), size)
            gap = piece.endswith(" ")

    def right(x1: float, top: float, text: str, size: float = 7) -> None:
        put(x1 - pymupdf.get_text_length(text, "helv", size), top, text, size)

    def furniture(number: int, *, dated: bool) -> None:
        for x, text in [(34.0, "頁"), (46.0, "Page:"), (72.5, f"{number - 1}/{pages - 1}")]:  # fmt: skip
            put(x, 59.5, text, 9)
        if dated:
            put(649.0, 70.0, "零售產品組合", 8)
            put(660.5, 87.1, "結單日期", 8)
            put(696.5, 87.1, f"Statement as of: {statement_date}", 8)
        put(39.0, 543.8, "星展銀行(香港)有限公司", 7.5)
        put(130.0, 543.8, "DBS Bank (Hong Kong) Limited (CE Number: XXX000)", 7.5)
        put(39.0, 551.9, "BANK ADDRESS", 7.5)
        put(726.0, 560.0, "S/N:000000", 7.5)

    def title() -> None:
        put(37.3, 87.6, "戶口總覽及交易詳情", 13)
        put(164.9, 87.6, "Summary & Transaction History", 13)

    def table_header(top: float) -> None:
        put(36.9, top, "多種貨幣儲蓄戶口", 10)
        for x, text in [(121.7, "Multi-Currency Savings Account"), (284.5, "Account"), (322.9, f"Number:   {account}")]:  # fmt: skip
            put(x, top + 0.8, text, 9)
        words(37.4, top + 17.5, "交易詳情 Transaction History", 8)
        for x, text in [(37.4, "交易日期"), (186.9, "交易詳情"), (305.4, "貨幣"), (394.3, "存入"), (489.0, "支出"), (583.6, "結餘")]:  # fmt: skip
            put(x, top + 33.1, text, 8)
        for x, text in [(37.4, "Transaction"), (79.0, "Date"), (183.1, "Transaction"), (305.9, "CUR"), (380.8, "Deposits"), (467.6, "Withdrawal"), (572.8, "Balance")]:  # fmt: skip
            put(x, top + 42.8, text)

    def row(top: float, day: str, text: str, cur: str, deposit: str = "", withdrawal: str = "", balance: str = "") -> float:  # fmt: skip
        put(37.4, top, day)
        words(102.1, top, text)
        put(305.8, top, cur)
        for x1, amount in [(410.3, deposit), (505.0, withdrawal), (599.6, balance)]:
            if amount:
                right(x1, top, amount)
        return top + 7.0

    def detail(top: float, text: str) -> float:
        put(102.1, top, text)
        return top + 7.0

    def opening(top: float, cur: str, balance: str) -> float:
        return row(top, "01-APR-2030", "承上結餘 BALANCE BROUGHT FORWARD", cur, balance=balance) + 5.7  # fmt: skip

    def closing(top: float, cur: str, balance: str, hkd: str | None) -> float:
        top = row(top, statement_date, "戶口結餘 CLOSING BALANCE", cur, balance=balance)
        if hkd is not None:
            put(305.8, top, "HKD")
            right(599.6, top, hkd)
            top += 7.0
        return top + 5.7

    put(127.6, 99.6, "CUSTOMER NAME")
    put(127.6, 108.6, "ADDRESS LINE 1")
    for x, text in [(633.3, "截至"), (661.3, "As"), (679.3, "of"), (693.3, statement_date)]:  # fmt: skip
        put(x, 558.4, text, 12)

    pdf.new_page()
    furniture(2, dated=True)
    words(36.9, 112.0, "綜合月結單概況 Consolidated Statement Overview", 9)
    words(36.9, 130.1, "零售產品組合概要 Retail Products Portfolio Summary", 9)
    words(491.1, 130.1, "港幣等值 HKD equivalent", 9)
    words(36.9, 145.4, "港幣存款 HKD Deposits", 8)
    right(595.9, 146.3, "2,425.28", 8)
    words(36.9, 159.6, "外幣存款 FCY Deposits", 8)
    right(595.9, 160.4, "3,084.47", 8)
    words(36.9, 174.0, "總計 Total", 8)
    right(595.9, 174.8, "5,509.75", 8)

    pdf.new_page()
    furniture(3, dated=True)
    words(36.9, 87.6, "零售資產分佈 Retail Asset Allocation", 11)
    words(36.9, 110.0, "港幣存款 HKD Deposits", 8)
    for x1, amount in [(400.0, "2,425.28"), (500.0, "2,425.28"), (595.9, "44.0%")]:
        right(x1, 110.0, amount, 8)

    pdf.new_page()
    furniture(4, dated=False)
    title()
    words(36.9, 108.9, "現金 Cash", 11)
    put(632.8, 108.9, "Notes:", 7.5)
    table_header(149.3)
    top = opening(207.9, "AUD", "0.00")
    put(632.8, 207.9, "NOTE TEXT A", 7.5)
    top = closing(top, "AUD", "0.00", "0.00")
    top = opening(top, "CNY", "0.00")
    top = row(top, "03-APR-2030", "轉賬存入 TRF DEP PAYER A", "CNY", deposit="3,817.42", balance="3,817.42")  # fmt: skip
    top = detail(top, "FRN20300403PAYC0000000000") + 5.7
    top = row(top, "09-APR-2030", "銀聯APPLE PAY支付 UPI APPLE PAY MERCHANT B", "CNY", withdrawal="1,246.85", balance="2,570.57")  # fmt: skip
    top = detail(top, "STORE B")
    top = detail(top, "000001") + 5.7
    top = row(top, "15-APR-2030", "銀聯二維碼支付 UPI QR PAY MERCHANT C", "CNY", withdrawal="71.36", balance="2,499.21")  # fmt: skip
    top = detail(top, "000002") + 5.7
    top = row(top, "30-APR-2030", "利息 INTEREST", "CNY", deposit="0.62", balance="2,499.83")  # fmt: skip
    top = detail(top, "INTEREST POSTING") + 5.7
    top = closing(top, "CNY", "2,499.83", "2,713.18")
    top = opening(top, "HKD", "2,639.18")
    top = row(top, "11-APR-2030", "流動理財轉賬提取 MB TRF W/D 000000002", "HKD", withdrawal="214.53", balance="2,424.65")  # fmt: skip
    top = detail(top, "00000000000000000003") + 5.7
    top = row(top, "30-APR-2030", "利息 INTEREST", "HKD", deposit="0.63", balance="2,425.28")  # fmt: skip
    top = detail(top, "INTEREST POSTING") + 5.7
    top = closing(top, "HKD", "2,425.28", None)
    words(37.4, top, "下頁待續 Continued into next page")

    pdf.new_page()
    furniture(5, dated=False)
    title()
    table_header(109.3)
    words(37.4, 167.9, "承接上頁 Continued from previous page")
    top = opening(180.6, "USD", "386.24")
    top = row(top, "22-APR-2030", "CR REF0000001 REF0000002 PAYER D", "USD", deposit="1,158.67", balance="1,544.91")  # fmt: skip
    top = detail(top, "REF0000002 PAYER D") + 5.7
    top = row(top, "25-APR-2030", "轉賬提取 TRANSFER WITHDRAWAL 000000001", "USD", withdrawal="1,497.36", balance="47.55")  # fmt: skip
    top = detail(top, "TO PAYEE E") + 5.7
    closing(top, "USD", "47.55", "371.29")

    pdf.new_page()
    furniture(6, dated=False)
    title()
    words(36.9, 110.3, "其他 Others", 11)
    put(36.9, 141.0, "INSURER PLAN TITLE", 9)
    right(599.6, 160.0, "3,275.00")
    pdf.save(out_dir / "dbshk_203004.pdf")


# Left edge of each 微众银行 column's text; amounts and balances are
# right-aligned at the x1 of their column.
_WEBANK_X = {
    "date": 37.2,
    "counterparty": 82.04,
    "counterparty_account": 140.06,
    "counterparty_bank": 224.46,
    "summary": 282.49,
    "remark": 340.51,
    "card": 385.35,
}
_WEBANK_X1 = {"amount": 494.8, "balance": 560.7}
_WEBANK_LABELS = ("交易日期", "对方户名", "对方账号", "对方行名", "摘要", "备注", "交易卡号", "交易金额", "账户余额")  # fmt: skip
_WEBANK_ENGLISH = ("Date", "Name", "Account", "Bank", "Description", "Remark", "Card No.", "Amount(CNY)", "Balance(CNY)")  # fmt: skip
_WEBANK_SINGLE = ("date", "summary", "amount", "balance")


class _WeBankDetails:
    """A 微众银行 客户交易明细表: cells placed by their top, as the parser reads them.

    Digits and Latin text use Helvetica, as ``china-s`` gives them a full em.
    A header value sits more than 10pt right of its label, so the two stay
    separate cells.
    """

    def __init__(self, account: str, start: date, end: date, pages: int) -> None:
        self.pdf = PdfPage(font_size=8.0)
        self.account = account
        self.start = start
        self.end = end
        self.pages = pages
        self.number = 1

    def put(self, x: float, top: float, text: str, size: float = 8.0) -> None:
        font = "helv" if text.isascii() else "china-s"
        self.pdf.put(x, top + pymupdf.Font(font).ascender * size, text, size, fontname=font)  # fmt: skip

    def labelled(self, x: float, top: float, label: str, value: str, size: float = 10.0) -> None:  # fmt: skip
        self.put(
            x - pymupdf.get_text_length(label, "china-s", size) - 12, top, label, size
        )
        self.put(x, top, value, 10.0)

    def header(self) -> None:
        self.put(193.95, 71.96, "深圳前海微众银行客户交易明细表", 14)
        self.put(162.45, 91.96, "BANK ACCOUNT TRANSACTION DETAILS", 14)
        self.put(110.07, 112.4, "账号/卡号：", 10)
        self.put(169.07, 117.4, self.account, 10)
        self.put(78.21, 122.4, "Account/Card No.：", 5)
        self.labelled(169.07, 140.4, "户名：", "测试用户")
        self.labelled(432.83, 140.4, "币种：", "人民币")
        self.labelled(169.07, 150.4, "Account Name：", "CESHI YONGHU", 5)
        self.labelled(432.83, 150.4, "Currency：", "CNY", 5)
        for x, label, iso_label, day in (
            (169.07, "起始日期：", "Start Date(YYYY-MM-DD)：", self.start),
            (432.83, "终止日期：", "End Date(YYYY-MM-DD)：", self.end),
        ):
            self.labelled(x, 168.4, label, f"{day.year}年{day.month:02d}月{day.day:02d}日")  # fmt: skip
            self.labelled(x, 178.4, iso_label, day.isoformat(), 5)
        for x, label, english in zip(
            [*_WEBANK_X.values(), 462.76, 528.7], _WEBANK_LABELS, _WEBANK_ENGLISH, strict=True
        ):  # fmt: skip
            self.put(x, 194.12, label)
            self.put(x, 202.12, english, 6)

    def footer(self, top: float) -> None:
        self.put(169.7, top, f"第{self.number}页共{self.pages}页")
        self.put(298.95, top, "打印时间：2031-04-01 09:00:00")
        self.put(35.2, 799.78, "微众银行", 7)
        self.put(35.2, 810.92, "WeBank Co.,Ltd.")

    def next_page(self, footer_top: float) -> None:
        self.footer(footer_top)
        self.pdf.new_page()
        self.number += 1
        self.header()

    def cells(self, top: float, cells: dict[str, list[str]], single_shift: float = 0.0) -> float:  # fmt: skip
        """Draw one row (or part of one) centred on its tallest cell; return its last line's top."""
        n = max(len(lines) for lines in cells.values())
        centre = top + 4 * (n - 1)
        for column, lines in cells.items():
            for j, text in enumerate(lines):
                line_top = centre + 8 * (j - (len(lines) - 1) / 2)
                if column in _WEBANK_SINGLE:
                    line_top += single_shift
                if column in _WEBANK_X1:
                    x = _WEBANK_X1[column] - pymupdf.get_text_length(text, "helv", 8.0)
                else:
                    x = _WEBANK_X[column]
                self.put(x, line_top, text)
        return centre + 4 * (n - 1)


def _webank_row(
    day: str,
    summary: str,
    amount: str,
    balance: str,
    payee: str = "",
    account: str = "",
    bank: str = "",
    remark: str = "",
    card: str = "62000000000|00008521",
) -> dict[str, list[str]]:
    """One table row; "|" marks where a cell wraps onto its next line."""
    texts = {
        "date": day,
        "counterparty": payee,
        "counterparty_account": account,
        "counterparty_bank": bank,
        "summary": summary,
        "remark": remark,
        "card": card,
        "amount": amount,
        "balance": balance,
    }
    return {column: text.split("|") for column, text in texts.items() if text}


@generator("webank_debit")
def webank_debit(out_dir: Path) -> None:
    doc = _WeBankDetails("6200000000000008521", date(2031, 3, 1), date(2031, 3, 31), pages=2)  # fmt: skip
    doc.header()
    # Newest first, as the bank prints them.
    first_page = [
        _webank_row(
            "20310330",
            "账户扣划",
            "-1937.26",
            "943.77",
            "示例户名甲",
            "620000000000|3907",
            "示例银行",
        ),
        _webank_row(
            "20310328",
            "财付通扣款",
            "-78.94",
            "2881.03",
            "示例商户乙",
            "900000007",
            "示例银行",
            "40000000|00000000|00006",
        ),
        _webank_row("20310321", "入息", "31.86", "2959.97", card=""),
    ]
    split = _webank_row("20310305", "理财子转出", "691.84", "2928.11", "示例户名丙|-示例子户-|示例产品丙", "100000000000|00000000002", "示例银行股份|有限公司")  # fmt: skip
    second_page = [
        _webank_row(
            "20310305",
            "基金申购",
            "-1836.29",
            "2236.27",
            "示例户名丁|-示例子户-|示例产品丁",
            "100000000000|00000000001",
            "示例银行股份|有限公司",
        ),
        _webank_row(
            "20310302",
            "转账汇款",
            "4072.56",
            "4072.56",
            "示例户名甲",
            "620000000000|3907",
            "示例银行股份|有限公司",
            "备注甲",
        ),
    ]

    top = 235.12
    for row in first_page:
        top = doc.cells(top, row) + 12
    # The row the page break splits keeps each cell's first line here and
    # continues at the top of the next page.
    doc.cells(top, {col: lines[:1] for col, lines in split.items()}, single_shift=0.5)
    doc.next_page(768.12)
    top = doc.cells(235.12, {col: lines[1:] for col, lines in split.items() if lines[1:]}) + 12  # fmt: skip
    for row in second_page:
        top = doc.cells(top, row) + 12
    doc.footer(top + 8)
    doc.pdf.save(out_dir / "WeBank_8521_20310301-20310331.pdf")


# Column label, its x0, and how its cells align: a centre x, or ("right", x1).
BOC_DEBIT_COLUMNS: list[tuple[str, float, tuple[str, float]]] = [
    ("记账日期", 46.0, ("centre", 64.0)),
    ("记账时间", 108.5, ("centre", 126.5)),
    ("币别", 173.5, ("centre", 182.5)),
    ("金额", 232.5, ("right", 269.0)),
    ("余额", 296.5, ("right", 335.0)),
    ("交易名称", 347.5, ("centre", 365.5)),
    ("渠道", 410.0, ("centre", 419.0)),
    ("网点名称", 463.0, ("centre", 481.0)),
    ("附言", 545.5, ("centre", 554.5)),
    ("对方账户名", 606.0, ("centre", 628.5)),
    ("对方卡号/账号", 671.8, ("centre", 701.0)),
    ("对方开户行", 756.0, ("centre", 778.5)),
]


def boc_debit_statement(
    out: Path,
    pages: list[list[tuple[str, ...]]],
    *,
    period: tuple[str, str],
    card: str,
    account: str,
    printed: str,
) -> None:
    """Write a 中国银行交易流水明细清单, one list of rows per page, newest first.

    A row is (日期, 时间, signed 金额, 余额, 交易名称, 渠道, 附言, 对方账户名,
    对方卡号/账号, 对方开户行); "" prints the bank's dash placeholder and "|"
    marks where a cell wraps. Each page's totals are computed from its rows.
    """
    pdf = PdfPage(font_size=7, width=842, height=595)

    def put(x: float, y: float, text: str, size: float = 7) -> None:
        # Helvetica keeps ASCII text about as narrow as the bank's NSimSun;
        # china-s prints every character a full em wide.
        font = "helv" if text.isascii() else "china-s"
        pdf.put(x, y, text, size, fontname=font)

    def put_cell(align: tuple[str, float], y: float, text: str) -> None:
        font, size = "helv", 7.0
        if not text.isascii():
            # A smaller size gives mixed text the bank's width, and a lower
            # baseline keeps its top level with the row.
            font = "china-s"
            narrow = sum(char.isascii() for char in text)
            size = 7 * (len(text) - narrow / 2) / len(text)
            y -= (7 - size) * pymupdf.Font("china-s").ascender
        width = pymupdf.get_text_length(text, fontname=font, fontsize=size)
        kind, at = align
        x = at - width if kind == "right" else at - width / 2
        pdf.put(x, y, text, size, fontname=font)

    for number, rows in enumerate(pages, start=1):
        if number > 1:
            pdf.new_page()
        amounts = [Decimal(row[2].replace(",", "")) for row in rows]
        debit = -sum(a for a in amounts if a < 0)
        credit = sum(a for a in amounts if a > 0)
        put(283.5, 54.4, "中国银行交易流水明细清单", 20)
        for x, text in [
            (32.0, f"交易区间：{period[0]}"),
            (134.0, f"至{period[1]}"),
            (204.0, "客户姓名：测试用户"),
            (573.0, "页数:"),
            (607.2, str(number)),
            (618.8, f"/ {len(pages)}"),
        ]:
            put(x, 87.8, text, 9)
        for x, text in [
            (32.0, f"借记卡号：{card}"),
            (204.0, "借方发生数："),
            (266.0, f"{debit:,.2f}"),
            (366.0, f"贷方发生数：{credit:,.2f}"),
            (573.0, "行数:"),
            (607.2, str(len(rows))),
        ]:
            put(x, 103.8, text, 9)
        for x, text in [
            (32.0, f"账号：{account}"),
            (204.0, "按收支筛选："),
            (266.0, "全部"),
            (366.0, "按币种筛选：全部"),
            (573.0, f"打印时间：{printed}"),
        ]:
            put(x, 120.8, text, 9)
        for label, x, _ in BOC_DEBIT_COLUMNS:
            put(x, 141.8, label, 9)
        y = 155.0
        for row in rows:
            date_, time_, amount, balance, summary, channel, *rest = row
            cells = [
                date_,
                time_,
                "人民币",
                amount,
                balance,
                summary,
                channel,
                "",
                *rest,
            ]
            for (label, _, align), text in zip(BOC_DEBIT_COLUMNS, cells, strict=True):
                placeholder = "-" * (10 if label == "附言" else 19)
                for i, line in enumerate((text or placeholder).split("|")):
                    put_cell(align, y + 7.9 * i, line)
            y += 18
        put(308.5, y + 1.0, "-" * 20 + "END" + "-" * 20, 10)
        put(
            20.0,
            562.8,
            "温馨提示: 1.记账日期/时间为系统进行记账处理的日期/时间,可能与实际交易提交时间存在差异。",
            10,
        )
        for x, text in [
            (366.0, f"第{number}"),
            (389.8, f"页/共{len(pages)}"),
            (428.0, "页"),
        ]:
            put(x, 585.5, text, 9)
    pdf.save(out)


# x0 of trade date, post date, card, description, transaction and settlement
# amount on the CITIC statement's detail rows.
_CNCB_ROW_X = (18.0, 84.5, 168.6, 224.0, 380.0, 492.5)


def _cncb_statement(
    pdf: PdfPage,
    closing: str,
    due: str,
    summary: tuple[str, ...],
    rows: list[tuple[str, str, str, str, list[str]]],
) -> None:
    """One single-page statement for card 1234; text sits on its baseline."""
    helv = "helv"
    put = pdf.put
    put(267.5, 118.1, "账单日")
    put(543.6, 125.7, closing, fontname=helv)
    put(267.5, 134.7, "Statement Date", fontname=helv)
    put(267.5, 173.6, "到期还款日")
    put(543.6, 181.2, due, fontname=helv)
    put(267.5, 190.2, "Payment Due Date", fontname=helv)
    put(267.5, 229.1, "本期应还款总额")
    put(437.7, 236.7, "CNY", fontname=helv)
    put(544.4, 236.7, summary[3], fontname=helv)
    put(267.5, 245.7, "Total Payment", fontname=helv)
    put(5.0, 346.3, "【", 15)
    put(20.0, 346.3, "卡片账单金额明细】", 15)
    for x, text in ((210.3, "-"), (298.8, "+"), (389.2, "=")):
        put(x, 396.5, text, 11.25, helv)
    for x, text in ((17.0, "卡号"), (130.2, "上期应还款额"), (226.7, "上期已还款额"),
                    (310.0, "本期新增金额"), (413.2, "账户账单金额"), (513.3, "最低还款额")):  # fmt: skip
        put(x, 397.8, text, 11.25)
    for x, text in ((17.0, "Card Number"), (141.6, "Previous Balance"), (240.5, "Payments"),
                    (308.1, "New Charge"), (379.4, "Acct. Statement Balance"),
                    (500.2, "Acct. Min. Payment")):  # fmt: skip
        put(x, 410.7, text, 9, helv)
    for x, text in zip((17.0, 155.7, 185.7, 264.5, 343.2, 434.0, 524.7),
                       ("0000-00**-****-1234", "CNY", *summary), strict=True):  # fmt: skip
        put(x, 439.5, text, fontname=helv)
    put(188.5, 534.7, "【", 15)
    put(203.5, 534.7, "本期账务明细】", 15)
    put(17.0, 560.4, "卡号 ")
    put(44.3, 560.4, "0000-00**-****-1234", fontname=helv)
    for x, text in zip(_CNCB_ROW_X, ("交易日", "银行记账日", "卡号后四位", "交易描述",
                                     "交易货币/金额", "记账货币/金额"), strict=True):  # fmt: skip
        put(x if x != 224.0 else 269.4, 585.3, text, 11.25)
    for x, text in zip(_CNCB_ROW_X, ("Trans Date", "Post Date", "Card Number", "Description",
                                     "Trx.Amt", "Setl.Amt"), strict=True):  # fmt: skip
        put(x if x != 224.0 else 269.4, 598.2, text, 9, helv)
    put(106.4, 621.6, "CNY", 11.25, helv)
    put(130.1, 621.6, "交易", 11.25)
    put(17.0, 622.3, "主卡：客户甲")
    cursor = 639.3
    for trade, post, trx, settle, description in rows:
        # The description cell is centred on its row, one line every 17.4pt.
        half = (len(description) - 1) * 8.7
        y = cursor + 9.4 + half
        for x, text in zip(_CNCB_ROW_X[:3] + _CNCB_ROW_X[4:],
                           (trade, post, "1234", trx, settle), strict=True):  # fmt: skip
            put(x, y, text, fontname=helv)
        for index, line in enumerate(description):
            put(224.0, y + 1.4 - half + index * 17.4, line)
        cursor = y + half + 10.1
    put(26.0, cursor + 20, "【", 15)
    put(41.0, cursor + 20, "温馨提示】", 15)
    put(42.5, cursor + 47, "本期应还款总额：是您本期账单的应还款合计金额。", 13.5)
    put(269.2, 883.3, "第 1 页 共 1 页")


@generator("cncb_credit")
def cncb_credit(out_dir: Path) -> None:
    cncb_credit_xls(out_dir)

    # Two statements in one file: March, which the XLS export lacks, and
    # April, listing the export's rows, so the PDF month displaces it.
    pdf = PdfPage(font_size=12, width=610, height=900)
    _cncb_statement(
        pdf,
        "2030-03-20",
        "2030-04-08",
        ("486.30", "486.30", "28.86", "28.86", "3.31"),
        [
            ("20300305", "20300306", "CNY 28.86", "CNY 28.86", ["消费 store-a"]),
            ("20300312", "20300312", "CNY -486.30", "CNY -486.30",
             ["自助还款－示例银行借记卡", "代扣"]),
        ],
    )  # fmt: skip
    pdf.new_page()
    _cncb_statement(
        pdf,
        "2030-04-20",
        "2030-05-09",
        ("28.86", "1072.00", "317.00", "-726.14", "0.00"),
        [
            ("20300403", "20300404", "CNY 45.00", "CNY 45.00", ["消费 store-a"]),
            ("20300406", "20300407", "CNY 200.00", "CNY 200.00", ["网上消费 shop-b"]),
            ("20300409", "20300410", "CNY -200.00", "CNY -200.00", ["退货 shop-b"]),
            ("20300412", "20300414", "USD 10.00", "CNY 72.00", ["境外消费 merchant-x"]),
            ("20300416", "20300416", "CNY -72.00", "CNY -72.00", ["活动返还"]),
            ("20300418", "20300418", "CNY -800.00", "CNY -800.00", ["还款"]),
        ],
    )
    pdf.save(out_dir / "statement_2030.pdf")


# Bank cells as (top, x0 or None, x1 or None, size, text): x1 right-aligns.
_N26Cell = tuple[float, float | None, float | None, float, str]


def _n26_rows(
    rows: list[tuple[str, str, str, str, str, str | None, str]],
) -> list[_N26Cell]:
    """Lay out transfer blocks: counterparty, type, IBAN line, reference, value date."""
    cells: list[_N26Cell] = []
    top = 157.2
    for counterparty, booked, amount, kind, iban, reference, value in rows:
        cells += [
            (top, 43.8, None, 13.8, counterparty),
            (top + 1.95, None, 448.0, 13.8, booked),
            (top + 1.95, None, 551.5, 13.8, amount),
        ]
        details = [
            kind,
            iban,
            *([reference] if reference else []),
            f"Value Date {value}",
        ]
        line = top + 15.53
        for text in details:
            cells.append((line, 43.8, None, 11.4, text))
            last, line = line, line + 15.98
        top = last + 23.84
    return cells


def _n26_statement(
    out: Path,
    title: str,
    period: str,
    issued: str,
    number: str | None,
    rows: list[_N26Cell],
    totals: tuple[str, str, str, str],
    closing: list[str],
) -> None:
    # Helvetica stands in for the bank's font.
    pdf = PdfPage(font_size=11.4, width=595.275, height=841.875, fontname="helv")
    font = pymupdf.Font(pdf.fontname)

    def put(cell: _N26Cell) -> None:
        top, x0, x1, size, text = cell
        if x0 is None:
            assert x1 is not None
            x0 = x1 - font.text_length(text, fontsize=size)
        pdf.write(x0, top + font.ascender * size, text, size)

    overview = f"Overview Nr. {number}" if number else "Overview"
    pages: list[tuple[str, list[_N26Cell]]] = [
        (title, [(130.5, 44.5, None, 13.8, "Description"), (130.5, 375.5, None, 13.8, "Booking Date"), (130.5, None, 550.7, 13.8, "Amount"), *rows]),
        (overview, [
            (124.5, 44.5, None, 13.8, "Description"),
            (152.6, 43.8, None, 13.8, "Previous balance"), (151.8, None, 551.5, 13.8, totals[0]),
            (178.8, 43.8, None, 13.8, "Outgoing transactions"), (177.9, None, 551.5, 13.8, totals[1]),
            (204.9, 43.8, None, 13.8, "Incoming transactions"), (204.1, None, 551.5, 13.8, totals[2]),
            (231.7, 44.5, None, 13.8, "Your new balance"), (231.7, None, 550.7, 13.8, totals[3]),
        ]),
        ("Bank Statement", [
            (124.5, 44.5, None, 13.8, "Remark"),
            (153.2, 43.8, None, 13.8, "placeholder-remark: balances include all bookings up to the issue day."),
            (172.5, 43.8, None, 13.8, "placeholder-remark: please check this statement on receipt."),
            (211.1, 43.1, None, 13.8, "Your N26 Team"),
        ]),
        *(("Bank Statement", [
            (124.5, 44.5, None, 13.8, heading),
            (153.2, 43.8, None, 13.8, "placeholder-legal-text for this section."),
        ]) for heading in closing),
    ]  # fmt: skip
    for n, (page_title, cells) in enumerate(pages, start=1):
        if n > 1:
            pdf.new_page()
        shift = 0.0 if n == 1 else -6.0
        footer: list[_N26Cell] = [
            (761.9, 42.8, None, 11.4, "HOLDER NAME"),
            (761.9, None, 552.5, 11.4, "Issued on"),
            (777.6, 42.8, None, 11.4, "STREET 1, 00000 CITY"),
            (777.9, None, 552.5, 11.4, issued),
            (
                793.6,
                42.8,
                None,
                11.4,
                "IBAN: DE00000000000000000090 • BIC: NTSBDEB1XXX",
            ),
            *([(793.8, None, 549.9, 11.4, f"Nr. {number}")] if number else []),
            (809.8, None, 552.5, 11.4, f"{n} / {len(pages)}"),
        ]
        header: list[_N26Cell] = [
            (41.1 + shift, 43.8, None, 17.77, page_title),
            (80.1 + shift, 43.8, None, 12.0, period),
        ]
        # The bank's content stream runs footer, table, then title and period.
        for cell in [*footer, *cells, *header]:
            put(cell)
    pdf.save(out)


@generator("n26")
def n26(out_dir: Path) -> None:
    _n26_statement(
        out_dir / "n26_2032-03.pdf",
        "Bank Statement Nr. 03/2032",
        "01.03.2032 until 31.03.2032",
        "14.04.2032",
        "03/2032",
        _n26_rows([
            ("employer-a", "03.03.2032", "+517,42€", "Income", "IBAN: AT000000000000000000 • BIC: QQQQATBBXXX", None, "03.03.2032"),
            # Value-dated the day before its booking.
            ("utility-b", "09.03.2032", "-36,18€", "Outgoing Transfers", "IBAN: NL00QQQQ0000000000 • BIC: QQQQNL3B", "contract-b-0000", "08.03.2032"),
            ("payee-c", "09.03.2032", "-142,57€", "Outgoing Transfers", "IBAN: BE00000000000000 • BIC: QQQQBEBBXXX", None, "09.03.2032"),
            ("payee-d", "22.03.2032", "+6,83€", "Income", "IBAN: ES0000000000000000000000 • BIC: QQQQESAAXXX", "ref-d", "22.03.2032"),
        ]),
        ("+71,36€", "-178,75€", "+524,25€", "+416,86€"),
        ["Quarterly statement of account including balance notification"],
    )  # fmt: skip
    _n26_statement(
        out_dir / "n26_2032-04_preliminary.pdf",
        "Preliminary Statement",
        "01.04.2032 until 14.04.2032",
        "14.04.2032",
        None,
        _n26_rows([
            ("MERCHANT E", "06.04.2032", "-13,26€", "Outgoing Transfers", "IBAN: LU000000000000000000 • BIC: QQQQLUAAXXX", "order-e", "06.04.2032"),
        ]),
        ("+416,86€", "-13,26€", "0,00€", "+403,60€"),
        [],
    )  # fmt: skip


@generator("revolut")
def revolut(out_dir: Path) -> None:
    # Tops and x positions follow the app's A4 statement. Helvetica keeps Latin
    # widths close to the app's Roboto; china-s Latin glyphs are a full em wide.
    pdf = PdfPage(font_size=8.2, fontname="helv")
    ascender = pymupdf.Font(pdf.fontname).ascender

    def put(x: float, top: float, text: str, size: float = 8.2) -> None:
        pdf.put(x, top + ascender * size, text, size)

    def right(x1: float, top: float, text: str, size: float = 8.2) -> None:
        put(x1 - pymupdf.get_text_length(text, pdf.fontname, size), top, text, size)

    span = "March 1, 2030 to March 31, 2030"
    legal = 6.2

    def furniture(number: int) -> None:
        right(555.6, 69.6, "USD Statement", 20.6)
        right(553.5, 92.0, "Generated on Apr 2, 2030")
        right(555.6, 104.4, "Revolut Technologies Inc.")
        put(85.4, 741.2, "Report lost or stolen card")
        put(188.2, 740.9, "placeholder-legal-text line one", legal)
        put(85.4, 751.6, "+1 000 000 0000", 7.4)
        put(188.2, 753.3, "placeholder-legal-text line two", legal)
        put(85.4, 762.0, "Get help directly in-app")
        put(85.4, 772.3, "Scan the QR code", 7.4)
        put(39.7, 790.1, "© 2030 Revolut Technologies Inc.")
        # Left of the app's x0: Helvetica's narrower blanks would end the label
        # past the page number drawn into its gap.
        put(500.0, 790.1, "Page  of")
        put(534.6, 790.1, str(number))
        put(551.0, 790.1, "2")

    def details(top: float, lines: list[tuple[str, str]]) -> None:
        top += 10.2
        for text, amount in lines:
            put(124.8, top, text, 4.5)
            if amount:
                put(335.1, top, amount, 4.5)
            top += 5.25

    furniture(1)
    put(39.7, 144.0, "TEST USER", 12.4)
    put(39.7, 170.0, "1 Example St")
    put(353.0, 170.8, "Account Number")
    put(432.2, 170.8, "000000000000")
    put(39.7, 182.4, "Sampletown, ST 00000")
    put(353.0, 183.2, "ACH routing number")
    put(432.2, 183.2, "000000000")
    put(353.0, 205.3, "BIC")
    put(432.2, 205.3, "TESTUS00")

    put(39.7, 264.8, "Balance summary", 12.4)
    right(553.5, 293.8, "Closing")
    for x, label in [
        (42.7, "Product"),
        (253.0, "Opening balance"),
        (335.1, "Money out"),
        (417.1, "Money in"),
    ]:
        put(x, 300.0, label)
    right(555.6, 306.2, "balance")
    for top, label in [(325.3, "Account"), (350.0, "Total")]:
        put(42.7, top, label)
        put(253.0, top, "$71.02")
        put(335.1, top, "$169.17")
        put(417.1, top, "$322.46")
        right(555.6, top, "$224.31")
    put(42.7, 335.8, "Where your transactions are remitted", 4.5)
    put(
        39.7,
        369.2,
        "The balance on your statement might differ from the balance shown in"
        " your app. The statement balance only reflects completed transactions,"
        " while the app shows the balance available for use, which accounts for"
        " pending transactions.",
        4.5,
    )

    put(39.7, 411.4, f"Account transactions from {span}", 12.4)
    for x, label in [
        (42.7, "Date"),
        (124.8, "Description"),
        (335.1, "Money out"),
        (417.1, "Money in"),
    ]:
        put(x, 440.4, label)
    right(555.6, 440.4, "Balance")
    card = ("Card: 000000******0000", "")
    rows: list[tuple[float, str, str, str, str, str, list[tuple[str, str]]]] = [
        (459.5, "Mar 3, 2030", "Apple Pay deposit by *0000", "", "$283.70",
         "$354.72", [("From: *0000", "")]),
        (483.5, "Mar 5, 2030", "MERCHANT A", "$37.83", "", "$316.89",
         [("Total without Fees", "$37.83"), ("To: MERCHANT A, City-a, ST", ""), card]),
        (518.0, "Mar 9, 2030", "MERCHANT B", "$20.38", "", "$296.51",
         [("Standard Exchange Rate outside market hours: $0.62", ""),
          ("Total without Fees", "$19.76"),
          ("Revolut Rate $1.00 = 7.19 CNY (ECB rate* $1.00 = 7.21 CNY)", "142.07 CNY"),
          ("To: MERCHANT B*shop, City-b, CHN", ""), card]),
        (563.0, "Mar 12, 2030", "Standard Delivery Charge", "$10.71", "", "$285.80",
         [card]),
        (587.0, "Mar 18, 2030", "To USD High Yield Savings", "$100.25", "", "$185.55",
         []),
        (611.0, "Mar 27, 2030", "Referral reward", "", "$38.76", "$224.31", []),
    ]  # fmt: skip
    for top, day, description, money_out, money_in, balance, lines in rows:
        put(42.7, top, day)
        put(124.8, top, description)
        if money_out:
            put(335.1, top, money_out)
        if money_in:
            put(417.1, top, money_in)
        right(555.6, top, balance)
        details(top, lines)

    pdf.new_page()
    furniture(2)
    put(39.7, 144.0, f"Reverted from {span}", 12.4)
    for x, label in [
        (42.7, "Start date"),
        (124.8, "Description"),
        (335.1, "Money out"),
        (417.1, "Money in"),
    ]:
        put(x, 173.0, label)
    put(42.7, 192.2, "Mar 21, 2030")
    put(124.8, 192.2, "MERCHANT C")
    put(335.1, 192.2, "$8.96")
    details(
        192.2, [("Total without Fees", "$8.96"), ("To: MERCHANT C, City-c", ""), card]
    )
    fees = [
        (258.8, f"Summary of fees from {span}", "$11.33"),
        (313.5, "Summary of fees (prior month): February", "$2.34"),
        (368.3, "Summary of fees · Year-to-Date", "$13.67"),
    ]
    for top, heading, amount in fees:
        put(39.7, top, heading, 12.4)
        put(
            45.7,
            top + 31.0,
            "Total fees paid (total package of services fees and total fees paid)",
            10.5,
        )
        right(549.6, top + 31.0, amount, 10.5)
    pdf.save(out_dir / "2030-03_Revolut_statement.pdf")


# 东亚中国个人交易明细: column label and the centre every cell of it is printed on.
BEACN_EXPORT_COLUMNS = (
    ("交易日期", 69.5),
    ("交易类型", 128.2),
    ("币种", 175.7),
    ("交易金额", 230.7),
    ("交易后余额", 308.1),
    ("摘要", 407.6),
    ("交易对手信息", 510.8),
)


def beacn_export(
    out: Path,
    rows: list[tuple[str, ...]],
    *,
    card: str,
    period: str,
    currency: str = "CNY",
) -> None:
    """Write a 东亚中国个人交易明细, rows newest first.

    A row is (交易日期, 交易类型, 交易金额, 交易后余额, 交易对手信息); "|" marks
    where a cell wraps.
    """
    pdf = PdfPage(font_size=10.5)

    def put_top(x: float, top: float, text: str, size: float) -> None:
        # china-s prints Latin text a full em wide, which would run the table's
        # numeric cells into each other.
        font = "helv" if text.isascii() else "china-s"
        pdf.put(x, top + pymupdf.Font(font).ascender * size, text, size, fontname=font)

    def put_centred(centre: float, top: float, text: str) -> None:
        font = "helv" if text.isascii() else "china-s"
        width = pymupdf.get_text_length(text, fontname=font, fontsize=9)
        put_top(centre - width / 2, top, text, 9)

    put_top(395.0, 63.2, "清单编号: 0000000000000040", 10.5)
    put_top(230.1, 108.4, "东亚中国个人交易明细", 13.5)
    for x, top, text in [
        (45.0, 147.9, "户名:示例户名"),
        (208.1, 147.9, f"账号/卡号:{card}"),
        (386.7, 147.9, "开户行:示例支行"),
        (45.0, 175.6, f"查询币种:{currency}"),
        (208.1, 175.6, f"查询日期:{period}"),
        (386.7, 175.6, "申请时间:2030-04-02 09:15:00"),
        (45.0, 203.4, "交易类型:全部"),
        (208.1, 203.4, "金额范围:全部"),
    ]:
        put_top(x, top, text, 10.5)
    for label, centre in BEACN_EXPORT_COLUMNS:
        put_centred(centre, 244.4, label)

    anchor = 244.4 + 22.2
    previous_lines = 1
    for day, kind, amount, balance, payee in rows:
        cells = [day, kind, currency, amount, balance, "", payee]
        lines = max(len(text.split("|")) for text in cells)
        # Three-line cells need extra room above and below their row.
        anchor += 32.8 if max(lines, previous_lines) == 3 else 27.0
        for (_, centre), text in zip(BEACN_EXPORT_COLUMNS, cells, strict=True):
            parts = [part for part in text.split("|") if part]
            for j, part in enumerate(parts):
                put_centred(centre, anchor + 12 * (j - (len(parts) - 1) / 2), part)
        previous_lines = lines

    notice = anchor + 42.0
    put_top(44.2, notice, "声明:", 10.5)
    put_top(44.2, notice + 18.7, "1、本清单仅供参考。", 10.5)
    put_top(517.3, 818.4, "Page 1/2", 10.5)
    pdf.new_page()
    put_top(422.8, 10.7, "清单编号: 0000000000000040", 10.5)
    put_top(44.2, 40.0, "2、示例说明文字。", 10.5)
    put_top(517.3, 818.4, "Page 2/2", 10.5)
    pdf.save(out)


def beacn_statement(
    out: Path,
    rows: list[tuple[str, str, str, str, str]],
    *,
    card: str,
    period: str,
) -> None:
    """Write a 东亚中国个人账户综合月结单 over ``period`` (YYYY/MM/DD - YYYY/MM/DD).

    A row is (交易日期, 交易摘要, 存入, 支出, 结余), oldest first; no rows prints
    the bank's no-transaction notice.
    """
    pdf = PdfPage(font_size=7.2)

    def put(x: float, y: float, text: str, size: float = 7.2) -> None:
        font = "helv" if text.isascii() else "china-s"
        pdf.put(x, y, text, size, fontname=font)

    def put_right(right: float, y: float, text: str) -> None:
        put(
            right - pymupdf.get_text_length(text, fontname="helv", fontsize=7.2),
            y,
            text,
        )

    def footer(number: int) -> None:
        # The bank prints its page number twice, one copy over the other.
        for _ in range(2):
            put(20.6, 809.9, "页数：", 6.0)
            put(40.3, 809.9, f"{number}/3", 6.0)

    put(24.7, 125.6, "东亚中国个人账户综合月结单", 13.7)
    put(24.7, 141.1, "BEA China Consolidated Personal Bank Statement", 13.7)
    put(24.7, 169.2, "通讯地址")
    put(55.2, 169.2, "Address")
    put(78.5, 169.2, " :示例地址")
    put(400.8, 169.2, "客户编号")
    put(431.2, 169.2, "Customer No. :")
    put(475.2, 169.2, " 00000007")
    put(400.8, 177.5, "结算周期")
    put(431.2, 177.5, "Statement Date :")
    put(478.9, 177.5, period)
    put(24.7, 240.0, "财务组合摘要", 9.5)
    put(84.4, 240.0, "PORTFOLIO SUMMARY", 9.5)
    put(24.7, 260.0, "定期存款")
    put(96.5, 260.0, "2030/01/15")
    put_right(578.8, 260.0, "8,120.00")
    footer(1)

    pdf.new_page()
    y = 286.2
    put(24.7, y, "账户交易记录", 9.5)
    put(84.4, y, "ACCOUNT ACTIVITIES", 9.5)
    put(24.7, y + 9.5, "账户类型甲")
    put(69.5, y + 9.5, "Account Type A")
    put(24.7, y + 18.5, "账号：00000*****00030 示例支行")
    put(24.7, y + 26.8, f"卡号：{card} 示例支行")
    if rows:
        put(25.9, y + 42.9, "人民币活期 CNY Current")
        for x, label in zip(
            [44.4, 99.9, 225.3, 363.7, 447.3, 530.9],
            ["货币", "交易日期", "交易摘要", "存入", "支出", "结余"],
            strict=True,
        ):
            put(x, y + 57.8, label)
        for x, label in zip(
            [36.1, 86.2, 208.0, 356.6, 434.2, 524.9],
            [
                "Currency",
                "Transaction Date",
                "Transaction Details",
                "Deposits",
                "Withdrawals",
                "Balance",
            ],  # fmt: skip
            strict=True,
        ):
            put(x, y + 65.6, label)
        y += 81.1
        for day, summary, deposit, withdrawal, balance in rows:
            put(44.4, y, "CNY")
            put(96.5, y, day)
            width = pymupdf.get_text_length(summary, fontname="china-s", fontsize=7.2)
            put(239.7 - width / 2, y, summary)
            put_right(411.7, y, deposit)
            put_right(495.3, y, withdrawal)
            put_right(578.8, y, balance)
            y += 14.9
        y += 20.3
    else:
        put(24.7, y + 35.2, "该账户当月无交易记录")
        y += 50.0
    put(24.7, y, "投资交易记录", 9.5)
    put(84.4, y, "INVESTMENT ACTIVITIES", 9.5)
    footer(2)

    pdf.new_page()
    put(24.7, 100.0, "重要提示：示例说明文字。")
    footer(3)
    pdf.save(out)


# Every value is invented; the export's March range spans the February
# statement, so the run adopts February from the statement.
BEACN_CARD_EXPORT = "6000****0090"
BEACN_CARD_STATEMENT = "6000000000*****00090"
BEACN_EXPORT_ROWS = [
    ("20300321", "贷方利息资本|化（系统结|息）", "+6.92", "6,029.51", ""),
    ("20300218", "网银贷记业务|来账", "+3,690.25", "6,022.59", "payee-a"),
    ("20300207", "行内转帐支取-|非支票", "-514.72", "2,332.34", "payee-a"),
    ("20300112", "冲正代销基金|购买转账支出", "+936.58", "2,847.06", ""),
    ("20300112", "代销基金购买|转账支出", "-936.58", "1,910.48", "payee-|fund-b"),
    ("20300105", "网银贷记业务|来账", "+2,847.06", "2,847.06", "payee-a"),
]
BEACN_STATEMENT_ROWS = [
    ("2030/02/07", "行内转账支取", "0.00", "514.72", "2,332.34"),
    ("2030/02/18", "网银贷记业务来账", "3,690.25", "0.00", "6,022.59"),
]


@generator("beacn_debit")
def beacn_debit(out_dir: Path) -> None:
    beacn_export(
        out_dir / "BEA_0090_20300101-20300331.pdf",
        BEACN_EXPORT_ROWS,
        card=BEACN_CARD_EXPORT,
        period="20300101-20300331",
    )
    beacn_statement(
        out_dir / "2030-02_BEA_statement.pdf",
        BEACN_STATEMENT_ROWS,
        card=BEACN_CARD_STATEMENT,
        period="2030/02/01 - 2030/02/28",
    )
