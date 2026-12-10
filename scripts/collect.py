#!/usr/bin/env python3
"""부산 아파트 실거래가 수집기.

- 매매: 부산 16개 구·군 전체 → 구·군별 평당 중위가(최근 90일 vs 직전 90일)
- 전세 + 단지 지표: 핵심 5개 구(해운대·수영·동래·연제·부산진)
- 직거래·계약 해제 거래는 모두 제외
- 최근 90일 거래 3건 이상인 단지·평형만 '활발 단지'로 선별
- 괴리율(%) = (최신 실거래가 - 같은 단지·평형 최근 90일 다른 거래의 중위가) / 그 중위가 × 100
- 실행할 때마다 data/history.json 에 날짜별 스냅샷을 누적(최대 90개)

환경변수
  DATA_GO_KR_API_KEY  공공데이터포털 인증키 (Decoding/Encoding 어느 쪽이든 가능)
  KAKAO_REST_KEY      (선택) 카카오 로컬 REST 키. 있으면 좌표 정확도가 올라감
  FIXTURE_DIR         (테스트용) API 대신 로컬 XML 파일을 읽음
  TODAY               (테스트용) 기준일 YYYY-MM-DD
"""
from __future__ import annotations

import json
import os
import random
import statistics
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import requests

KST = timezone(timedelta(hours=9))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
FIXTURE_DIR = os.environ.get("FIXTURE_DIR")

TRADE_ENDPOINTS = [
    "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
    "https://apis.data.go.kr/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev",
]
RENT_ENDPOINT = "https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent"

BUSAN_DISTRICTS = {
    "중구": "26110", "서구": "26140", "동구": "26170", "영도구": "26200",
    "부산진구": "26230", "동래구": "26260", "남구": "26290", "북구": "26320",
    "해운대구": "26350", "사하구": "26380", "금정구": "26410", "강서구": "26440",
    "연제구": "26470", "수영구": "26500", "사상구": "26530", "기장군": "26710",
}
TARGET_GU = ["해운대구", "수영구", "동래구", "연제구", "부산진구"]

RECENT_DAYS = 90          # '최근' 구간
PREV_DAYS = 90            # 비교용 '직전' 구간
ACTIVE_MIN_TRADES = 3     # 활발 단지 기준 (최근 90일 거래 건수)
HISTORY_KEEP = 90         # 스냅샷 보관 개수
PYEONG = 3.305785         # 1평 = 3.305785㎡
GEOCODE_MAX_NEW = 400     # 한 번 실행에 새로 좌표를 찾는 최대 단지 수
USER_AGENT = "busan-realestate-briefing/1.0 (https://github.com/mozoim/busan-apt-tracker)"

session = requests.Session()
session.headers["User-Agent"] = USER_AGENT


# ---------------------------------------------------------------- 공통 유틸
def today_kst() -> date:
    if os.environ.get("TODAY"):
        return date.fromisoformat(os.environ["TODAY"])
    return datetime.now(KST).date()


def load_json(name, default):
    path = os.path.join(DATA_DIR, name)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(name, obj):
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def txt(item, *tags) -> str:
    for t in tags:
        v = item.findtext(t)
        if v is not None and v.strip():
            return v.strip()
    return ""


def to_int(s: str) -> int:
    s = (s or "").replace(",", "").strip()
    try:
        return int(float(s))
    except ValueError:
        return 0


def to_float(s: str) -> float:
    try:
        return float((s or "").replace(",", "").strip())
    except ValueError:
        return 0.0


