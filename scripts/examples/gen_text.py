"""Plain-text statements: CSV exports and the App Store HAR capture."""

import csv
import io
import json
from pathlib import Path

from _common import generator, write_text
from gen_pdf import boc_debit_statement, icbc_debit_history


@generator("alipay")
def alipay(out_dir: Path) -> None:
    rows = [
        "2030-03-02 08:30:00,餐饮美食,coffee-shop-a,shop-a@example.com,拿铁,支出,12.00,余额,交易成功,2030030200000001,M0001,",
        "2030-03-03 12:00:00,日用百货,store-b,store-b@example.com,收纳盒,支出,35.00,招商银行信用卡(1234),交易成功,2030030300000002,M0002,",
        "2030-03-04 19:00:00,交通出行,taxi-c,taxi-c@example.com,打车,支出,23.00,花呗,交易成功,2030030400000003,M0003,",
        "2030-03-05 10:00:00,日用百货,store-d,store-d@example.com,item-d,支出,80.00,余额,交易成功,2030030500000004,M0004,",
        "2030-03-07 10:00:00,退款,store-d,store-d@example.com,退款-item-d,不计收支,80.00,余额,退款成功,2030030500000004_R001,M0004,",
        "2030-03-08 13:00:00,餐饮美食,restaurant-e,restaurant-e@example.com,午餐,支出,45.00,招商银行信用卡(1234)&红包,交易成功,2030030800000005,M0005,",
        "2030-03-09 20:00:00,转账红包,friend-f,friend-f@example.com,转账,收入,100.00,余额,交易成功,2030030900000006,,",
        "2030-03-10 15:00:00,日用百货,store-g,store-g@example.com,item-g1,支出,10.00,余额,交易成功,2030031000000007,M0007,",
        "2030-03-10 15:00:00,日用百货,store-g,store-g@example.com,item-g2,支出,15.00,余额,交易成功,2030031000000008,M0008,",
        "2030-03-11 09:00:00,投资理财,余额宝,,余额宝-转入,不计收支,200.00,余额,交易成功,2030031100000009,,",
        "2030-03-12 18:00:00,餐饮美食,restaurant-h,restaurant-h@example.com,晚餐,支出,30.00,余额,交易成功,2030031200000010,M0010,",
        "2030-03-13 11:00:00,日用百货,store-i,store-i@example.com,item-i,支出,50.00,余额,交易关闭,2030031300000011,M0011,",
        "2030-03-15 09:00:00,信用借还,花呗,,花呗主动还款,不计收支,23.00,招商银行储蓄卡(5678),交易成功,2030031500000012,,",
        "2030-03-16 10:00:00,其他,promo-k,promo@example.com,活动返现,收入,12.00,余额,交易成功,2030031600000013,,",
    ]
    header = [
        "-" * 84,
        "导出信息：",
        "姓名：示例用户",
        "支付宝账户：user@example.com",
        "起始时间：[2030-03-01 00:00:00]    终止时间：[2030-03-31 23:59:59]",
        "导出交易类型：[全部]",
        "导出时间：[2030-04-01 09:00:00]",
        f"共{len(rows)}笔记录",
        "收入：2笔 112.00元",
        "支出：10笔 300.00元",
        "不计收支：3笔 303.00元",
        "",
        "特别提示：",
        *(f"{i}.提示{i}" for i in range(1, 10)),
        "",
        "-" * 24 + "支付宝支付科技有限公司  电子客户回单" + "-" * 24,
    ]
    columns = "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注,"
    write_text(
        out_dir / "alipay.csv",
        "\n".join([*header, columns, *rows]) + "\n",
        encoding="gbk",
    )


