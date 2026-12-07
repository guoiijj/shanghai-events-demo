#!/usr/bin/env python3
"""线索层：给活动补"主办/场地运营方"字段，并导出 B 端销售名单。

  python leads.py backfill          # 回填 organizer / organizer_type / off_topic
  python leads.py export            # 导出 reports/leads-YYYY-MM-DD.csv + .md
"""
from __future__ import annotations

import csv
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import store as db
from common import OPS_DIR, REPORT_DIR, log, read_json, today_sh

# 不属于"展览/市集/快闪/美食"的演出类，先标出来，发布时过滤
OFF_TOPIC_WORDS = (
    "巡演", "演唱会", "音乐会", "livehouse", "LIVEHOUSE", "Livehouse", "音乐现场",
    "专场", "乐队", "说唱", "DJ", "派对", "话剧", "脱口秀", "舞台剧", "音乐剧",
    "剧场", "巡礼", "粉丝见面会", "漫展嘉宾", "马拉松", "迎新跑", "徒步", "骑行",
    "赛事", "球赛", "运动会", "健身", "瑜伽", "跑步",
)
CORE_WORDS = ("市集", "集市", "夜市", "快闪", "展览", "画展", "花展", "花海", "灯会",
              "游园", "文创", "手作", "美食", "咖啡", "面包", "汉堡", "亲子", "宠物")

MALL_WORDS = ("万象城", "大悦城", "太古里", "太古汇", "K11", "合生汇", "印象城", "龙湖天街",
              "万达", "来福士", "新天地", "今潮8弄", "恒隆", "环贸", "荟聚", "天街",
              "银泰", "百联", "久光", "嘉里中心", "世纪汇", "正大广场", "L+mall", "L+MALL")
MUSEUM_WORDS = ("博物馆", "美术馆", "艺术馆", "展览馆", "纪念馆", "文化中心", "大剧院",
                "音乐厅", "图书馆", "科技馆")
PARK_WORDS = ("公园", "植物园", "动物园", "景区", "湿地", "森林", "绿道", "广场")
CONV_WORDS = ("会展中心", "博览中心", "展览中心", "国际展览", "世博展览馆", "国展")
LIVE_WORDS = ("LIVEHOUSE", "livehouse", "LIVE", "CLUB", "酒吧", "剧院", "剧场")
GOV_WORDS = ("文旅局", "人民政府", "街道", "党群", "文联", "体育局", "文化馆")


def classify_venue(name: str) -> str:
    n = name or ""
    if any(w in n for w in MALL_WORDS):
        return "mall"
    if any(w in n for w in MUSEUM_WORDS):
        return "museum"
    if any(w in n for w in CONV_WORDS):
        return "convention"
    if any(w in n for w in LIVE_WORDS):
        return "livehouse"
    if any(w in n for w in PARK_WORDS):
        return "park"
    if any(w in n for w in GOV_WORDS):
        return "gov"
    return "other"


FIT = {"mall": 5, "museum": 4, "park": 3, "convention": 3, "gov": 2, "other": 2, "livehouse": 1}


def is_off_topic(e: dict) -> bool:
    text = " ".join(str(e.get(k) or "") for k in ("title", "description", "location_name", "sub_tags"))
    if any(w in text for w in CORE_WORDS):
        return False
    return any(w in text for w in OFF_TOPIC_WORDS)


def extract_organizer(e: dict) -> str | None:
    desc = e.get("description") or ""
    m = re.search(r"由([^，。；]{2,30}?)(?:联合)?(?:主办|承办|运营|执行)", desc)
    if m:
        return m.group(1).strip()
    m = re.search(r"主办[方]?[：:]\s*([^，。；]{2,30})", desc)
    if m:
        return m.group(1).strip()
    return None


def backfill() -> None:
    store = db.load_store()
    n_org = n_off = 0
    for e in store["events"]:
        e["off_topic"] = is_off_topic(e)
        n_off += e["off_topic"]
        org = extract_organizer(e)
        venue = e.get("location_name") or ""
        if not org and venue:
            org = venue
        e["organizer"] = org
        e["organizer_type"] = classify_venue(org or venue)
        e["lead_fit"] = FIT.get(e["organizer_type"], 2)
        if org:
            n_org += 1
    db.save_store(store)
    log(f"回填完成：{len(store['events'])} 条，有主办/场地 {n_org} 条，演出类 {n_off} 条")


def export() -> None:
    store = db.load_store()
    cities = {c["code"]: c for c in (read_json(OPS_DIR / "cities.json", default=[]) or [])}
    groups: dict[tuple, dict] = defaultdict(lambda: {"events": [], "active": 0, "cats": set()})
    for e in store["events"]:
        if e.get("off_topic") or not e.get("organizer"):
            continue
        key = (e.get("city", "sh"), e["organizer"])
        g = groups[key]
        g["events"].append(e)
        g["cats"].add(e.get("category"))
        if e.get("status") in ("ongoing", "upcoming"):
            g["active"] += 1

    rows = []
    for (city, org), g in groups.items():
        evs = sorted(g["events"], key=lambda x: (-(x.get("status") in ("ongoing", "upcoming")), x.get("start_time") or ""))
        fit = max((e.get("lead_fit") or 2) for e in evs)
        rows.append({
            "score": fit * 5 + len(evs) * 4 + g["active"] * 6,
            "city": city,
            "city_name": (cities.get(city) or {}).get("name", city),
            "organizer": org,
            "type": (evs[0].get("organizer_type") or "other"),
            "fit": fit,
            "events": len(evs),
            "active": g["active"],
            "categories": "/".join(sorted(c for c in g["cats"] if c)),
            "sample_titles": " | ".join(e["title"][:30] for e in evs[:3]),
            "source_url": (evs[0].get("sources") or [{}])[0].get("url", ""),
            "last_verified": evs[0].get("last_verified") or "",
        })
    rows.sort(key=lambda r: (-r["score"], r["city"], r["organizer"]))

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    day = today_sh().isoformat()
    csv_path = REPORT_DIR / f"leads-{day}.csv"
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else
                           ["score", "city", "city_name", "organizer", "type", "fit", "events", "active",
                            "categories", "sample_titles", "source_url", "last_verified"])
        w.writeheader()
        w.writerows(rows)

    by_city: dict[str, int] = defaultdict(int)
    for r in rows:
        by_city[r["city_name"]] += 1
    top = rows[:30]
    md = [f"# B 端线索 {day}", "",
          f"- 可谈对象：{len(rows)} 个（按城市+主办/场地聚合，已剔除演出类）",
          f"- 覆盖城市：{len(by_city)} 个",
          "", "## 优先联系 Top 30", "",
          "| 分 | 城市 | 主办/场地 | 类型 | 活动数 | 在架 | 代表活动 |",
          "|---|---|---|---|---|---|---|"]
    for r in top:
        md.append(f"| {r['score']} | {r['city_name']} | {r['organizer']} | {r['type']} | {r['events']} | {r['active']} | {r['sample_titles'][:36]} |")
    md += ["", "## 按城市", ""]
    for c, n in sorted(by_city.items(), key=lambda kv: -kv[1]):
        md.append(f"- {c}：{n} 个")
    md_path = REPORT_DIR / f"leads-{day}.md"
    md_path.write_text("\n".join(md) + "\n", encoding="utf-8")
    log(f"导出 {len(rows)} 个线索 → {csv_path}")
    log(f"摘要 → {md_path}")


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    if cmd in ("backfill", "all"):
        backfill()
    if cmd in ("export", "all"):
        export()
    return 0


if __name__ == "__main__":
    sys.exit(main())
