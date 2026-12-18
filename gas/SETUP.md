# 직원 리뷰 백엔드 5분 세팅 가이드

구글 시트 1개 + Apps Script 1개로 직원 리뷰·가격 제보·신규 맛집 제보·정정 접수를 운영합니다. 서버·비용 없음.

---

## 준비물
- 구글 계정 1개 (관리자 본인)
  - 회사 Google Workspace 계정은 웹앱 액세스 옵션에 **'모든 사용자'가 없을 수 있음** → 이 경우 개인 Gmail 사용 또는 IT 담당 확인
- 정해 둔 **현장 코드** (영문·숫자·하이픈 4~20자, 6자 이상 권장) — 앱 첫 화면 입력값과 같은 값
  - **대소문자·하이픈·공백은 구분하지 않음** (`ab-12cd` = `AB12CD`) → 휴대폰 입력 실수 방지
- 이 폴더의 `Code.gs`, `appsscript.json`

---

## 1. 시트 만들기 (1분)
1. [sheets.new](https://sheets.new) 접속 → 새 스프레드시트
2. 왼쪽 위 제목을 `교산이츠 리뷰 DB`로 변경
3. 상단 메뉴 **확장 프로그램 → Apps Script** 클릭 → 새 탭에 편집기 열림

## 2. 코드 붙여넣기 (1분)
1. 편집기 왼쪽 `Code.gs` 선택 → 기존 내용 전체 삭제 → 이 폴더의 `Code.gs` 전체 붙여넣기
2. 왼쪽 톱니바퀴 **프로젝트 설정** → **"편집기에서 'appsscript.json' 매니페스트 파일 표시"** 체크
3. 편집기로 돌아와 `appsscript.json` 선택 → 내용 전체를 이 폴더의 `appsscript.json`으로 교체
4. **Ctrl + S** 저장 (프로젝트 이름은 `교산이츠 백엔드`로 지정)

## 3. 초기 설정 (1분)
1. 시트 탭으로 돌아가 **새로고침(F5)** → 10초 정도 뒤 상단에 **`교산이츠 관리`** 메뉴 표시
2. **교산이츠 관리 → ① 초기 설정**
3. 권한 승인 창
   - 계정 선택 → "Google에서 확인하지 않은 앱" 화면 → **고급** → **교산이츠 백엔드(으)로 이동(안전하지 않음)** → **허용**
   - 본인이 만든 스크립트라 구글 검수를 거치지 않아 표시되는 정상 절차
4. 승인 후 다시 **① 초기 설정** 실행
5. **현장 코드** 입력 → 확인
6. **배치용 토큰**이 한 번만 표시됨 → 전체 복사해 메모장에 임시 보관 (GitHub 등록 후 메모 삭제)
7. 시트 하단에 탭 6개 생성 확인: `reviews` `prices` `places_new` `corrections` `config` `log`

## 4. 웹앱 배포 (1분)
1. Apps Script 편집기 오른쪽 위 **배포 → 새 배포**
2. **유형 선택(톱니) → 웹 앱**
3. 설정
   | 항목 | 값 |
   |---|---|
   | 설명 | `v1` |
   | 다음 사용자 인증 정보로 실행 | **나** |
   | 액세스 권한이 있는 사용자 | **모든 사용자** |
4. **배포** → **웹 앱 URL** 복사 (`https://script.google.com/macros/s/…/exec`)

## 5. 동작 확인 (1분)
브라우저 주소창에 붙여넣기:

| 주소 | 정상 결과 |
|---|---|
| `웹앱URL?action=ping` | `{"ok":true,"version":"1.0.0",…}` |
| `웹앱URL?action=verify&code=현장코드` | `{"ok":true}` |
| `웹앱URL?action=verify&code=0000` | `{"ok":false,"error":"CODE",…}` |

시트에서 **교산이츠 관리 → 자가 점검** → 전 항목 ✔ 확인.

---

## 6. 값 전달 (다음 단계에서 사용)

| 값 | 사용처 |
|---|---|
| 웹앱 URL | GitHub Secret `GAS_URL` |
| 배치용 토큰 | GitHub Secret `GAS_EXPORT_TOKEN` |
| 현장 코드 | GitHub Secret `SITE_PASSCODE` (시트에 입력한 값과 반드시 같아야 함) |

GitHub Secret 등록 위치: 저장소 → **Settings → Secrets and variables → Actions → New repository secret**

등록 후 **Actions → update-guide → Run workflow (mode: free)** 를 한 번 실행하면 끝입니다.
- 웹앱 URL 은 암호화된 가이드 데이터 안에 실려 앱으로 전달됩니다 (`index.html` 수정 필요 없음, 현장 코드를 아는 사람만 주소를 봄)
- `config/site.yml` 의 `sources.staff_sheet: true` 는 이미 켜져 있음 (Secret 이 없으면 자동으로 건너뜀)
- 앱 식당 상세에 **직원 평가** 칸이 생기고, 평가는 바로 화면에 보입니다
- 점수·등급·신뢰도 반영은 다음 Actions 실행 때 (직원 평가 1건 = 웹 출처 3건, 신뢰도 +2점)

---

## 7. 운영

### 리뷰 숨기기
- `reviews` 탭 `status` 열 드롭다운에서 **숨김** 또는 **스팸** 선택
- 여러 행: 행 선택 후 **교산이츠 관리 → 선택한 행 숨김**
- 앱 반영: 최대 10분. 즉시 반영은 **교산이츠 관리 → 앱 화면 즉시 갱신**

### 설정 바꾸기 (`config` 탭)
| key | 기본값 | 내용 |
|---|---|---|
| `extra_banned` | (빈칸) | 추가 금칙어, 쉼표 구분 |
| `daily_limit` | 8 | 1인 하루 작성 한도 |
| `review_dup_hours` | 20 | 같은 식당 재작성 제한 시간 |
| `notice` | (빈칸) | 앱 상단 공지 문구 |

### 현장 코드 변경 (분기 1회 권장)
1. 시트: **교산이츠 관리 → 현장 코드 변경**
2. GitHub: Secret `SITE_PASSCODE` 같은 값으로 수정
3. GitHub: Actions → `update-guide` → **Run workflow** (데이터 재암호화)
4. 직원 공지: 새 코드

### 코드 수정 후 재배포 — URL 유지 방법
- **배포 → 배포 관리 → 연필(수정) → 버전: 새 버전 → 배포**
- **'새 배포'를 누르면 URL이 바뀜** → 앱·Secrets 모두 수정해야 하므로 주의

### 시트 공유 금지
- 시트 편집 권한 = 리뷰 원본·작성자 해시 열람 권한. 관리자 외 공유 금지.

---

## 8. 기본 방어 기능
| 항목 | 내용 |
|---|---|
| 현장 코드 | 조회·작성 모두 코드 필요. 10분간 오류 60회 초과 시 10분 잠금 |
| 도배 방지 | 1인 1분 3회, 하루 8건, 같은 식당 리뷰 20시간 1회, 전체 1분 40건 |
| 봇 차단 | 화면에 보이지 않는 입력칸(허니팟)이 채워진 요청은 저장하지 않음 |
| 금칙어 | 기본 욕설 목록 + `config` 추가분 |
| 링크·연락처 | URL·전화번호·이메일 포함 시 거부 (신규 제보의 지도 링크만 허용) |
| 시트 수식 주입 | `=`, `+`, `-`, `@` 로 시작하는 입력은 문자로 저장 |
| 작성자 정보 | 실명·기기정보 미수집. 브라우저 무작위 값의 해시만 저장 (본인 글 삭제용) |
| 배치 내보내기 | 별도 토큰 인증, 숨김·스팸·삭제 제외 |

---

## 9. 문제 해결

| 증상 | 원인 · 조치 |
|---|---|
| `교산이츠 관리` 메뉴가 안 보임 | 시트 새로고침 후 10~20초 대기. 그래도 없으면 편집기에서 `onOpen` 선택 → 실행 |
| `NO_SHEET` 오류 | ① 초기 설정 미실행 → 실행 |
| `CODE` 오류 | 현장 코드 불일치 (대소문자·하이픈·공백은 무시됨). 코드 재설정 후 재시도 |
| `LOCKED` | 코드 오류 다수 발생 → 10분 후 자동 해제 |
| `AUTH` (배치) | 배치용 토큰 불일치 → 토큰 재발급 후 Secret 수정 |
| 브라우저에서 CORS 오류 | POST 요청 헤더가 `Content-Type: text/plain;charset=utf-8` 인지 확인 (`application/json` 사용 시 차단됨) |
| 접속 시 구글 로그인 화면 | 웹앱 액세스가 '모든 사용자'가 아님 → 배포 관리에서 수정 |
| 수정한 코드가 반영 안 됨 | '새 버전'으로 재배포 필요 (7번 항목) |

---

## 10. 브라우저 연동 방식 (`index.html` 에 내장됨 — 참고용)

```js
const GAS_URL = 'https://script.google.com/macros/s/…/exec';

// 조회
const r = await fetch(`${GAS_URL}?action=reviews&code=${code}&place_id=k:12345678`).then(r => r.json());

// 작성 — Content-Type을 text/plain으로 보내야 사전 요청(CORS preflight) 없이 전송됨
const res = await fetch(GAS_URL, {
  method: 'POST',
  headers: { 'Content-Type': 'text/plain;charset=utf-8' },
  body: JSON.stringify({
    action: 'review', code, author: localAuthorToken, hp: '',
    place_id: 'k:12345678', place_name: '식당명',
    nickname: '현장막내', team: '공사', rating: 5,
    tags: ['#50분컷', '#주차편함'], comment: '김치가 본체', visit_type: '점심'
  })
}).then(r => r.json());
// res.ok === false 이면 res.msg에 한글 안내 문구
```

### 응답 오류 코드
| 코드 | 화면 안내 |
|---|---|
| `CODE` | 현장 코드가 맞지 않습니다 |
| `DUP` | 이 식당에는 오늘 이미 리뷰를 남겼습니다 |
| `RATE_MIN` / `RATE_DAY` | 작성 속도·일일 한도 초과 |
| `BAD_WORD` / `NO_LINK` | 금칙어 / 링크·연락처 포함 |
| `NICK` `TEAM` `RATING` `COMMENT` `VISIT` `PRICE` `UNIT` `NAME` `WHERE` `TYPE` | 입력값 확인 |
| `NOT_OWNER` | 본인 글만 삭제 가능 |
| `BUSY` / `SERVER` | 잠시 후 재시도 |