@generator("cmb_debit")
def cmb_debit(out_dir: Path) -> None:
    # date, time, income, expense, balance, type, remark
    rows = [
        ("20300801", "09:00:00", "8500.00", "", "8500.00", "代发工资", "employer-a 工资"),
        ("20300803", "12:20:00", "", "34.00", "8466.00", "快捷支付", "支付宝-restaurant-b-午餐"),
        ("20300806", "20:40:00", "", "680.00", "7786.00", "快捷支付", "财付通-store-c"),
        ("20300809", "10:00:00", "", "2500.00", "5286.00", "信用卡还款", "招商银行信用卡还款"),
        ("20300812", "15:00:00", "", "1000.00", "4286.00", "转账汇款", "测试用户 6222****5678"),
        ("20300815", "11:30:00", "", "2000.00", "2286.00", "朝朝宝购买", "朝朝宝"),
        ("20300816", "14:00:00", "", "150.00", "2136.00", "快捷支付", "支付宝-store-e"),
        ("20300817", "10:30:00", "150.00", "", "2286.00", "快捷退款", "支付宝-store-e"),
        ("20300820", "16:00:00", "34.00", "", "2320.00", "银联快捷支付", "商户入账-f"),
        ("20300821", "02:00:00", "1.60", "", "2321.60", "账户结息", "结息"),
        ("20300826", "19:10:00", "", "27.00", "2294.60", "快捷支付", "支付宝-shop-d-晚餐"),
    ]  # fmt: skip
    lines = [
        '﻿"# 招商银行交易记录"',
        '"# 导出时间: [            2030-09-01 10:00:00]"',
        '"# 账    号: [一卡通:6214********1234   招商银行]"',
        '"# 币    种: [                         人民币]"',
        '"# 起始日期: [20300801]   终止日期: [20300831]"',
        '"# 过滤设置:  无"',
        "",
        '"交易日期","交易时间","收入","支出","余额","交易类型","交易备注"',
    ]
    # CMB exports latest first, and prefixes the date, time and remark cells with a TAB.
    for d, t, inc, exp, bal, typ, remark in reversed(rows):
        lines.append(f'"\t{d}","\t{t}","{inc}","{exp}","{bal}","{typ}","\t{remark}"')
    lines += [
        "",
        '"# 收入合计: 4 笔，共 8685.60 元"',
        '"# 支出合计: 7 笔，共 6391.00 元"',
    ]
    write_text(out_dir / "CMB_20300801-20300831.csv", "\n".join(lines) + "\n")


@generator("boc_debit")
def boc_debit(out_dir: Path) -> None:
    header = "\t".join(
        ["交易日期", "业务摘要", "对方账户名称", "对方账户账号", "币种", "钞/汇",
         "收入金额", "支出金额", "余额", "交易渠道", "网点名称", "附言"]
    )  # fmt: skip
    # BOC downloads latest first.
    # date, summary, counterparty, counter_account, income, expense, balance, channel, remark
    rows = [
        ("2030/04/25", "网上快捷支付", "支付宝-shop-d", "X200******002B", "", "28.00", "5,239.10", "在线交易网关", "支付宝-晚餐"),
        ("2030/04/25", "结息", "", "", "2.10", "", "5,267.10", "", ""),
        ("2030/04/12", "转账支出", "测试用户", "6222****5678", "", "2,000.00", "5,265.00", "手机银行", "--跨行转出"),
        ("2030/04/08", "网上快捷提现", "测试用户", "X400******004D", "500.00", "", "7,265.00", "在线交易网关", "--测试用户支付宝余额提现"),
        ("2030/04/06", "网上快捷支付", "财付通-store-c", "X300******003C", "", "1,200.00", "6,765.00", "在线交易网关", "财付通-store-c"),
        ("2030/04/03", "网上快捷支付", "支付宝-restaurant-b", "X200******002B", "", "35.00", "7,965.00", "在线交易网关", "支付宝-午餐"),
        ("2030/04/01", "代发工资", "employer-a", "X100******001A", "8,000.00", "", "8,000.00", "批量代发", "--工资"),
    ]  # fmt: skip
    lines = [header]
    for d, summary, cp, ca, inc, exp, bal, channel, remark in rows:
        cells = [
            f'"{d}"', summary, cp, ca, "人民币元", "-",
            f'"{inc}"' if inc else "", f'"{exp}"' if exp else "",
            f'"{bal}"', channel, "-", remark,
        ]  # fmt: skip
        lines.append("\t".join(cells))
    content = "\ufeff" + "\r\n".join(lines) + "\r\n"
    write_text(out_dir / "中国银行借记卡.csv", content, encoding="utf-16-le")

    # The PDF ends on 04-03, so it outranks the download on its first two rows
    # and the download fills the rest of April. Its name leaves out 中国银行,
    # which boc_credit claims PDFs by.
    # date, time, amount, balance, summary, channel, remark, counterparty,
    # counter_account, counter_bank; newest first
    pages = [
        [
            ("2030-04-03", "12:31:46", "-35.00", "7,965.00", "网上快捷支付", "在线交易网关", "支付宝-午餐", "支付宝-restaurant-b", "2000000000000006", ""),
            ("2030-04-01", "08:30:00", "8,000.00", "8,000.00", "代发工资", "批量代发", "--工资", "employer-a", "1000000000000003", "示例银行股份有限公司测|试分行"),
            ("2030-03-27", "20:16:33", "-2,154.36", "0.00", "转账支出", "其他", "跨行转出", "测试用户", "6000000000000000029", "示例银行股份有限公司测|试分行"),
        ],
        [
            ("2030-03-21", "00:41:09", "7.54", "2,154.36", "结息", "其他", "", "", "", ""),
            ("2030-03-18", "18:02:55", "-67.08", "2,146.82", "网上支付", "网上银行", "", "示例网络科技有限公|司乙", "", ""),
        ],
    ]  # fmt: skip
    boc_debit_statement(
        out_dir / "BOC_交易流水明细清单_20300403.pdf",
        pages,
        period=("2030-03-16", "2030-04-03"),
        card="6000000000000000017",
        account="000000000017",
        printed="2030/04/05 10:15:20",
    )