def month_list(start: date, end: date):
    """start~end 사이 계약년월(YYYYMM) 목록."""
    y, m = start.year, start.month
    out = []
    while (y, m) <= (end.year, end.month):
        out.append(f"{y}{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def median(xs):
    return statistics.median(xs) if xs else None


# ---------------------------------------------------------------- API 호출
def service_key() -> str:
    key = os.environ.get("DATA_GO_KR_API_KEY", "").strip()
    if not key and not FIXTURE_DIR:
        sys.exit("[오류] DATA_GO_KR_API_KEY 가 비어 있습니다. 저장소 Settings > Secrets 에 등록하세요.")
    # Encoding 키(%2B 등 포함)를 넣었어도 이중 인코딩되지 않도록 한 번 풀어 둔다
    return urllib.parse.unquote(key)


class ApiError(RuntimeError):
    pass


def fetch_items(url: str, lawd_cd: str, ym: str, kind: str):
    """한 구·군, 한 달치 item 목록 (페이지 자동 순회)."""
    if FIXTURE_DIR:
        path = os.path.join(FIXTURE_DIR, f"{kind}_{lawd_cd}_{ym}.xml")
        if not os.path.exists(path):
            return []
        return ET.parse(path).getroot().findall(".//item")

    items, page = [], 1
    while True:
        params = {"serviceKey": service_key(), "LAWD_CD": lawd_cd, "DEAL_YMD": ym,
                  "numOfRows": 1000, "pageNo": page}
        for attempt in range(4):
            try:
                r = session.get(url, params=params, timeout=30)
                if r.status_code in (429, 500, 502, 503, 504):
                    raise ApiError(f"HTTP {r.status_code}")
                break
            except (requests.RequestException, ApiError) as e:
                if attempt == 3:
                    raise ApiError(f"{kind} {lawd_cd} {ym}: {e}") from e
                time.sleep(2 * (attempt + 1))
        if r.status_code != 200:
            raise ApiError(f"{kind} {lawd_cd} {ym}: HTTP {r.status_code} {r.text[:200]}")
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError as e:
            raise ApiError(f"{kind} {lawd_cd} {ym}: XML 아님 → {r.text[:200]}") from e

        code = txt(root, ".//resultCode", ".//returnReasonCode")
        msg = txt(root, ".//resultMsg", ".//returnAuthMsg", ".//errMsg")
        if code and code not in ("00", "000"):
            raise ApiError(f"{kind} {lawd_cd} {ym}: {code} {msg}")

        page_items = root.findall(".//item")
        items.extend(page_items)
        total = to_int(txt(root, ".//totalCount"))
        if not page_items or len(items) >= total:
            return items
        page += 1
        time.sleep(0.2)


_trade_endpoint = None


def fetch_trades(lawd_cd: str, ym: str):
    """매매 API. '기본'과 '상세' 중 활용신청된 쪽을 자동으로 찾는다."""
    global _trade_endpoint
    if FIXTURE_DIR:
        return fetch_items("", lawd_cd, ym, "trade")
    if _trade_endpoint:
        return fetch_items(_trade_endpoint, lawd_cd, ym, "trade")
    last_err = None
    for ep in TRADE_ENDPOINTS:
        try:
            items = fetch_items(ep, lawd_cd, ym, "trade")
            _trade_endpoint = ep
            print(f"[정보] 매매 API 엔드포인트: {ep.rsplit('/', 1)[-1]}")
            return items
        except ApiError as e:
            last_err = e
            print(f"[경고] {ep.rsplit('/', 1)[-1]} 실패 → 다음 엔드포인트 시도 ({e})")
    raise last_err


# ---------------------------------------------------------------- 파싱
def parse_trade(item, gu: str):
    if txt(item, "dealingGbn") == "직거래":
        return None
    if txt(item, "cdealType", "cdealtype"):  # 계약 해제 표시가 있으면 제외
        return None
    price = to_int(txt(item, "dealAmount"))
    area = to_float(txt(item, "excluUseAr"))
    y, m, d = to_int(txt(item, "dealYear")), to_int(txt(item, "dealMonth")), to_int(txt(item, "dealDay"))
    if price <= 0 or area <= 0 or not (y and m and d):
        return None
    apt = txt(item, "aptNm")
    dong = txt(item, "umdNm")
    jibun = txt(item, "jibun")
    road = txt(item, "roadNm")
    road_no = to_int(txt(item, "roadNmBonbun"))
    return {
        "gu": gu, "dong": dong, "apt": apt, "jibun": jibun,
        "road": f"{road} {road_no}" if road and road_no else "",
        "area": area, "area_key": round(area),
        "date": date(y, m, d), "price": price,
        "floor": to_int(txt(item, "floor")),
        "build_year": to_int(txt(item, "buildYear")),
    }


def parse_rent(item, gu: str):
    deposit = to_int(txt(item, "deposit"))
    monthly = to_int(txt(item, "monthlyRent"))
    area = to_float(txt(item, "excluUseAr"))
    y, m, d = to_int(txt(item, "dealYear")), to_int(txt(item, "dealMonth")), to_int(txt(item, "dealDay"))
    if monthly != 0 or deposit <= 0 or area <= 0 or not (y and m and d):
        return None  # 순수 전세만 사용
    return {"gu": gu, "dong": txt(item, "umdNm"), "apt": txt(item, "aptNm"),
            "jibun": txt(item, "jibun"), "area_key": round(area),
            "date": date(y, m, d), "deposit": deposit}


def complex_key(r) -> str:
    return f"{r['gu']}|{r['dong']}|{r['apt']}|{r['jibun']}"


# ---------------------------------------------------------------- 좌표
GEO_VERSION = 3   # 좌표 판정 규칙이 바뀌면 올려서 캐시를 다시 계산
# Nominatim 결과 중 단지 위치가 아니라 '지역 중심점'인 유형
APPROX_TYPES = {"suburb", "quarter", "neighbourhood", "city_district", "borough", "city", "town",
                "village", "hamlet", "county", "state", "province", "postcode", "road", "country", "region"}


def geocode_kakao(query: str, key: str):
    """카카오 주소 검색 → (lat, lng, precise)."""
    r = session.get("https://dapi.kakao.com/v2/local/search/address.json",
                    params={"query": query}, headers={"Authorization": f"KakaoAK {key}"}, timeout=15)
    if r.ok and r.json().get("documents"):
        d = r.json()["documents"][0]
        precise = d.get("address_type") in ("REGION_ADDR", "ROAD_ADDR")  # 지번·도로명 주소 단위만 정확
        return float(d["y"]), float(d["x"]), precise
    return None


def geocode_kakao_keyword(query: str, key: str):
    r = session.get("https://dapi.kakao.com/v2/local/search/keyword.json",
                    params={"query": query}, headers={"Authorization": f"KakaoAK {key}"},
                    timeout=15)
    if r.ok and r.json().get("documents"):
        d = r.json()["documents"][0]
        return float(d["y"]), float(d["x"]), True
    return None


def geocode_nominatim(query: str):
    """Nominatim 검색 → (lat, lng, precise). 동·도로 중심점은 precise=False."""
    time.sleep(1.1)  # Nominatim 이용 정책: 초당 1회 이하
    r = session.get("https://nominatim.openstreetmap.org/search",
                    params={"q": query, "format": "jsonv2", "limit": 1, "countrycodes": "kr"}, timeout=20)
    if r.ok and r.json():
        d = r.json()[0]
        kind = d.get("addresstype") or d.get("type") or ""
        return float(d["lat"]), float(d["lon"]), kind not in APPROX_TYPES
    return None


def spread(ck: str, lat: float, lng: float):
    """같은 동 중심점에 몰린 단지를 반경 150~450m 고리에 고정 배치(겹침 방지용, 실제 위치 아님)."""
    import math
    rnd = random.Random(ck)
    ang, dist = rnd.uniform(0, 2 * math.pi), rnd.uniform(150, 450)
    return lat + dist * math.cos(ang) / 111000, lng + dist * math.sin(ang) / (111000 * math.cos(math.radians(lat)))


def resolve_coords(complexes: dict):
    """단지 좌표를 찾아 data/geocache.json 에 캐시.
    정확한 위치를 못 찾으면 법정동 중심 근처에 흩어 놓고 level='dong'으로 표시한다."""
    cache = load_json("geocache.json", {})
    if FIXTURE_DIR:
        centers = {"해운대구": (35.163, 129.163), "수영구": (35.145, 129.113), "동래구": (35.205, 129.083),
                   "연제구": (35.176, 129.080), "부산진구": (35.163, 129.053)}
        for ck, info in complexes.items():
            if ck not in cache:
                rnd = random.Random(ck)
                la, lo = centers.get(info["gu"], (35.18, 129.07))
                cache[ck] = {"lat": la + rnd.uniform(-0.02, 0.02), "lng": lo + rnd.uniform(-0.02, 0.02),
                             "level": "test", "v": GEO_VERSION}
        save_json("geocache.json", cache)
        return cache

    kakao = os.environ.get("KAKAO_REST_KEY", "").strip()
    if kakao:
        # 키·권한 점검: 부산시청 주소로 한 번 호출해 보고, 실패하면 이유를 남기고 OSM으로 대체
        try:
            r = session.get("https://dapi.kakao.com/v2/local/search/address.json",
                            params={"query": "부산광역시 연제구 중앙대로 1001"},
                            headers={"Authorization": f"KakaoAK {kakao}"}, timeout=15)
            if r.ok:
                print(f"[정보] 카카오 API 정상 (결과 {len(r.json().get('documents', []))}건)")
            else:
                print(f"[경고] 카카오 API 실패 HTTP {r.status_code}: {r.text[:300]} → OpenStreetMap으로 대체")
                kakao = ""
        except requests.RequestException as e:
            print(f"[경고] 카카오 API 연결 실패: {e} → OpenStreetMap으로 대체")
            kakao = ""
    src = "kakao" if kakao else "osm"
    looked = exact = 0
    for ck, info in complexes.items():
        c = cache.get(ck)
        if c and (c["level"] == "exact" or (c.get("v") == GEO_VERSION and c.get("src") == src)):
            continue  # 이미 정확하거나, 같은 방법으로 이미 시도함
        if looked >= GEOCODE_MAX_NEW:
            break
        looked += 1
        gu, dong, apt, jibun, road = info["gu"], info["dong"], info["apt"], info["jibun"], info["road"]
        try:
            hit = None
            if kakao:
                tries = [lambda: geocode_kakao(f"부산광역시 {gu} {dong} {jibun}", kakao),
                         lambda: geocode_kakao(f"부산광역시 {gu} {road}", kakao) if road else None,
                         lambda: geocode_kakao_keyword(f"부산 {gu} {apt}", kakao)]
            else:
                tries = [lambda: geocode_nominatim(f"부산광역시 {gu} {road}") if road else None,
                         lambda: geocode_nominatim(f"{apt}, {dong}, {gu}, 부산광역시"),
                         lambda: geocode_nominatim(f"부산광역시 {gu} {dong} {jibun}")]
            for t in tries:
                h = t()
                if h and h[2]:
                    hit = h
                    break
            if hit:
                cache[ck] = {"lat": hit[0], "lng": hit[1], "level": "exact", "src": src, "v": GEO_VERSION}
                exact += 1
                continue
            dkey = f"__dong__|{gu}|{dong}"
            if dkey not in cache:
                dh = geocode_kakao(f"부산광역시 {gu} {dong}", kakao) if kakao else geocode_nominatim(f"{dong}, {gu}, 부산광역시")
                if dh:
                    cache[dkey] = {"lat": dh[0], "lng": dh[1], "level": "dong-center"}
            if dkey in cache:
                la, lo = spread(ck, cache[dkey]["lat"], cache[dkey]["lng"])
                cache[ck] = {"lat": la, "lng": lo, "level": "dong", "src": src, "v": GEO_VERSION}
        except requests.RequestException as e:
            print(f"[경고] 좌표 조회 실패 {apt}: {e}")
    save_json("geocache.json", cache)
    print(f"[정보] 좌표 조회 {looked}건 중 정확 {exact}건 ({'카카오' if kakao else 'OpenStreetMap'})")
    return cache


# ---------------------------------------------------------------- 메인
def run():
    today = today_kst()
    recent_from = today - timedelta(days=RECENT_DAYS - 1)
    prev_from = recent_from - timedelta(days=PREV_DAYS)
    months_trade = month_list(prev_from, today)
    months_rent = month_list(recent_from, today)
    print(f"[정보] 기준일 {today} / 최근 {recent_from}~{today} / 직전 {prev_from}~{recent_from - timedelta(days=1)}")

    errors = []
    district_rows = []
    trades_by_id = defaultdict(list)       # 단지·평형 id → 거래 목록 (핵심 5개 구, 최근 180일)
    complex_info = {}

    for gu, cd in BUSAN_DISTRICTS.items():
        recent_ppy, prev_ppy, recent_prices = [], [], []
        for ym in months_trade:
            try:
                items = fetch_trades(cd, ym)
            except ApiError as e:
                errors.append(str(e))
                print(f"[오류] {e}")
                continue
            for it in items:
                t = parse_trade(it, gu)
                if not t or t["date"] < prev_from or t["date"] > today:
                    continue
                ppy = t["price"] / (t["area"] / PYEONG)  # 평당가(만원)
                if t["date"] >= recent_from:
                    recent_ppy.append(ppy)
                    recent_prices.append(t["price"])
                else:
                    prev_ppy.append(ppy)
                if gu in TARGET_GU:
                    ck = complex_key(t)
                    cid = f"{ck}|{t['area_key']}"
                    trades_by_id[cid].append(t)
                    complex_info.setdefault(ck, {k: t[k] for k in ("gu", "dong", "apt", "jibun", "road")})
            time.sleep(0.1)

        r_med, p_med = median(recent_ppy), median(prev_ppy)
        district_rows.append({
            "gu": gu,
            "target": gu in TARGET_GU,
            "recent_ppy": round(r_med) if r_med else None,
            "prev_ppy": round(p_med) if p_med else None,
            "change_pct": round((r_med - p_med) / p_med * 100, 2) if r_med and p_med else None,
            "recent_median_price": round(median(recent_prices)) if recent_prices else None,
            "recent_count": len(recent_ppy),
            "prev_count": len(prev_ppy),
        })
        print(f"  {gu}: 최근 {len(recent_ppy)}건 / 직전 {len(prev_ppy)}건")

    # 전세 (핵심 5개 구, 최근 90일)
    jeonse = defaultdict(list)
    for gu in TARGET_GU:
        for ym in months_rent:
            try:
                items = fetch_items(RENT_ENDPOINT, BUSAN_DISTRICTS[gu], ym, "rent")
            except ApiError as e:
                errors.append(str(e))
                print(f"[오류] {e}")
                continue
            for it in items:
                r = parse_rent(it, gu)
                if r and recent_from <= r["date"] <= today:
                    jeonse[f"{complex_key(r)}|{r['area_key']}"].append(r["deposit"])
            time.sleep(0.1)

    # 활발 단지 선별 + 지표 계산
    prev_latest = {it["id"]: it for it in load_json("latest.json", {}).get("items", [])}
    items = []
    for cid, ts in trades_by_id.items():
        recent = sorted([t for t in ts if t["date"] >= recent_from], key=lambda t: (t["date"], t["price"]))
        if len(recent) < ACTIVE_MIN_TRADES:
            continue
        latest = recent[-1]
        others = [t["price"] for t in recent[:-1]]
        base = median(others)
        gap_pct = round((latest["price"] - base) / base * 100, 2)
        j = jeonse.get(cid, [])
        j_med = round(median(j)) if j else None
        all_sorted = sorted(ts, key=lambda t: t["date"])
        trade_list = [{"d": t["date"].isoformat(), "p": t["price"], "f": t["floor"]} for t in all_sorted]

        # 직전 수집 이후 새로 공개된 거래 수
        seen = {(x["d"], x["p"], x["f"]) for x in prev_latest.get(cid, {}).get("trades", [])}
        new_trades = 0 if cid not in prev_latest else sum((x["d"], x["p"], x["f"]) not in seen for x in trade_list)

        ck = cid.rsplit("|", 1)[0]
        info = complex_info[ck]
        items.append({
            "id": cid, "ck": ck, "gu": info["gu"], "dong": info["dong"], "apt": info["apt"],
            "area": latest["area_key"], "build_year": latest["build_year"],
            "latest_price": latest["price"], "latest_date": latest["date"].isoformat(), "latest_floor": latest["floor"],
            "low_floor": latest["floor"] <= 3,
            "base_price": round(base), "gap_pct": gap_pct, "trades_90d": len(recent),
            "jeonse_median": j_med, "jeonse_count": len(j),
            "jeonse_ratio": round(j_med / latest["price"] * 100, 1) if j_med else None,
            "gap_cash": latest["price"] - j_med if j_med else None,
            "new_trades": new_trades,
            "trades": trade_list,
        })

    # 좌표
    cache = resolve_coords({it["ck"]: complex_info[it["ck"]] for it in items})
    for it in items:
        g = cache.get(it["ck"])
        it["lat"], it["lng"], it["geo"] = (g["lat"], g["lng"], g["level"]) if g else (None, None, "none")

    items.sort(key=lambda x: x["gap_pct"])
    stamp = today.isoformat()

    # 실패가 너무 많으면 기존 데이터를 덮어쓰지 않는다
    total_calls = len(BUSAN_DISTRICTS) * len(months_trade) + len(TARGET_GU) * len(months_rent)
    if errors and len(errors) > total_calls * 0.3:
        save_json("status.json", {"updated_at": datetime.now(KST).isoformat(timespec="seconds"),
                                  "ok": False, "errors": errors[:30]})
        sys.exit(f"[중단] API 호출 {len(errors)}/{total_calls}건 실패 — 기존 데이터를 유지합니다. 첫 오류: {errors[0]}")

    # 스냅샷 누적
    history = load_json("history.json", {"districts": {}, "complexes": {}})
    for d in district_rows:
        s = [x for x in history["districts"].get(d["gu"], []) if x["date"] != stamp]
        s.append({"date": stamp, "ppy": d["recent_ppy"], "n": d["recent_count"], "chg": d["change_pct"]})
        history["districts"][d["gu"]] = s[-HISTORY_KEEP:]
    for it in items:
        s = [x for x in history["complexes"].get(it["id"], []) if x["date"] != stamp]
        s.append({"date": stamp, "latest": it["latest_price"], "base": it["base_price"],
                  "gap": it["gap_pct"], "jeonse": it["jeonse_median"]})
        history["complexes"][it["id"]] = s[-HISTORY_KEEP:]
    # 90일 넘게 갱신 없는 단지는 정리
    cutoff = (today - timedelta(days=HISTORY_KEEP)).isoformat()
    history["complexes"] = {k: v for k, v in history["complexes"].items() if v and v[-1]["date"] >= cutoff}

    meta = {"updated_at": stamp, "recent_from": recent_from.isoformat(), "prev_from": prev_from.isoformat(),
            "target_gu": TARGET_GU, "active_min_trades": ACTIVE_MIN_TRADES, "test_data": bool(FIXTURE_DIR)}
    save_json("districts.json", {**meta, "rows": district_rows})
    save_json("latest.json", {**meta, "items": items})
    save_json("history.json", history)
    save_json("status.json", {"updated_at": datetime.now(KST).isoformat(timespec="seconds"), "ok": True,
                              "trade_endpoint": (_trade_endpoint or "fixture").rsplit("/", 1)[-1],
                              "active_complexes": len(items), "errors": errors[:30]})
    print(f"[완료] {stamp} — 구·군 {len(district_rows)}개, 활발 단지·평형 {len(items)}개, 오류 {len(errors)}건")


if __name__ == "__main__":
    run()
