# 교산 A-3 밥슐랭 — 설계서 v1.2

> 무서버·무과금 현장 맛집 가이드 & 임직원 리뷰 플랫폼
> 구성: GitHub Pages(화면) + GitHub Actions(월 1회 자동 갱신) + Google Sheets·Apps Script(직원 리뷰 백엔드)

---

## 0. 확정 사항 요약

| 구분 | 확정 내용 |
|---|---|
| 접근 통제 | 첫 화면 **현장 코드 입력** 후 진입. 식당 데이터는 현장 코드로 **암호화**해 배포(코드 없이는 JSON을 열어도 해독 불가). Apps Script도 같은 코드로 조회·작성 인증 |
| 식당 목록·위치 | **공공데이터포털 '행정안전부_식품_일반음식점 조회서비스'** — 하남시 영업 중 일반음식점, 좌표 EPSG:5174 → 위경도 변환. 저장·가공 가능 (카카오 로컬 API는 결과 저장 금지 정책이라 v1.2에서 제외, 화면의 '카카오맵' 버튼은 검색 바로가기 링크만) |
| 거주지 기준 역 | `home_station`(미사역). 기동성 = max(현장 차량 점수, 미사역 도보 점수) + 회전, 도보 15분 이내면 주차 점수 하한 9. 화면에 미사역 도보 필터·정렬 |
| 1차판·기본값 | `config/curated.yml` 직접 조사 193곳(2026.12, 후기 2건 이상·메뉴 가격 확인된 곳만 채택). `--curated` 실행 시 API 없이 사이트 데이터 생성. 정기 실행에서는 공공데이터와 이름·거리(1.5km)로 짝지어 id 고정, 메뉴는 seed 로 우선 반영, 웹 근거 2건 미만인 달은 조사 평가로 대체 |
| 리뷰·가격 수집 | **Tavily Search API** 본문 → LLM이 가격·주차·장단점·광고 여부 추출. Zone 2·3 인기도는 Tavily 탐색 검색(12회)에 이름이 나온 횟수 |
| 원문 저장 | **원문 리뷰·본문 저장 금지.** 수집 본문은 배치 실행 중 메모리에서만 사용, JSON에는 LLM이 요약한 사실·점수·키워드만 저장 |
| 근거 우선순위 | ① 현장 임직원 실측 리뷰·가격 정정 > ② 수기 시드 가격(`config/seed_menu.csv`) > ③ Tavily 추출 최신 블로그·커뮤니티 본문 > ④ 근거 부족 시 **'미개척 로컬' 배지** 유지(탈락·숨김 아님) |
| Google Places | 평점·리뷰 미사용(약관). place_id 링크만 선택 사용 |
| Naver 블로그 API | 미사용(요약 2줄 한계). 필요 시 보조 플러그인으로 추가 가능 |
| 직원 리뷰 백엔드 | **보류 (v1.1)** — 1차 오픈은 웹 근거만으로 운영. `gas/` 코드와 수집 연결 자리(`sources/staff_sheet.py`)는 보관, 나중에 Secrets 2개 + 설정 1줄로 활성화 |
| TPO 모드 | 4개 — 혼밥 · 점심 스피드(50분) · 저녁 1인 · 팀 회식/술자리 (외빈 모드 삭제) |
| 디자인 | 아테라 디자인 규칙 + 공식 로고(SVG). 로고·현장명은 코드 입력 후 화면에만 표시, 입력 전 첫 화면은 중립 표기 |

**현장 코드 규칙**: 영문·숫자·하이픈 4~20자, 대소문자·하이픈·공백 무시(시트 인증·데이터 암호화·화면 입력 모두 동일 규칙). 코드 값은 저장소 어디에도 기록하지 않고 시트 설정과 GitHub Secret `SITE_PASSCODE`에만 보관.

**현장 코드 보안 수준 안내**
4자리 숫자는 지나가는 사람·검색엔진 차단용. 암호화 파일을 내려받은 사람이 1만 개 조합을 대입하면 수 초 내 해독 가능 → **6자리 이상 권장**, 분기 1회 변경 권장.

---

## 1. 전체 구조

