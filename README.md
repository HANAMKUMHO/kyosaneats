# 교산 A-3 밥슐랭

현장 맛집 가이드 (무서버 · 운영 중 무과금)

| 단계 | 내용 | 상태 |
|---|---|---|
| 1 | 설계서 `docs/ARCHITECTURE.md`, 스키마 예시 `data/restaurants.example.json` | 완료 |
| 2 | 직원 리뷰 백엔드 `gas/` (Apps Script) | 완료 · 운영 보류 |
| 3 | 자동 수집·채점 `scripts/`, 워크플로 `.github/workflows/update-guide.yml`, 실행 가이드 `docs/RUN_GUIDE.md` | 완료 |
| 4 | 웹앱 `index.html` · 홈 화면 설치(`manifest.webmanifest`·`sw.js`) · 내장 샘플 데이터 | 완료 |
| 1차판 | 직접 조사 204곳(후기 2건 이상·메뉴 가격 확인된 곳만 채택) `config/curated.yml` → 암호화 데이터 `data/` 포함 (S 4 · A 68 · B 85 · C 47, S는 86점 이상 + 맛 근거 필요. 주차 확인 168곳), 미사역 기준 보기 | 완료 |
| FUN 골프 | 미사역 스크린골프 15곳·연습장 1곳·가까운 골프장 3곳 `config/golf.yml` (평점·게시가 2026.12), 점수·등급 추천순, 골프 뒤 식사 자동 추천, 회식 2차 출발 식당 기준 정렬 | 완료 |

시작하기: `docs/RUN_GUIDE.md`