@generator("lemfi")
def lemfi(out_dir: Path) -> None:
    # date, description, details, money out, money in, balance
    rows = [
        ("Jan 03, 2031 09:15", "Topup via BANK A, CO. *0000", "Via Apple Pay", "", "318.70", "350.30"),
        ("Jan 03, 2031 21:47", "Sent money to PAYEE A", "WalletPay, +10000000000", "96.85", "", "253.45"),
        ("Jan 07, 2031 18:42", "Received cash back", "", "", "3.95", "257.40"),
        ("Feb 11, 2031 07:05", "Topup via BANK B *0000", "Via Apple Pay", "", "1,392.80", "1,650.20"),
        ("Feb 11, 2031 07:05", "Sent money to PAYEE B", "Bank, 000000000000, Purpose", "712.35", "", "937.85"),
        ("Feb 11, 2031 07:05", "Sent money to PAYEE B", "Bank, 000000000000, Purpose", "468.40", "", "469.45"),
    ]  # fmt: skip
    # Lemfi quotes the date cell always and any other cell holding a comma.
    lines = [
        "\ufeffDate,Description,Details,Money out (USD),Money in (USD),Balance (USD)"
    ]
    for cells in rows:
        quoted = [
            f'"{cell}"' if i == 0 or "," in cell else cell
            for i, cell in enumerate(cells)
        ]
        lines.append(",".join(quoted))
    write_text(out_dir / "Lemfi_20310103-20310211.csv", "\n".join(lines) + "\n")