```
 ┌──────────────── 월 1일 04:00 KST (GitHub Actions) ─────────────────┐
 │ collect_apis.py                                                      │
 │  ├─ sources/public_data.py  : 하남시 일반음식점 목록·좌표·영업상태    │
 │  ├─ sources/tavily.py       : 식당별 1회 검색(본문 포함) → 메모리     │
 │  ├─ Tavily 탐색 검색        : Zone 2·3 인기도 (이름 언급 횟수)        │
 │  └─ sources/staff_sheet.py  : Apps Script export (보류 — 기본 꺼짐)   │
 │         ↓ 본문은 키워드 문단만 잘라 LLM 입력 패킷으로 (디스크 미저장) │
 │ screen_with_llm.py                                                   │
 │  ├─ ① 규칙 점수(코드)  : 거리·주차·예산·직원 평점                   │
 │  ├─ ② LLM 추출·판정    : 가격·주차·장단점·광고 판정·인사이더 팁      │
 │  │     └ 입력 해시 동일 시 캐시 재사용 (토큰 0)                       │
 │  ├─ ③ 가중 합산        : 직원 근거 3 : 외부 근거 1                    │
 │  ├─ ④ 스키마 검증      : 통과 시에만 저장                             │
 │  └─ ⑤ 암호화           : 현장 코드 기반 AES-GCM → *.enc.json          │
 │ git commit & push → GitHub Pages 자동 반영                            │
 └──────────────────────────────────────────────────────────────────────┘

 ┌──────────────── 상시 (직원 휴대폰 / PC) ───────────────────────────┐
 │ index.html — 현장 코드 입력 → 브라우저에서 복호화 → 필터·계산기·룰렛 │
 │   └─ (보류) Apps Script 웹앱 ↔ Google Sheets — 직원 리뷰 조회·작성     │
 │        GET  : 직원 리뷰 조회·요약 (10분 캐시)                         │
 │        POST : 리뷰·가격·신규 제보·정정 등록 / 본인 글 삭제            │
 └──────────────────────────────────────────────────────────────────────┘
```

**설계 원칙**
1. 코드로 계산 가능한 점수는 코드로, 글을 읽어야 아는 것만 LLM으로 — 재현성, 토큰 절감, 근거 설명 가능.
2. LLM 출력의 팁·경고·가격은 근거 번호(어느 글·어느 리뷰)를 함께 출력, 근거 없는 항목은 코드에서 폐기.
3. 근거 부족 식당은 별점 미부여, '미개척 로컬' 배지로 표시 — 잘못된 ★보다 빈칸.
4. Apps Script가 멈춰도 가이드 조회·필터·계산기는 정상 동작(리뷰 영역만 비활성).

---

## 2. 저장소 폴더 트리

```
kyosan-eats/                       ← 저장소명은 중립 이름
├── index.html                     # 단일 파일 웹앱 (4단계)
├── manifest.webmanifest · sw.js   # 홈 화면 설치·오프라인 (4단계)
├── robots.txt                     # 검색엔진 차단 (4단계)
├── assets/
│   └── artera-logo-*.svg · artera-symbol-*.svg   # 공식 로고 네이비·흰색 (코드 입력 후 표시)
├── data/
│   ├── restaurants.enc.json       # 화면용 식당 데이터 (암호화, 자동 생성)
│   ├── changes.enc.json           # 이달의 변화 (암호화, 자동 생성)
│   ├── state.enc.json             # 전월 스냅샷·점수 이력·LLM 캐시 (암호화, 자동 생성)
│   ├── public_meta.json           # 갱신 시각·건수 (평문, 민감정보 없음)
│   ├── restaurants.example.json   # 스키마 예시 (가상 식당)
│   └── raw/                       # 실행 중 임시 폴더 — 저장소 미반영, 실행 종료 시 삭제
├── config/
│   ├── site.yml                   # 공개 설정 (권역·가중치·수집 한도)
│   ├── seed_menu.csv              # 수기 메뉴 가격 (선택)
│   └── overrides.yml              # 수동 제외·포함·정보 고정
├── scripts/
│   ├── collect_apis.py            # [수집] 공공데이터 목록 → 대상 선정 → 근거 발췌
│   ├── screen_with_llm.py         # [채점] LLM 판정(배치·캐시) → 검증 → 합산 → 암호화
│   ├── budget.py · scoring.py     # 예산 엔진 · 규칙 점수
│   ├── common.py · crypto_util.py · state.py · mock_data.py
│   ├── sources/                   # public_data · tavily · evidence · staff_sheet
│   ├── prompts/screen_v1.md       # 채점 지침
│   ├── schema/restaurants.schema.json
│   └── requirements.txt
├── gas/                           # 직원 리뷰 백엔드 (보류, 코드 보관)
├── .github/workflows/update-guide.yml
├── docs/ARCHITECTURE.md · RUN_GUIDE.md
└── README.md
```

---

## 3. GitHub Secrets

