#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""茶叶出口农残：欧盟限量对照工具（多日期判定）。

子命令：lookup / changes / template / check。
只用标准库；数据在 data/eu_tea_mrl.json 与 data/cn_names.csv。
"""
import argparse
import csv
import json
import sys
from datetime import date as _date
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA_DIR = BASE / "data"
MRL_JSON = DATA_DIR / "eu_tea_mrl.json"
CN_CSV = DATA_DIR / "cn_names.csv"

DEFAULT_MRL = 0.01
DEFAULT_BASIS = "默认 0.01（396/2005 第18条第1款b）"
NOT_IN_EU_PREFIX = "NOT_IN_EU:"

# 欧盟计划中、尚无施行日期的草案修订（只提示，不参与正式判定）
DRAFTS = [
    {
        "cn": "虫螨腈",
        "en": "Chlorfenapyr",
        "current": 50,
        "draft": 0.01,          # AGRINFO 正文值，判定按此值
        "draft_alt": 0.1,       # AGRINFO 表格值（定量限），仅一并显示
        "effective": "2027-07",
        "source": "https://agrinfo.eu/book-of-reports/maximum-residue-levels-for-chlorfenapyr/",
        "note": "AGRINFO 正文写 0.01、表格写 0.1*，两值都列出，判定按 0.01",
    },
]

ND_TOKENS = ("未检出", "ND", "<LOQ", "nd", "N.D.")


# ---------------------------------------------------------------- 数据加载
def load_mrl():
    with open(MRL_JSON, encoding="utf-8") as f:
        return json.load(f)


def load_cn_names():
    """返回列表 [{cn, aliases[], eu_prefix, note}]。"""
    rows = []
    with open(CN_CSV, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            rows.append({
                "cn": (r.get("中文名") or "").strip(),
                "aliases": [a.strip() for a in (r.get("别名") or "").split("|") if a.strip()],
                "eu_prefix": (r.get("欧盟名称开头") or "").strip(),
                "note": (r.get("备注") or "").strip(),
            })
    return rows


# ---------------------------------------------------------------- 查找
class Hit(object):
    """find() 的结果。in_eu=False 表示明确不在欧盟清单。"""

    def __init__(self, cn="", en="", substance=None, in_eu=True, note=""):
        self.cn = cn
        self.en = en
        self.substance = substance
        self.in_eu = in_eu
        self.note = note

    @property
    def recognized(self):
        return True


def _normalize(name):
    name = (name or "").strip()
    return name.replace("，", ",")


def find(name, data=None, cn_rows=None):
    """输入中文名、别名或英文名，返回 Hit 或 None（未识别）。"""
    q = _normalize(name)
    if not q:
        return None
    if data is None:
        data = load_mrl()
    if cn_rows is None:
        cn_rows = load_cn_names()

    ql = q.lower()
    # 1) 精确匹配中文名 / 别名
    for row in cn_rows:
        names = [row["cn"]] + row["aliases"]
        if any(_normalize(n).lower() == ql for n in names if n):
            prefix = row["eu_prefix"]
            if prefix.startswith(NOT_IN_EU_PREFIX):
                return Hit(cn=row["cn"], en=prefix[len(NOT_IN_EU_PREFIX):],
                           substance=None, in_eu=False, note=row["note"])
            subs = _match_prefix(data, prefix)
            en = subs["name"] if subs else prefix
            return Hit(cn=row["cn"], en=en, substance=subs, in_eu=bool(subs),
                       note=row["note"])
    # 2) 英文名在 substances 的 name 里不区分大小写 startswith
    subs = _match_prefix(data, q)
    if subs is not None:
        return Hit(cn="", en=subs["name"], substance=subs, in_eu=True)
    return None


def _match_prefix(data, prefix):
    """在 substances 的 name 里不区分大小写 startswith；多个命中取 name 最短的。"""
    if not prefix:
        return None
    p = prefix.lower()
    cands = [s for s in data["substances"] if s["name"].lower().startswith(p)]
    if not cands:
        return None
    return min(cands, key=lambda s: len(s["name"]))


# ---------------------------------------------------------------- 限量与判定
def fmt_num(v):
    if v is None:
        return ""
    s = ("%.6f" % float(v)).rstrip("0").rstrip(".")
    return s if s else "0"


def limit_at(hit, date_str):
    """返回 (limit_text, numeric_or_None, kind, note)。kind: mrl/nomrl/blank/not_in_eu/unrecognized。

    kind=="mrl" 时 numeric 为限量值；nomrl 无数值；blank/not_in_eu 返回默认 0.01。
    """
    if hit is None or not hit.recognized:
        return "未识别", None, "unrecognized", ""
    if not hit.in_eu or hit.substance is None:
        return "0.01(默认)", DEFAULT_MRL, "not_in_eu", "不在欧盟清单，默认 0.01（396/2005 第18条第1款b）"
    entry = None
    for t in hit.substance.get("timeline", []):
        if t.get("from") and t["from"] <= date_str:
            entry = t  # timeline 升序，最后一条即生效
    if entry is None:
        return "0.01(默认)", DEFAULT_MRL, "blank", ""
    kind = entry.get("kind", "mrl")
    note = entry.get("note", "") or ""
    if kind == "nomrl":
        return "无需限量", None, "nomrl", note
    if kind == "blank":
        text = "0.01(默认)"
        return text, DEFAULT_MRL, "blank", note
    star = "*" if entry.get("loq") else ""
    val = entry.get("value")
    return fmt_num(val) + star, val, "mrl", note


def parse_value(raw):
    """解析检测值。返回 (kind, number_or_raw_string)。kind: num / nd / invalid。"""
    s = (raw or "").strip()
    if not s:
        return "invalid", raw
    if any(t.lower() in s.lower() for t in ["未检出"]) or s.upper() in ("ND", "N.D.", "<LOQ") or s.startswith("<"):
        return "nd", s
    try:
        return "num", float(s)
    except ValueError:
        return "invalid", s


def judge(value_kind, value, limit_kind, limit_num, strict_2x=True):
    """返回判定字符串：未检出/无需限量/未识别/合格/超限量/不合格。"""
    if value_kind == "nd":
        return "未检出"
    if value_kind == "invalid":
        return "数值缺失或无法解析"
    if limit_kind == "unrecognized":
        return "未识别"
    if limit_kind == "nomrl":
        return "无需限量"
    lim = limit_num
    if value <= lim:
        return "合格"
    if value <= 2 * lim:
        return "超限量"
    return "不合格"


# ---------------------------------------------------------------- lookup
def cmd_lookup(args, data, cn_rows):
    hit = find(args.name, data, cn_rows)
    if hit is None:
        print("未识别：%s（请用英文名重试，如 Acetamiprid）" % args.name)
        return 0
    print("名称：%s" % (hit.cn or "(无中文名映射)"))
    print("欧盟名称：%s" % hit.en)
    if not hit.in_eu or hit.substance is None:
        print("不在欧盟茶叶限量清单，任何日期均按默认 0.01 mg/kg 判（396/2005 第18条第1款b）。")
    else:
        print("时间线：")
        for t in hit.substance["timeline"]:
            val = _entry_text(t)
            if t.get("kind") == "blank" and t.get("value") is None:
                val = "空，按默认0.01"
            note = ("  " + t["note"]) if t.get("note") else ""
            print("  %s  限量 %-10s  %s%s" % (t.get("from"), val, t.get("reg", ""), note))
        today = _date.today().isoformat()
        cur_text, _, cur_kind, _ = limit_at(hit, today)
        print("  今天（%s）生效限量：%s%s" % (today, cur_text, "（无需限量，附件IV）" if cur_kind == "nomrl" else ""))
        fut_text, _, _, _ = limit_at(hit, "9999-12-31")
        if fut_text != cur_text:
            print("  已定的最新版本（未来生效）：%s" % fut_text)
    if hit.substance and hit.substance.get("plans"):
        print("计划中修订（未定施行日期）：")
        for p in hit.substance["plans"]:
            val = fmt_num(p.get("value")) + ("*" if p.get("loq") else "") if p.get("value") is not None else "-"
            print("  %s  %s  %s" % (val, p.get("reg", ""), p.get("note", "")))
    for d in DRAFTS:
        if hit.cn == d["cn"] or (hit.en and hit.en.lower().startswith(d["en"].lower())):
            print("草案风险：现行 %s → 草案新值 %s*（表格值 %s*），预计 %s 起；判定仍按 %s。出处：%s"
                  % (fmt_num(d["current"]), fmt_num(d["draft"]), fmt_num(d["draft_alt"]),
                     d["effective"], fmt_num(d["draft"]), d["source"]))
    if hit.note:
        print("备注：%s" % hit.note)
    return 0


# ---------------------------------------------------------------- changes
def cmd_changes(args, data, cn_rows):
    d_from = args.frm
    d_to = args.to
    changes = []
    for s in data["substances"]:
        prev = None
        for t in s.get("timeline", []):
            f = t.get("from")
            if f and d_from <= f <= d_to and prev is not None:
                if (t.get("value"), t.get("kind")) != (prev.get("value"), prev.get("kind")):
                    changes.append((f, s, prev, t))
            prev = t
    changes.sort(key=lambda c: c[0])
    print("== 限量变化（%s 至 %s）==" % (d_from, d_to))
    if not changes:
        print("（无）")
    for f, s, old, new in changes:
        cn = _cn_for_substance(s, cn_rows)
        print("  %s  %s%s  %s → %s  %s"
              % (f, s["name"], ("（%s）" % cn) if cn else "",
                 _entry_text(old), _entry_text(new), new.get("reg", "")))
    print("== 计划中修订（值与当前不同，未定日期）==")
    shown = 0
    for s in data["substances"]:
        cur = None
        for t in s.get("timeline", []):
            if t.get("from") and t["from"] <= "9999-12-31":
                cur = t
        for p in s.get("plans", []):
            if cur is not None and (p.get("value"), p.get("kind")) != (cur.get("value"), cur.get("kind")):
                print("  %s  当前 %s → 计划 %s  %s（未定日期）"
                      % (s["name"], _entry_text(cur), _entry_text(p), p.get("reg", "")))
                shown += 1
    if not shown:
        print("（无）")
    print("== 草案（不影响正式判定）==")
    for d in DRAFTS:
        print("  %s/%s  现行 %s → 草案 %s*（表格值 %s*），预计 %s 起。出处：%s"
              % (d["cn"], d["en"], fmt_num(d["current"]), fmt_num(d["draft"]),
                 fmt_num(d["draft_alt"]), d["effective"], d["source"]))
    return 0


def _entry_text(t):
    star = "*" if t.get("loq") else ""
    if t.get("kind") == "nomrl":
        return "无需限量"
    v = fmt_num(t.get("value")) + star if t.get("value") is not None else "-"
    if t.get("kind") == "blank":
        return "%s(默认0.01)" % v
    return v


def _cn_for_substance(s, cn_rows):
    n = s["name"].lower()
    for row in cn_rows:
        p = row["eu_prefix"]
        if p and not p.startswith(NOT_IN_EU_PREFIX) and n.startswith(p.lower()):
            return row["cn"]
    return ""


# ---------------------------------------------------------------- template
TEMPLATE_HEADER = ["样品编号", "品名", "农药", "检测值mg/kg", "国标限量mg/kg"]


def cmd_template(args):
    path = Path(args.file)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(TEMPLATE_HEADER)
    print("模板已写入：%s" % path.resolve())
    return 0


# ---------------------------------------------------------------- check
def _read_csv_rows(path):
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gbk")
    reader = csv.DictReader(text.splitlines())
    rows = list(reader)
    return rows


def _all_future_dates(data, today_str):
    ds = set()
    for s in data["substances"]:
        for t in s.get("timeline", []):
            f = t.get("from")
            if f and f > today_str:
                ds.add(f)
    return sorted(ds)


def cmd_check(args, data, cn_rows):
    today = args.today or _date.today().isoformat()
    if args.dates:
        extra = [d.strip() for d in args.dates.split(",") if d.strip()]
    else:
        extra = [d for d in _all_future_dates(data, today) if d > today]
    dates = [today]
    for d in extra:
        if d != today:
            dates.append(d)

    rows = _read_csv_rows(args.report)
    results = []
    per_date_stats = {d: {"不合格": 0, "超限量": 0} for d in dates}
    cn_ok_eu_over = 0
    unrecognized_n = 0
    any_fail = False

    for r in rows:
        pest = (r.get("农药") or "").strip()
        sample = (r.get("样品编号") or "").strip()
        pname = (r.get("品名") or "").strip()
        vkind, vnode = parse_value(r.get("检测值mg/kg"))
        cn_raw = (r.get("国标限量mg/kg") or "").strip()
        try:
            cn_lim = float(cn_raw) if cn_raw else None
        except ValueError:
            cn_lim = None

        hit = find(pest, data, cn_rows)
        per_date = {}
        for d in dates:
            ltext, lnum, lkind, lnote = limit_at(hit, d)
            v = judge(vkind, vnode, lkind, lnum)
            per_date[d] = (ltext, lkind, v)
            if v in ("不合格", "超限量"):
                per_date_stats[d][v] += 1
            if v == "不合格":
                any_fail = True

        today_verdict = per_date[today][2]
        cn_cmp = ""
        if cn_lim is not None and vkind == "num" and vnode <= cn_lim \
                and today_verdict in ("超限量", "不合格"):
            cn_cmp = "国标合格但欧盟超"
            cn_ok_eu_over += 1

        draft_risk = ""
        for dr in DRAFTS:
            if hit is not None and (hit.cn == dr["cn"] or (hit.en and hit.en.lower().startswith(dr["en"].lower()))):
                if vkind == "num" and vnode > dr["draft"]:
                    draft_risk = "草案施行后超（预计%s）" % dr["effective"]

        plan_note = ""
        if hit is not None and hit.substance and hit.substance.get("plans"):
            cur = None
            for t in hit.substance["timeline"]:
                if t.get("from") and t["from"] <= today:
                    cur = t
            for p in hit.substance["plans"]:
                if cur is not None and (p.get("value"), p.get("kind")) != (cur.get("value"), cur.get("kind")):
                    plan_note = "欧盟计划改为 %s（未定日期，%s）" % (_entry_text(p), p.get("reg", ""))
                    if vkind == "num" and p.get("kind") == "mrl" and p.get("value") is not None and vnode > p["value"]:
                        plan_note += "，按计划值会超"
                    break

        notes = []
        if hit is not None and hit.note:
            notes.append(hit.note)
        # blank 的 note（按今天的限量条目取）
        _, _, lkind, lnote = limit_at(hit, today)
        if lkind == "blank" and lnote:
            notes.append(lnote)
        if hit is not None and not hit.in_eu:
            notes.append("不在欧盟清单，默认 0.01（396/2005 第18条第1款b）")
        remark = "；".join(notes)

        if any(per_date[d][2] == "未识别" for d in dates):
            unrecognized_n += 1

        rec = {
            "样品编号": sample,
            "品名": pname,
            "农药": pest,
            "欧盟名称": hit.en if hit else "",
            "检测值": r.get("检测值mg/kg", ""),
            "国标限量": cn_raw,
            "国标对比": cn_cmp,
            "草案风险": draft_risk,
            "计划修订": plan_note,
            "备注": remark,
        }
        for d in dates:
            ltext, _, v = per_date[d]
            rec["%s 欧盟限量" % d] = ltext
            rec["%s 判定" % d] = v
        results.append(rec)

    # 屏幕摘要
    print("== 欧盟限量对照摘要（今天 %s，判定日期：%s）==" % (today, "、".join(dates)))
    for d in dates:
        st = per_date_stats[d]
        print("  %s：不合格 %d 项 / 超限量 %d 项" % (d, st["不合格"], st["超限量"]))
    print("  国标合格但欧盟超：%d 项" % cn_ok_eu_over)
    print("  未识别：%d 项" % unrecognized_n)

    out_dir = Path(args.out) if args.out else BASE / "out"
    out_dir.mkdir(parents=True, exist_ok=True)

    header = ["样品编号", "品名", "农药", "欧盟名称", "检测值", "国标限量"]
    for d in dates:
        header += ["%s 欧盟限量" % d, "%s 判定" % d]
    header += ["国标对比", "草案风险", "计划修订", "备注"]

    summary_path = out_dir / "summary.csv"
    with open(summary_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for rec in results:
            w.writerow([rec.get(h, "") for h in header])

    result_path = out_dir / "result.json"
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump({"generated_for_today": today, "dates": dates, "rows": results},
                  f, ensure_ascii=False, indent=1)

    report_path = out_dir / "report.md"
    lines = ["# 茶叶出口欧盟限量对照报告", "",
             "判定日期：%s；今天：%s" % ("、".join(dates), today), "",
             "## 各日期计数", "",
             "| 日期 | 不合格 | 超限量 |", "|---|---|---|"]
    for d in dates:
        lines.append("| %s | %d | %d |" % (d, per_date_stats[d]["不合格"], per_date_stats[d]["超限量"]))
    lines += ["",
              "“超限量”说明：限量 < 检测值 ≤ 2×限量。欧盟执法按 SANTE/11312/2021 扣 50% 默认扩展不确定度，",
              "x−0.5x>限量 才判不合格，故这一档口岸可能放行但已超限量；买家合同常按限量本身判。",
              "", "## 需要关注的行", ""]
    bad = [rec for rec in results
           if any(rec.get("%s 判定" % d) in ("不合格", "超限量") for d in dates)
           or rec["国标对比"] == "国标合格但欧盟超" or rec["草案风险"] or rec.get("判定未识别")
           or rec["计划修订"].endswith("按计划值会超")
           or any(rec.get("%s 判定" % d) == "未识别" for d in dates)]
    by_sample = {}
    for rec in bad:
        by_sample.setdefault(rec["样品编号"], []).append(rec)
    if not bad:
        lines.append("（无不合格、超限量、国标合格但欧盟超、草案风险或未识别的行）")
    for sample in sorted(by_sample):
        lines.append("### %s（%s）" % (sample, by_sample[sample][0]["品名"]))
        for rec in by_sample[sample]:
            parts = ["%s（%s），检测值 %s" % (rec["农药"], rec["欧盟名称"] or "-", rec["检测值"])]
            for d in dates:
                parts.append("%s：%s（限量 %s）" % (d, rec["%s 判定" % d], rec["%s 欧盟限量" % d]))
            if rec["国标对比"]:
                parts.append(rec["国标对比"])
            if rec["草案风险"]:
                parts.append(rec["草案风险"])
            if rec["计划修订"]:
                parts.append(rec["计划修订"])
            if rec["备注"]:
                parts.append("备注：" + rec["备注"])
            lines.append("- " + "；".join(parts))
        lines.append("")
    meta = data.get("meta", {})
    lines += ["## 数据来源", "",
              "- %s" % meta.get("source", ""),
              "- API：%s" % meta.get("api", ""),
              "- 抓取日期：%s" % meta.get("fetched", ""),
              "",
              "> 免责：只做限量对照，不替代检测机构结论和进口国官方判定。"]
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print("已输出：%s、%s、%s" % (summary_path.name, report_path.name, result_path.name))
    return 1 if (args.strict and any_fail) else 0


# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description="茶叶出口农残：欧盟限量对照工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("lookup", help="查询某农药的欧盟限量时间线")
    p.add_argument("name")
    p.set_defaults(fn=cmd_lookup)

    p = sub.add_parser("changes", help="列出限量变化与草案")
    p.add_argument("--from", dest="frm", default="1900-01-01")
    p.add_argument("--to", default="2100-12-31")
    p.set_defaults(fn=cmd_changes)

    p = sub.add_parser("template", help="生成检测报告 CSV 模板")
    p.add_argument("file")
    p.set_defaults(fn=cmd_template)

    p = sub.add_parser("check", help="按多日期批量判定检测报告")
    p.add_argument("report")
    p.add_argument("--dates", default="")
    p.add_argument("--today", default="")
    p.add_argument("--out", default="")
    p.add_argument("--strict", action="store_true")
    p.set_defaults(fn=cmd_check)

    args = ap.parse_args(argv)
    data = load_mrl()
    cn_rows = load_cn_names()
    return args.fn(args, data, cn_rows)


if __name__ == "__main__":
    sys.exit(main())