@generator("icbc_debit")
def icbc_debit(out_dir: Path) -> None:
    header = (
        "交易日期,摘要,交易详情,交易场所,交易国家或地区简称,钞/汇,交易金额(收入),"
        "交易金额(支出),交易币种,记账金额(收入),记账金额(支出),记账币种,余额,对方户名,对方账户"
    )
    # ICBC exports latest first.
    # date, summary, detail, location, income, expense, balance, counterparty, counter_account
    rows = [
        ("2030-11-26", "消费", "支付宝-晚餐", "shop-d", "", "29.00", "3,974.60", "支付宝-shop-d", "2088****0002"),
        ("2030-11-21", "利息", "", "", "1.60", "", "4,003.60", "", ""),
        ("2030-11-15", "跨行汇款", "", "", "", "1,500.00", "4,002.00", "测试用户", "6222****5678"),
        ("2030-11-10", "代扣", "水电燃气费", "utility-a", "", "268.00", "5,502.00", "utility-a", "1100****0005"),
        ("2030-11-06", "消费", "财付通-store-c", "store-c", "", "199.00", "5,770.00", "财付通-store-c", "1000****0003"),
        ("2030-11-03", "消费", "支付宝-午餐", "restaurant-b", "", "31.00", "5,969.00", "支付宝-restaurant-b", "2088****0002"),
        ("2030-11-01", "工资", "代发工资", "", "6,000.00", "", "6,000.00", "employer-a", "1100****0001"),
    ]  # fmt: skip
    lines = [
        "﻿明细查询文件下载",
        "",
        '卡号: 6222****1234,"卡别名: "',
        "",
        '子账户序号: 00000,子账户类别: 活期,"子账户别名: "',
        "",
        header,
    ]
    for d, summary, detail, loc, inc, exp, bal, cp, ca in rows:
        lines.append(
            f'{d},"{summary}","{detail}","{loc}","CHN",钞,"-","-",-,'
            f'"{inc}","{exp}",人民币,"{bal}","{cp}","{ca}"'
        )
    lines += ["", "人民币合计,,,,,,,,"]
    write_text(out_dir / "hisdetail20301130.csv", "\n".join(lines))

    # The history PDF ends on 11-01, so it outranks the download that day and
    # the download fills the rest of November.
    # date, time, summary, amount, balance, counterparty, counter_account, channel
    pages = [
        [
            ("2030-10-20", "09:00:00", "开户", "+0.00", "0.00", "（空）", "（空）", "柜面"),
            ("2030-10-22", "10:20:31", "他行汇入", "+806.99", "806.99", "payer-a", "6222****0011", "其他"),
            ("2030-10-25", "12:01:02", "消费", "-43.85", "763.14", "示例商户甲乙丙丁|戊", "3100****0031", "快捷支付"),
            ("2030-10-28", "19:30:45", "微信零钱提|现", "+150.24", "913.38", "示例支付科技服务有限责任公司", "3100****0037", "快捷支付"),
        ],
        [
            ("2030-10-30", "07:07:07", "小额费", "-2.00", "911.38", "（空）", "（空）", "中间业务后|台方式"),
            ("2030-10-31", "14:00:00", "跨行汇款", "-911.38", "0.00", "测试用户", "6222****5678", "手机银行"),
            ("2030-11-01", "08:30:00", "工资", "+6,000.00", "6,000.00", "employer-a", "1100****0001", "批量业务"),
        ],
    ]  # fmt: skip
    icbc_debit_history(
        out_dir / "中国工商银行借记账户历史明细.pdf",
        pages,
        card="6222000000000001234",
        period="2030-10-20 — 2030-11-01",
    )


@generator("jd")
def jd(out_dir: Path) -> None:
    header = """导出信息：
京东账号名：jd_example
申请时间：2030-07-01 09:00:00
日期区间：2030-06-01 至 2030-06-30
导出交易类型：全部
导出交易场景：全部
共：6笔记录
收入：1笔，15.00元
支出：3笔，284.00元
不计收支：2笔，220.00元

特别提示
1.提示一；
2.提示二；
3.提示三；
4.提示四；
5.提示五；
6.提示六；
7.提示七；
8.提示八。

交易时间,商户名称,交易说明,金额,收/付款方式,交易状态,收/支,交易分类,交易订单号,商家订单号,备注
"""
    rows = [
        ("2030-06-02 10:00:00", "store-a", "日用品", "59.00", "京东白条", "交易成功", "支出", "日用百货", "300000000001", "400000000001", ""),
        ("2030-06-04 20:30:00", "shop-b", "数码配件", "300.00(已退款120.00)", "招商银行信用卡(1234)", "交易成功", "支出", "数码电器", "300000000002", "400000000002", ""),
        ("2030-06-06 12:00:00", "shop-b", "退款-数码配件", "120.00", "招商银行信用卡(1234)", "退款成功", "不计收支", "退款", "300000000003", "400000000003", ""),
        ("2030-06-08 09:15:00", "shop-c", "价保返还", "15.00", "京东白条", "交易成功", "收入", "其他", "300000000004", "400000000004", ""),
        ("2030-06-10 18:00:00", "shop-d", "图书", "45.00", "京东白条", "交易成功", "支出", "图书音像", "300000000005", "400000000005", ""),
        ("2030-06-20 08:00:00", "京东白条", "白条还款", "100.00", "招商银行储蓄卡(5678)", "还款成功", "不计收支", "白条", "300000000006", "400000000006", ""),
    ]  # fmt: skip
    # JD puts a TAB after the timestamp and after each order number.
    body = "".join(
        f"{r[0]}\t," + ",".join(r[1:8]) + f",{r[8]}\t,{r[9]}\t,{r[10]}\n" for r in rows
    )
    write_text(out_dir / "京东交易流水.csv", header + body, encoding="utf-8-sig")