| 이름 | 용도 | 필수 |
|---|---|---|
| `DATA_GO_KR_KEY` | 공공데이터 일반음식점 조회 (Decoding 인증키) | 필수 |
| `TAVILY_API_KEY` | 본문 검색 (월 1,000크레딧 무료) | 필수 |
| `ANTHROPIC_API_KEY` | 월 1회 LLM 추출·채점 | 필수 |
| `SITE_PASSCODE` | 현장 코드 (데이터 암호화 키 원천) | 필수 |
| `SITE_PRIVATE_YML` | 현장명·주소·식대 기준 등 비공개 설정 (site.yml 덮어씀) | 필수 |
| `GAS_URL` · `GAS_EXPORT_TOKEN` | 직원 리뷰 백엔드 | 보류 |
| `GOOGLE_PLACES_KEY` | place_id 링크 | 선택 |

현장 코드 변경: `SITE_PASSCODE` 수정 → 워크플로 수동 실행(데이터 재암호화). 이전 달 비교 기준은 초기화됨. (직원 리뷰 백엔드 활성화 후에는 시트 메뉴 '현장 코드 변경'도 함께)

---

## 4. 설정

- 공개 설정: `config/site.yml` — 권역(5·12·20분), 수집 반경 7km, 선정 상한 220곳, Tavily 검색어·발췌 길이, 근거 기준(광고 제외 2건 이상 시 별점), 모델 등
- 비공개 설정: GitHub Secret `SITE_PRIVATE_YML` — 같은 형식으로 적은 값이 공개 설정을 덮어씀

```yaml
# SITE_PRIVATE_YML 예시
anchor:
  label: "하남교산 A-3BL"
  address: "경기도 하남시 천현동 121"
budget:
  per_person: 13000
  team_cap: 100000
```

## 5. 데이터 스키마 `restaurants.json` (암호화 전 평문 구조)

전체 예시: `data/restaurants.example.json` (가상 식당 1건)

### 5-1. `restaurants[]` 주요 필드
| 필드 | 설명 · 출처 |
|---|---|
| `id` | `"p:3-04-12345"` 공공데이터 관리번호 기반 영구 키 |
| `name` · `category` · `address` · `geo` · `phone` | 공공데이터 (업태구분 → 대분류 변환) |
| `links` | `{kakao(카카오맵 검색 바로가기), google_place_id, naver_search}` |
| `access` | `{dist_m, drive_min, drive_src:"est|api|staff", zone}` |
| `parking` | `{type, peak:1-5, suv_ok, src:"staff|web|unknown"}` |
| `hours` | `{lunch_open, break_time, closed}` |
| `menu[]` | `{name, price, unit, serves, kind, updated, src:"staff|web|seed", conf}` — 직원 가격이 있으면 web 가격 무시 |
| `budget` | `solo_class`(13K_PERFECT·13K_COMBO·13K_OVER_MINOR·OVER·UNKNOWN), `solo_min`, `over_amount`, `combo`, `team4_normal` — 화면이 menu로 재계산 |
| `tpo` | `{solo, speed50, dinner_solo, team}` 0~100 |
| `score` | `{total, grade:3|2|1|0|null, confidence, parts{taste,speed,parking,value,hygiene}, adj[], hard_cut}` — 화면 표기: 3 S(최우수) · 2 A(우수) · 1 B(양호) · 0 C(보통) · null 미개척 |
| `taste_src` | `{base, bonus, why[], dc, rating, n, certs[], media[]}` — 맛 근거 지표(scripts/taste_signals.py, config/taste_signals.yml). 맛 점수 = base(후기 평가×0.85+2.5) + bonus(0~8) |
| `badges[]` | `BIB`(법카 가성비) · `SPEED50` · `TEAM100K` · `SOLO` · `STAFF_VERIFIED` · `UNEXPLORED`(미개척 로컬) · `NEW` |
| `facts` | LLM 요약 사실만 — `{pros:["국물 진함"], cons:["점심 웨이팅"], keywords:["순대국","수육"]}` (원문 문장 저장 금지, 15자 이내 요약 키워드) |
| `tips[]` | `{text, src:"staff|web", n}` — n = 근거 수, 화면에 함께 표시 |
| `flags[]` | `{code, label, since, src, n}` |
| `staff` | `{count, avg, last, top_tags}` |
| `signals` | `{web_sources, ad_ratio, last_seen, license:"영업|폐업|미확인", hygiene_grade}` |
| `status` | `active` · `unexplored` · `closed_suspected` · `hidden` |
| `trend` · `hash` | 전월 대비 변화 · LLM 캐시 키 |

