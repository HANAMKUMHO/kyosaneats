# 직원 평가 — Firebase 세팅 (무료)

직원은 앱 식당 화면에서 바로 별점·한 줄 평을 남깁니다. 평가는 Firebase(구글 무료 데이터베이스)에 저장되고,
정기 실행 때 점수·등급·신뢰도에 반영됩니다(평가 1건 = 웹 출처 3건, 신뢰도 +2점).
Secret 추가 없음 — 현장 코드(SITE_PASSCODE)로 저장 공간 이름을 만들어, 코드를 아는 사람만 읽고 씁니다.

## 1. Firebase 콘솔 (PC 크롬, 개인 Gmail)
1. console.firebase.google.com → 프로젝트 만들기 → 이름 `bab-guide` → Gemini·애널리틱스 끄기 → 만들기
2. 빌드 → Authentication → 시작하기 → 로그인 방법 → **익명** → 사용 설정 → 저장
3. 빌드 → Firestore Database → 데이터베이스 만들기 → 위치 **asia-northeast3 (서울)** → **프로덕션 모드** → 만들기
4. Firestore Database → **규칙** 탭 → 내용 전체 지우고 `firestore.rules` 붙여넣기 → **게시**
   - 규칙 파일은 `SITE_PASSCODE=현장코드 python scripts/make_firestore_rules.py > firestore.rules` 로 만든다
   - 저장소에는 올리지 않는다
5. 프로젝트 설정(톱니) → 내 앱 → 웹 `</>` → 닉네임 `bab` → 앱 등록 → `firebaseConfig` 의 `apiKey`, `projectId` 확인

"Blaze 요금제로 업그레이드" 안내는 무시. 무료(Spark) 요금제는 한도를 넘으면 멈출 뿐 요금이 나가지 않습니다.

## 2. 저장소
`config/site.yml` 맨 아래
```yaml
staff_firebase:
  api_key: "AIza…"        # firebaseConfig.apiKey (공개돼도 되는 값)
  project_id: "bab-guide-…"
```
올린 뒤 Actions → update-guide → Run workflow (mode: free). 끝나면 앱 식당 상세에 '직원 평가' 칸이 생깁니다.

## 3. 운영
| 할 일 | 방법 |
|---|---|
| 나쁜 글 지우기 | 콘솔 → Firestore Database → 데이터 → `sites` → (긴 영문 문서) → `reviews` → 해당 문서 ⋮ → 문서 삭제 |
| 정정 제보 보기 | 같은 위치의 `fixes` (폐업·휴업·이전·영업시간 등) |
| 현장 코드 변경 | Secret `SITE_PASSCODE` 변경 → 규칙 다시 만들어 붙여넣기 → Actions 실행 (기존 평가는 이전 공간에 남음) |

## 4. 지켜지는 것 (규칙으로 서버에서 강제)
- 현장 코드로 만든 공간 밖은 읽기·쓰기 불가, 목록 조회 불가
- 한 사람(기기)당 식당 하나에 1건, 다시 쓰면 수정 — 본인 글만 수정·삭제
- 별점 1~5, 한 줄 평 2~60자, 닉네임 2~10자, 정해진 소속·태그만
- 링크·전화번호·이메일·욕설 차단, 작성 시각 위조 불가, 정해진 칸 외 추가 불가
- 실명·기기 정보 저장 없음 (익명 로그인 무작위 ID만)

## 5. 무료 한도 (Spark)
쓰기 하루 2만 건, 읽기 하루 5만 건. 앱은 평가 목록을 10분간 폰에 저장해 다시 읽지 않으므로 현장 규모로는 여유가 큽니다.
