#!/usr/bin/env python3
"""테스트용 가짜 API 응답(XML)을 만든다. 실제 데이터가 아니며 배포되지 않는다."""
import os
import random
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from collect import BUSAN_DISTRICTS, TARGET_GU, month_list  # noqa: E402

out = sys.argv[1]
today = date.fromisoformat(sys.argv[2])
os.makedirs(out, exist_ok=True)
rnd = random.Random(42)
start = today - timedelta(days=200)
months = month_list(start, today)

APTS = ["래미안", "자이", "더샵", "아이파크", "롯데캐슬", "푸르지오", "힐스테이트", "센텀"]


def item_xml(fields):
    return "<item>" + "".join(f"<{k}>{v}</{k}>" for k, v in fields.items()) + "</item>"


for gu, cd in BUSAN_DISTRICTS.items():
    complexes = [(f"{gu[:2]}{a}", f"{gu[:2]}동", f"{100 + i}") for i, a in enumerate(APTS)]
    for ym in months:
        y, m = int(ym[:4]), int(ym[4:])
        trades, rents = [], []
        for name, dong, jibun in complexes:
            base = rnd.randint(30000, 90000)
            for area in (59.9, 84.97):
                for _ in range(rnd.randint(0, 3)):
                    d = rnd.randint(1, 28)
                    if date(y, m, d) > today:
                        continue
                    price = int(base * (area / 84.97) * rnd.uniform(0.9, 1.1))
                    trades.append(item_xml({
                        "aptNm": name, "umdNm": dong, "jibun": jibun, "excluUseAr": area,
                        "dealYear": y, "dealMonth": m, "dealDay": d, "dealAmount": f"{price:,}",
                        "floor": rnd.randint(1, 25), "buildYear": 2010,
                        "dealingGbn": rnd.choice(["중개거래"] * 9 + ["직거래"]),
                        "cdealType": rnd.choice([""] * 19 + ["O"]),
                        "roadNm": "", "roadNmBonbun": "",
                    }))
                    if gu in TARGET_GU and rnd.random() < 0.6:
                        rents.append(item_xml({
                            "aptNm": name, "umdNm": dong, "jibun": jibun, "excluUseAr": area,
                            "dealYear": y, "dealMonth": m, "dealDay": d,
                            "deposit": f"{int(price * rnd.uniform(0.55, 0.75)):,}",
                            "monthlyRent": rnd.choice([0, 0, 0, 50]),
                        }))
        for kind, rows in (("trade", trades), ("rent", rents)):
            xml = ("<response><header><resultCode>000</resultCode><resultMsg>OK</resultMsg></header>"
                   f"<body><items>{''.join(rows)}</items><totalCount>{len(rows)}</totalCount></body></response>")
            with open(os.path.join(out, f"{kind}_{cd}_{ym}.xml"), "w", encoding="utf-8") as f:
                f.write(xml)
print("fixtures ok")