### 5-2. 채점 분담표 (100점 + 가감점)
| 항목 | 배점 | 코드(규칙) | LLM(Tavily 본문) | 직원 데이터 (3배) |
|---|---|---|---|---|
| 맛·일관성 | 30 | — | 재방문 의사·반찬/국물·품질 하락 | 별점·한 줄 평 |
| 기동성·회전율 | 20 | 편도 10/7/4/0 | 서빙 속도 | `#50분컷`, 대기 실측 |
| 주차·현장 친화 | 20 | 주차 유형·피크 | 주차 언급·작업복 분위기 | `#주차편함` `#주차헬` |
| 가성비·예산 | 20 | 메뉴 가격 → 13K·10만 적합도 | 가격 추출 | `#양많음`, 1인 실지출 |
| 위생·서비스 | 10 | 위생등급(공공데이터)·룸 | 청결·응대 | 한 줄 평 |
| 감점 -10 | — | 반복 횟수 집계 | 키워드 판정 | 외부 3건 / 직원 2건 |

- 즉시 탈락: 공공데이터 '폐업' 또는 직원 폐업 정정 2건 이상, 광고 판정 비율 70% 이상이면서 직원 리뷰 0건
- 광고 제외 근거 수 2 미만: `grade=null`, `UNEXPLORED` 배지 (`weights.min_evidence_for_grade`)

---

## 6. Google Sheets 설계

스프레드시트 1개, 탭 6개. 1행 영문 키(코드 고정), 머리글 메모에 한글 설명. 삭제 대신 `status` 열로 관리.

| 탭 | 열 |
|---|---|
| `reviews` | review_id · created_at · place_id · place_name · nickname · team · rating · tags · comment · visit_type · party · spent_pp · menu_eaten · wait_min · drive_min · author_hash · status |
| `prices` | price_id · created_at · place_id · place_name · menu_name · price · unit · serves · author_hash · status |
| `places_new` | req_id · created_at · name · kakao_url_or_address · reason · author_hash · status · applied_month |
| `corrections` | corr_id · created_at · place_id · place_name · type · detail · author_hash · status |
| `config` | key · value · 설명 (추가 금칙어, 1인 일일 작성 한도, 공지 문구) |
| `log` | ts · action · author_hash · result · detail |

- status 값: 공개 · 숨김 · 스팸 · 삭제 / 제보류: 접수 · 반영 · 반려
- 작성자 식별: 브라우저별 무작위 토큰의 **해시만** 저장(실명·기기 정보 없음) → 본인 글 삭제, 도배 제한, 동일인 중복 가중 방지
- 배치는 `export` 전용 토큰으로만 시트 읽기(시트 웹 게시 미사용)

---

## 7. 기능 목록

### TPO 모드
| 모드 | 조건 | 정렬 |
|---|---|---|
| 혼밥 | 1인 메뉴 · 혼밥 가능 | 가성비 → 거리 |
| 점심 스피드 | 편도 ≤7분 · 서빙 빠름 · 왕복+식사 ≤50분 | 총 소요시간 |
| 저녁 1인 | 저녁 영업 · 1인 메뉴 | 맛 |
| 팀 회식/술자리 | 단체석 · 4인 보통 음주 10만 원 내 조합 | 회식 적합도 |

### 핵심
- 1인 13,000원 컷오프 필터 (PERFECT · COMBO · OVER_MINOR 개인 부담금)
- 팀 회식 시뮬레이터 (3~6명 × 음주 강도 → 85,000~95,000원 조합, 주류 추가 시 초과 경고)
- 식당 상세: 점수 근거 보기, 인사이더 팁, 경고 플래그, 직원 리뷰 조회·작성

### 킬러 기능 5
1. **카톡 한 장 카드** — `오늘 점심 ○○ / 11:45 출발 / 1인 11,000원 / 주차 O / 팁` 문구 복사
2. **점심 룰렛** — 비·눈 / 한파 / 든든하게 / 면 땡길 때 / 만원의 행복 / 손님 접대 / 해장 / 50분 스피드, 최근 3회 결과·오늘 휴무 제외
3. **오늘의 추천** — 첫 화면 상단 3칸(오늘의 현장 점심 · 만원 이하 한끼 · 퇴근 후 미사역 회식), 날짜마다 바뀜
4. **테마** — 겨울 국물 / 솥밥 나오는 집 / 만원 이하 / 손님 접대 / 오늘 영업, 카드에 '오늘 휴무' 표시
5. **회식 평가** — 점심 등급과 별도. `팀 회식`·`전체 회식` 탭에서 회식 등급으로 정렬·표시
   - 100점 = 맛 25 · 회식 메뉴 15 · 예산 20 · 자리 20 · 위치(미사역 도보 우선) 15 · 분위기·서비스 5, S·A·B 기준은 점심과 같음
   - 인원·1인 예산은 `config/site.yml`의 `party.team`·`party.all` (팀 기본 4명·총 10만 원선, 전체 기본 25명·상한 없음 — 1인 4만 원 눈치선, 1인 1.5인분 + 주류. 인원은 화면에서 입력)
   - 전체 회식은 단체석 + 홀(넓은 매장·대형·테이블 수 등) 언급이 둘 다 있어야 후보, 식사 위주 메뉴(국밥·분식 등)는 회식 탭에서 뺌