@generator("meituan")
def meituan(out_dir: Path) -> None:
    header = """美团交易账单明细
美团用户名：[example_user]
起始时间：[2030-08-01] 终止时间：[2030-08-31]
导出交易类型：[全部]
导出时间：[2030-09-01 09:00:00]
""
共：7笔记录
支出：4笔 153.00元
收入：2笔 93.00元
不计收支：1笔 100.00元
""
特别提示：
1. 提示一
2. 提示二
3. 提示三
4. 提示四
5. 提示五
""
【美团交易账单明细列表】
交易创建时间,交易成功时间,交易类型,订单标题,收/支,支付方式,订单金额,实付金额,交易单号,商家单号,备注
"""
    rows = [
        ("2030-08-02 12:00:00", "2030-08-02 12:00:03", "支付", "餐厅甲-午餐套餐", "支出", "美团月付", "¥35.00", "¥35.00", "TX0000000001", "MC0000000001", "/"),
        ("2030-08-05 19:00:00", "2030-08-05 19:00:02", "支付", "餐厅乙-晚餐外卖", "支出", "招商银行信用卡(1234)", "¥30.00", "¥25.00", "TX0000000002", "MC0000000002", "/"),
        ("2030-08-07 10:00:00", "2030-08-07 10:00:05", "支付", "酒店丙-房费", "支出", "美团月付", "¥40.00", "¥40.00", "TX0000000003", "MC0000000003", "/"),
        ("2030-08-08 09:00:00", "2030-08-08 09:00:04", "退款", "酒店丙-房费", "收入", "美团月付", "¥40.00", "¥40.00", "TX0000000004", "MC0000000003", "/"),
        ("2030-08-10 08:00:00", "2030-08-10 08:00:01", "支付", "电费充值50元", "支出", "招商银行信用卡(1234)", "¥53.00", "¥53.00", "TX0000000005", "MC0000000005", "/"),
        ("2030-08-15 10:00:00", "2030-08-15 10:00:02", "返现", "平台活动-返现", "收入", "招商银行信用卡(1234)", "¥53.00", "¥53.00", "TX0000000007", "MC0000000007", "/"),
        ("2030-08-20 08:00:00", "2030-08-20 08:00:02", "还款", "美团月付还款", "不计收支", "招商银行储蓄卡(5678)", "¥100.00", "¥100.00", "TX0000000006", "", "/"),
    ]  # fmt: skip
    # Meituan appends a TAB inside the quoted order and merchant IDs.
    body = "".join(",".join(r[:8]) + f',"{r[8]}\t","{r[9]}\t",{r[10]}\n' for r in rows)
    write_text(
        out_dir / "美团账单(20300801-20300831).csv",
        header + body,
        encoding="utf-8-sig",
    )


def _har_item(
    item_id: str,
    amount: str,
    date: str,
    name: str,
    detail: str,
    media: str,
    *,
    free: bool = False,
    credit: bool = False,
) -> dict:
    return {
        "itemId": item_id,
        "adamId": "9" + item_id[-9:],
        "amountPaid": amount,
        "pliDate": date,
        "isFreePurchase": free,
        "isCredit": credit,
        "localizedContent": {
            "nameForDisplay": name,
            "detailForDisplay": detail,
            "mediaType": media,
        },
        "lineItemType": "BaseLineItem",
        "estimatedTotal": amount,
    }


def _har_purchase(weborder: str, date: str, items: list[dict]) -> dict:
    return {
        "purchaseId": "8" + weborder[-11:],
        "weborder": weborder,
        "purchaseDate": date,
        "invoiceDate": date,
        "isPendingPurchase": False,
        "plis": items,
    }


def _har_entry(purchases: list[dict], batch: str) -> dict:
    return {
        "request": {
            "method": "POST",
            "url": "https://reportaproblem.apple.com/api/purchase/search",
            "postData": {
                "mimeType": "application/json",
                "text": json.dumps({"batchId": batch}),
            },
        },
        "response": {
            "status": 200,
            "content": {
                "mimeType": "application/json",
                "text": json.dumps({"purchases": purchases}, ensure_ascii=False),
            },
        },
    }


