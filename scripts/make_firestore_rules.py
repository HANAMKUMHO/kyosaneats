"""Firestore 보안 규칙 만들기 — 현장 코드로 만든 공간(space) 하나만 열고 나머지는 전부 막는다.

사용: SITE_PASSCODE=현장코드 python scripts/make_firestore_rules.py > firestore.rules
     → Firebase 콘솔 › Firestore Database › 규칙 탭에 통째로 붙여넣고 '게시'
현장 코드를 바꾸면 이 규칙도 다시 만들어 붙여야 한다 (공간 값이 바뀜).
규칙 파일은 저장소에 올리지 않는다.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import load_config, passcode  # noqa: E402
from sources.staff_firebase import space_id  # noqa: E402

TEAMS = ["공사", "공무", "안전", "품질", "관리", "설계", "협력사", "기타"]
TAGS = ["#법카넉넉", "#주차편함", "#주차헬", "#50분컷", "#회식강추", "#양많음", "#혼밥가능", "#웨이팅있음", "#룸있음", "#재방문각",
        # 골프 (place_id g:…)
        "#혼자치기좋음", "#단체실좋음", "#기계최신", "#가격착함", "#늦게까지", "#그린좋음", "#예약쉬움", "#직원친절"]
VISIT = ["점심", "저녁", "회식", "혼밥", "혼자", "2차", "라운딩", "연습"]
FIX = ["폐업", "휴업", "이전", "가격변동", "영업시간", "주차", "기타"]
BANNED = ["씨발", "씨바", "ㅅㅂ", "ㅆㅂ", "병신", "ㅂㅅ", "개새", "좆", "존나", "지랄", "염병", "닥쳐", "꺼져", "미친놈", "미친년"]

TEMPLATE = r"""rules_version = '2';
// 교산이츠 직원 평가 — scripts/make_firestore_rules.py 로 생성. 아래 공간 밖은 읽기·쓰기 모두 막힘.
service cloud.firestore {
  match /databases/{database}/documents {
    function signedIn() { return request.auth != null; }
    // 글자 수 + 링크·전화번호·이메일·욕설 차단
    function okText(s, lo, hi) {
      return s is string && s.size() >= lo && s.size() <= hi
        && !s.matches('(?i).*(https?://|www\\.|[0-9]{2,4}-[0-9]{3,4}-[0-9]{4}|[a-z0-9._-]+@[a-z0-9-]+\\.).*')
        && !s.matches('.*(__BANNED__).*');
    }
    function okPlace(d) {
      return d.place_id is string && d.place_id.matches('[a-z]{1,2}:[A-Za-z0-9_-]{1,40}') && okText(d.place_name, 1, 40);
    }
    function okReview(d) {
      return d.keys().hasOnly(['place_id', 'place_name', 'uid', 'nickname', 'team', 'rating', 'tags', 'comment', 'visit_type', 'menu_eaten', 'spent_pp', 'updated_at'])
        && d.keys().hasAll(['place_id', 'place_name', 'uid', 'nickname', 'team', 'rating', 'comment', 'visit_type', 'updated_at'])
        && d.uid == request.auth.uid
        && okPlace(d)
        && okText(d.nickname, 2, 10)
        && d.team in __TEAMS__
        && d.rating is int && d.rating >= 1 && d.rating <= 5
        && okText(d.comment, 2, 60)
        && d.visit_type in __VISIT__
        && (!('tags' in d) || (d.tags is list && d.tags.size() <= 4 && d.tags.hasOnly(__TAGS__)))
        && (!('menu_eaten' in d) || okText(d.menu_eaten, 0, 20))
        && (!('spent_pp' in d) || d.spent_pp == null || (d.spent_pp is int && d.spent_pp >= 0 && d.spent_pp <= 500000))
        && d.updated_at == request.time;
    }
    function okFix(d) {
      return d.keys().hasOnly(['place_id', 'place_name', 'uid', 'type', 'detail', 'updated_at'])
        && d.keys().hasAll(['place_id', 'place_name', 'uid', 'type', 'updated_at'])
        && d.uid == request.auth.uid
        && okPlace(d)
        && d.type in __FIX__
        && (!('detail' in d) || okText(d.detail, 0, 100))
        && d.updated_at == request.time;
    }

    // 평가: 한 사람(기기)당 식당 하나에 1건 — 문서 이름 = 식당ID_사용자ID. 다시 쓰면 수정, 본인 것만 지움
    match /sites/__SPACE__/reviews/{rid} {
      allow read: if signedIn();
      allow create: if signedIn() && okReview(request.resource.data)
        && rid == request.resource.data.place_id + '_' + request.auth.uid;
      allow update: if signedIn() && resource.data.uid == request.auth.uid && okReview(request.resource.data)
        && request.resource.data.place_id == resource.data.place_id;
      allow delete: if signedIn() && resource.data.uid == request.auth.uid;
    }
    // 정보 정정 제보 (폐업·휴업·이전 등) — 쓰기만, 수정·삭제는 관리자(콘솔)만
    match /sites/__SPACE__/fixes/{fid} {
      allow read: if signedIn();
      allow create: if signedIn() && okFix(request.resource.data);
    }
  }
}
"""


def rules(space: str) -> str:
    lst = lambda xs: "[" + ", ".join(f"'{x}'" for x in xs) + "]"
    return (TEMPLATE.replace("__SPACE__", space).replace("__TEAMS__", lst(TEAMS)).replace("__VISIT__", lst(VISIT))
            .replace("__TAGS__", lst(TAGS)).replace("__FIX__", lst(FIX)).replace("__BANNED__", "|".join(BANNED)))


if __name__ == "__main__":
    cfg = load_config()
    print(rules(space_id(passcode(), cfg["encryption"]["pbkdf2_iterations"])), end="")
