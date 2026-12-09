# 부산 아파트 실거래 괴리율 · 변동 추적 대시보드

국토교통부 실거래가 공공데이터만으로 부산 아파트 시장을 추적하는 정적 대시보드입니다.
GitHub Actions가 주 3회(월·수·금 오전 6시) 자동으로 수집하고, GitHub Pages로 배포됩니다. PC를 켜 둘 필요가 없습니다.

## 무엇을 보여주나

| 항목 | 내용 |
|---|---|
| 구·군 시세 | 부산 16개 구·군 평당 중위가, 최근 90일 vs 직전 90일 변화율, 거래량, 수집 회차별 추이 |
| 단지 지도 | 핵심 5개 구(해운대·수영·동래·연제·부산진)에서 최근 90일 거래 3건 이상인 단지·평형 |
| 괴리율 | (최신 실거래가 − 같은 단지·평형 최근 90일 다른 거래 중위가) ÷ 그 중위가 × 100 |
| 예산 필터 | 실거주: 현금 ÷ (1 − LTV) 이하 / 갭투자: 매매 − 전세 중위 ≤ 현금 |
| 변동 추적 | 수집할 때마다 `data/history.json`에 스냅샷 누적(최대 90회), 직전 수집 이후 새로 공개된 거래 표시 |

직거래와 계약 해제 거래는 제외합니다. 저층(1~3층) 거래는 표시만 하고 제외하지는 않습니다.

## 설정 (최초 1회)

1. 공공데이터포털에서 **국토교통부_아파트 매매 실거래가 자료**(기본 또는 상세)와 **국토교통부_아파트 전월세 실거래가 자료** 활용신청
2. 저장소 **Settings → Secrets and variables → Actions → New repository secret**
   - `DATA_GO_KR_API_KEY`: 공공데이터포털 인증키 (Decoding 키 권장, Encoding 키도 동작)
   - `KAKAO_REST_KEY` (선택): 카카오 로컬 REST 키. 넣으면 단지 위치가 더 정확해집니다. 없으면 OpenStreetMap으로 찾고, 못 찾으면 법정동 중심 근처에 표시합니다.
3. **Actions → 실거래가 수집 → Run workflow**로 첫 수집 실행

## 구조

```
scripts/collect.py          수집 → 지표 계산 → 스냅샷 누적 (data/*.json)
index.html                  대시보드 (Leaflet + OpenStreetMap + Chart.js, 키 불필요)
data/                       수집 결과 (Actions가 자동 커밋)
.github/workflows/update.yml  주 3회 자동 실행
tests/make_fixtures.py      API 없이 검증하기 위한 가짜 응답 생성기
```

로컬 실행: `pip install -r requirements.txt` 후 `DATA_GO_KR_API_KEY=... python scripts/collect.py`, 그리고 `python -m http.server 8000`.

## 한계

- 실거래는 계약 후 30일 안에 신고되므로 최근 2~4주 데이터는 계속 채워집니다.
- 호가(매물) 데이터는 공식 API가 없어 쓰지 않습니다. 괴리율은 "최근 시세 대비 최신 거래가 싸게/비싸게 됐는가"를 뜻합니다.
- 예산 필터는 단순 계산이며 대출 규제·DSR·세금·중개보수를 반영하지 않습니다. 투자 판단의 단독 근거로 쓰지 마세요.