6. **콘텐츠 허브**(상단 '콘텐츠' 버튼) — 모두 서버 없이 화면에서 계산
   - 주간 플래너: 월~금 점심 5곳 자동 편성(현장 10분·B등급 이상·식대 내·메뉴 안 겹치게·휴무 피함), 주마다 바뀜, 카톡 문구 복사
   - 단톡 투표: 오늘 후보 3곳 + 번호 투표 문구 복사
   - 메뉴 시세표: 김치찌개·짬뽕·칼국수 등 12개 메뉴의 평균가·최고가·가장 싼 집 (등록 메뉴판 기준)
   - 분야별 TOP3: 국밥·해장 / 백반·정식 / 면 / 중식 / 찌개·전골 / 고기 / 일식·회
   - 점심 월드컵: 근처 8곳 토너먼트
   - 도장판: '방문 체크' 기준 칭호 8종·S·A 정복률·안 가본 S·A 집 (이 기기에만 저장)
   - 스마트 점심(기본 탭, 상단 '스마트' 버튼): 현장 안전·보건 경영방침 액자 + 스(룰렛)·마(가성비)·트(안 가본 A등급) 오늘의 추천
7. **이스터에그 '스마트'** — 검색창 '스마트'·로고 5번 탭·키보드 s-m-a-r-t·하단 문구 탭 → 경영방침 액자 + 히든 칭호 '스마트 안전왕' 해금,
   입장 화면에 '스마트' 입력 시 응원 문구, 룰렛 결과에 가끔 스·마·트 안전 한마디, 방문 체크 시 "마지막 한 걸음까지 확인!"
8. **점심 플래너 범위** — 현장 직선 1.25km(백년곰탕·검단산 입구 거리선) 안, 식대 내(1인 13,000원 이하 또는 정산 시 식대 내)만. 이번 달(남은 평일·공휴일 제외)/이번 주 전환
9. **회식 인원 입력** — 팀·전체 회식 탭 상단에 예상 인원 입력 → 1인 금액·예산 점수·등급을 화면에서 바로 다시 계산 (팀: 총 10만 원 ÷ 인원, 전체: 1인 4만 원 눈치선)
3. **법카 정산 계산기** — 단품 각자 vs 2인분+사이드 공유 조합 전수 비교, 절감액 표시
4. **원클릭 정정** — `가격 올랐어요` `문 닫았어요` `주차 바뀌었어요` → 다음 배치 자동 반영
5. **이달의 변화 리포트** — 신규·상승·하락·폐업 의심 띠

부가: 내 도장판(방문 체크) · 신규 맛집 제보 · 홈 화면 설치·오프라인

---

## 8. 비용·한도

| 항목 | 월 사용량 | 한도·비용 |
|---|---|---|
| 공공데이터 | 하남시 목록 수십 페이지 | 무료 (개발계정 일 1만 건) |
| Tavily | 식당 수 × 1회 (≤220) + 재시도 | 1,000크레딧 무료 내 |
| Anthropic API | 변경 식당만, 본문 2,500자×최대 4개 잘라 입력 | 소형 모델 + Batch 할인 → 소액 |
| 공공데이터 | 수십~수백 건 | 무료 |
| Apps Script · GitHub Actions · Pages | — | 무료 |

---

## 9. 단계별 산출물
- 1단계: 본 문서 + `data/restaurants.example.json` ✔
- 2단계: `gas/Code.gs` · `gas/appsscript.json` · `gas/SETUP.md` ✔ (운영 보류)
- 3단계: `scripts/` 전체 · `update-guide.yml` · `docs/RUN_GUIDE.md` ✔
- 4단계: `index.html` + PWA + 내장 가상 샘플 데이터(실존 업소·실제 후기 아님 명시) ✔