@generator("app_store")
def app_store(out_dir: Path) -> None:
    iap = "App 内购买项目"
    page1 = [
        _har_purchase(
            "MXG0000000001",
            "2030-07-02T02:00:00Z",
            [_har_item("900000000000001", "¥12.00", "2030-07-02T02:00:00Z", "app-a", "app-a", "App")],
        ),
        # 17:30 UTC is 01:30 the next day in Beijing, the calendar the ledger uses.
        _har_purchase(
            "MXG0000000002",
            "2030-07-03T17:30:00Z",
            [
                _har_item("900000000000002", "¥25.00", "2030-07-03T17:30:00Z", "月度会员", "app-b", iap),
                _har_item("900000000000003", "¥6.00", "2030-07-03T17:30:00Z", "金币包", "app-b", iap),
            ],
        ),
        _har_purchase(
            "MXG0000000003",
            "2030-07-05T08:00:00Z",
            [_har_item("900000000000004", "¥0.00", "2030-07-05T08:00:00Z", "app-c", "app-c", "App", free=True)],
        ),
    ]  # fmt: skip
    page2 = [
        _har_purchase(
            "MXG0000000004",
            "2030-07-08T04:00:00Z",
            [_har_item("900000000000005", "¥18.00", "2030-07-08T04:00:00Z", "年度订阅", "app-d", iap)],
        ),
        _har_purchase(
            "MXG0000000005",
            "2030-07-10T04:00:00Z",
            [_har_item("900000000000006", "¥18.00", "2030-07-10T04:00:00Z", "年度订阅", "app-d", iap, credit=True)],
        ),
        _har_purchase(
            "MXG0000000006",
            "2030-07-12T04:00:00Z",
            [_har_item("900000000000007", "¥15.00", "2030-07-12T04:00:00Z", "月度会员", "app-b", iap, credit=True)],
        ),
    ]  # fmt: skip
    har = {
        "log": {
            "version": "1.2",
            "creator": {"name": "WebInspector", "version": "537.36"},
            "entries": [_har_entry(page1, ""), _har_entry(page2, "next-page-token")],
        }
    }
    write_text(
        out_dir / "reportaproblem.apple.com.har",
        json.dumps(har, ensure_ascii=False, indent=2) + "\n",
    )


_WISE_HEADER = (
    '"TransferWise ID",Date,"Date Time",Amount,Currency,Description,'
    '"Payment Reference","Running Balance","Exchange From","Exchange To",'
    '"Exchange Rate","Payer Name","Payee Name","Payee Account Number",Merchant,'
    '"Card Last Four Digits","Card Holder Full Name",Attachment,Note,'
    '"Total fees","Exchange To Amount","Transaction Type","Transaction Details Type"'
)
_WISE_TRANSFER_URL = "https://wise.com/user/account/activities/by-resource/TRANSFER/"


def _wise_row(
    tx_id: str,
    stamp: str,
    amount: str,
    currency: str,
    description: str,
    balance: str,
    tx_type: str,
    details: str,
    *,
    reference: str = "",
    exchange: tuple[str, str, str, str] = ("", "", "", ""),
    payer: str = "",
    payee: str = "",
    payee_account: str = "",
    merchant: str = "",
    attachment: str = "",
    fees: str = "0.00",
) -> list[str]:
    source, target, rate, target_amount = exchange
    return [
        tx_id, stamp[:10], stamp, amount, currency, description, reference,
        balance, source, target, rate, payer, payee, payee_account, merchant,
        "", "", attachment, "", fees, target_amount, tx_type, details,
    ]  # fmt: skip


def _write_wise(out: Path, rows: list[list[str]]) -> None:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    # Wise lists the newest row first.
    writer.writerows(reversed(rows))
    write_text(out, _WISE_HEADER + "\n" + buffer.getvalue())


@generator("wise")
def wise(out_dir: Path) -> None:
    conversion = ("EUR", "USD", "1.09650", "566.32")
    rent_url = _WISE_TRANSFER_URL + "7200000002"
    returned_url = _WISE_TRANSFER_URL + "7200000003"
    # Oldest first. The second EUR export overlaps the first from 03-18 and
    # prints its descriptions in Chinese, as an export in that language does.
    direct_debit = (
        "DIRECT_DEBIT-73000004",
        "18-03-2030 07:00:00.600",
        "-47.18",
        "EUR",
        "307.51",
        "DEBIT",
        "DIRECT_DEBIT",
    )
    top_up = (
        "TRANSFER-7200000005",
        "25-03-2030 19:30:00.700",
        "314.78",
        "EUR",
        "622.29",
        "CREDIT",
        "MONEY_ADDED",
    )
    eur_march = [
        _wise_row("TRANSFER-7200000001", "02-03-2030 09:00:00.100", "1236.00", "EUR", "Received money from EMPLOYER A with reference salary-03", "1236.00", "CREDIT", "DEPOSIT", reference="salary-03", payer="EMPLOYER A"),
        _wise_row("FEE-BALANCE-7300000001", "04-03-2030 10:00:00.200", "-2.27", "EUR", "Wise Charges for: BALANCE-7300000001", "1233.73", "DEBIT", "CONVERSION", fees="0"),
        _wise_row("BALANCE-7300000001", "04-03-2030 10:00:00.201", "-516.48", "EUR", "Converted 518.75 EUR to 566.32 USD", "717.25", "DEBIT", "CONVERSION", exchange=conversion, fees="2.27"),
        _wise_row("FEE-TRANSFER-7200000002", "10-03-2030 08:30:00.300", "-3.37", "EUR", "Wise Charges for: TRANSFER-7200000002", "713.88", "DEBIT", "TRANSFER", payee="Wise", fees="0"),
        _wise_row("TRANSFER-7200000002", "10-03-2030 08:30:00.301", "-359.19", "EUR", "Sent money to LANDLORD B", "354.69", "DEBIT", "TRANSFER", payee="LANDLORD B", payee_account="XX00 0000 0000 0000 01", attachment=rent_url, fees="3.37"),
        _wise_row("FEE-TRANSFER-7200000003", "12-03-2030 16:00:00.400", "-1.59", "EUR", "Wise Charges for: TRANSFER-7200000003", "353.10", "DEBIT", "TRANSFER", payee="Wise", fees="0"),
        _wise_row("TRANSFER-7200000003", "12-03-2030 16:00:00.401", "-157.72", "EUR", "Sent money to PAYEE C", "195.38", "DEBIT", "TRANSFER", payee="PAYEE C", payee_account="XX00 0000 0000 0000 02", attachment=returned_url, fees="1.59"),
        _wise_row("TRANSFER-7200000003", "14-03-2030 11:00:00.500", "159.31", "EUR", "Sent money to PAYEE C", "354.69", "CREDIT", "TRANSFER", payee="PAYEE C", payee_account="XX00 0000 0000 0000 02", attachment=returned_url, fees="1.59"),
        _wise_row(*direct_debit[:4], "Paid to MERCHANT D", *direct_debit[4:], reference="dd-ref-d", merchant="MERCHANT D"),
        _wise_row(*top_up[:4], "Topped up account", *top_up[4:]),
    ]  # fmt: skip
    eur_april = [
        _wise_row(*direct_debit[:4], "向 MERCHANT D 付款", *direct_debit[4:], reference="dd-ref-d", merchant="MERCHANT D"),
        _wise_row(*top_up[:4], "为账户充值", *top_up[4:]),
        _wise_row("TRANSFER-7200000006", "03-04-2030 12:00:00.800", "-119.92", "EUR", "向 PAYEE E 汇款", "502.37", "DEBIT", "TRANSFER", payee="PAYEE E", payee_account="XX00 0000 0000 0000 03"),
        _wise_row("TRANSFER-7200000007", "08-04-2030 09:45:00.900", "59.92", "EUR", "从 PAYER F 收款，参考为 ref-f", "562.29", "CREDIT", "DEPOSIT", reference="ref-f", payer="PAYER F"),
    ]  # fmt: skip
    usd_march = [
        _wise_row("BALANCE-7300000001", "04-03-2030 10:00:00.201", "566.32", "USD", "Converted 518.75 EUR to 566.32 USD", "566.32", "CREDIT", "CONVERSION", exchange=conversion),
        _wise_row("DIRECT_DEBIT-73000008", "20-03-2030 06:15:00.100", "-15.99", "USD", "Paid to MERCHANT G", "550.33", "DEBIT", "DIRECT_DEBIT", reference="dd-ref-g", merchant="MERCHANT G"),
    ]  # fmt: skip
    _write_wise(out_dir / "Wise_EUR_20300301-20300331.csv", eur_march)
    _write_wise(out_dir / "Wise_EUR_20300316-20300415.csv", eur_april)
    _write_wise(out_dir / "Wise_USD_20300301-20300331.csv", usd_march)
