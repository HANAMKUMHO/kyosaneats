"""모의 실행(--mock)용 가상 데이터.

전부 지어낸 식당·지어낸 근거이며 실존 업소·실제 후기가 아님.
API 키 없이 수집→채점→암호화→화면까지 전 과정을 시험하고, 4단계 화면 샘플로 쓰기 위한 것.
"""
from __future__ import annotations

import math

M = lambda n, p, u="1인", s=1, k="main": {"name": n, "price": p, "unit": u, "serves": s, "kind": k}
SOJU = M("소주", 5000, "병", 1, "alcohol")

# (이름, 카테고리, 거리km, 방위각, 메뉴, 주차, 근거수, 광고비율, 정답 평가)
PLACES = [
    ("천현 순대국(샘플)", "음식점 > 한식 > 해장국", 0.5, 40,
     [M("순대국", 10000), M("특순대국", 12000), M("모둠수육", 28000, "중", 2, "side"), SOJU],
     "전용무료", 6, 0.17,
     dict(t=(14, 9, 5), sv=9, hy=8, ww=8, grp=True, room=False, hours=("10:30", "15:00-16:30", "일"),
          pros=["국물 진함", "회전 빠름"], cons=["12시 이후 웨이팅"], kw=["순대국", "수육", "깍두기"],
          tips=[("11:50 전 도착 시 웨이팅 없음", 3), ("깍두기 리필 자유", 2)], flags=[])),
    ("교산 기사식당(샘플)", "음식점 > 한식", 0.8, 200,
     [M("백반", 9000), M("제육볶음", 10000), M("김치찌개", 9000)],
     "전용무료", 1, 0.0,
     dict(t=(10, 7, 5), sv=9, hy=6, ww=8, grp=True, room=False, hours=("06:30", None, "일"),
          pros=["넓은 주차장"], cons=[], kw=["백반", "제육"], tips=[("SUV·트럭 주차 넉넉", 1)], flags=[])),
    ("덕풍 칼국수(샘플)", "음식점 > 한식 > 국수 > 칼국수", 0.9, 320,
     [M("칼국수", 9000), M("수제비", 9000), M("보쌈", 25000, "소", 2, "side")],
     "노상", 5, 0.2,
     dict(t=(13, 8, 4), sv=6, hy=7, ww=6, grp=False, room=False, hours=("11:00", "15:00-17:00", "월"),
          pros=["면 직접 뽑음", "김치 맛있음"], cons=["주차 어려움", "점심 웨이팅"], kw=["칼국수", "보쌈"],
          tips=[("김치가 본체", 3), ("12:10 이후 자리 회전", 2)], flags=[("PARKING_STRICT", 3)])),
    ("감일 돈까스(샘플)", "음식점 > 일식 > 돈까스,우동", 1.0, 120,
     [M("등심돈까스", 11000), M("치즈돈까스", 13000), M("냉모밀", 9000)],
     "공영", 4, 0.25,
     dict(t=(12, 7, 5), sv=7, hy=8, ww=6, grp=False, room=False, hours=("11:00", "15:00-17:00", None),
          pros=["두툼한 고기"], cons=["좌석 적음"], kw=["돈까스", "모밀"], tips=[("공영주차장 10분 무료", 2)], flags=[])),
    ("춘궁 짬뽕(샘플)", "음식점 > 중식 > 중화요리", 0.7, 260,
     [M("짬뽕", 10000), M("짜장면", 8000), M("탕수육", 22000, "중", 2, "side"), SOJU],
     "전용무료", 5, 0.2,
     dict(t=(13, 8, 4), sv=8, hy=7, ww=8, grp=True, room=True, hours=("11:00", None, "화"),
          pros=["불맛 짬뽕", "룸 있음"], cons=["점심 시끄러움"], kw=["짬뽕", "탕수육"],
          tips=[("탕수육 소스 따로 요청 가능", 2)], flags=[])),
    ("현장앞 분식(샘플)", "음식점 > 분식", 0.3, 90,
     [M("김밥", 4000), M("라면", 5000), M("제육덮밥", 8500), M("떡볶이", 5000)],
     "없음", 3, 0.0,
     dict(t=(9, 5, 5), sv=10, hy=6, ww=8, grp=False, room=False, hours=("07:00", None, "일"),
          pros=["저렴", "빠름"], cons=["주차 불가"], kw=["김밥", "제육덮밥"], tips=[("전화 포장 주문 빠름", 2)], flags=[])),
    ("미사 한우국밥(샘플)", "음식점 > 한식 > 국밥", 2.6, 330,
     [M("한우국밥", 14000), M("한우수육", 45000, "중", 3, "side"), SOJU],
     "전용무료", 6, 0.33,
     dict(t=(14, 9, 5), sv=8, hy=9, ww=6, grp=True, room=True, hours=("10:00", None, None),
          pros=["고기 많음", "깔끔"], cons=["가격 다소 높음"], kw=["국밥", "수육"],
          tips=[("수육 중 3인 충분", 2)], flags=[])),
    ("미사 쭈꾸미(샘플)", "음식점 > 한식 > 해물,생선", 3.0, 300,
     [M("쭈꾸미볶음", 24000, "2인", 2), M("볶음밥", 3000, "1인", 1, "rice"), SOJU],
     "공영", 5, 0.4,
     dict(t=(12, 6, 4), sv=7, hy=7, ww=5, grp=True, room=False, hours=("11:00", "15:00-17:00", None),
          pros=["매콤함 조절"], cons=["1인 주문 불가"], kw=["쭈꾸미", "볶음밥"],
          tips=[("2인분 시키면 1인 12,000원", 2)], flags=[])),
    ("미사 삼겹살(샘플)", "음식점 > 한식 > 육류,고기 > 삼겹살", 3.3, 310,
     [M("삼겹살", 16000), M("목살", 16000), M("된장찌개", 3000, "1인", 1, "side"), SOJU],
     "전용무료", 6, 0.33,
     dict(t=(13, 8, 5), sv=7, hy=7, ww=7, grp=True, room=True, hours=("16:00", None, None),
          pros=["두꺼운 고기", "단체석"], cons=["점심 영업 없음"], kw=["삼겹살", "된장찌개"],
          tips=[("4인 회식 소주 4병까지 10만 원 이내", 2)], flags=[])),
    ("미사 초밥(샘플)", "음식점 > 일식 > 초밥,롤", 3.4, 290,
     [M("모둠초밥", 15000), M("특초밥", 22000), M("우동", 8000)],
     "공영", 4, 0.5,
     dict(t=(12, 8, 5), sv=6, hy=9, ww=4, grp=False, room=False, hours=("11:30", "15:00-17:00", "월"),
          pros=["신선함"], cons=["양 적음"], kw=["초밥", "우동"], tips=[], flags=[])),
    ("미사 쌀국수(샘플)", "음식점 > 아시아음식 > 베트남음식", 3.6, 280,
     [M("양지쌀국수", 11000), M("분짜", 13000), M("짜조", 7000, "소", 2, "side")],
     "공영", 4, 0.25,
     dict(t=(11, 7, 5), sv=8, hy=8, ww=6, grp=False, room=False, hours=("11:00", None, None),
          pros=["국물 깔끔"], cons=[], kw=["쌀국수", "분짜"], tips=[("고수 빼달라고 하면 빼줌", 1)], flags=[])),
    ("미사 부대찌개(샘플)", "음식점 > 한식 > 찌개,전골", 2.9, 340,
     [M("부대찌개", 22000, "2인", 2), M("라면사리", 1500, "1인", 1, "side"), SOJU],
     "전용무료", 5, 0.2,
     dict(t=(12, 8, 5), sv=8, hy=7, ww=8, grp=True, room=False, hours=("10:30", None, None),
          pros=["밥 무한리필"], cons=[], kw=["부대찌개"], tips=[("공기밥 무한리필", 3)], flags=[])),
    ("망월 감자탕(샘플)", "음식점 > 한식 > 감자탕", 2.2, 0,
     [M("뼈해장국", 10000), M("감자탕", 28000, "소", 2), M("감자탕", 35000, "중", 3), M("감자탕", 42000, "대", 4), SOJU],
     "전용무료", 6, 0.17,
     dict(t=(13, 9, 5), sv=8, hy=7, ww=8, grp=True, room=True, hours=("00:00", None, None),
          pros=["24시간", "해장"], cons=[], kw=["감자탕", "뼈해장국"], tips=[("대자 4인에 볶음밥 추가 추천", 2)], flags=[])),
    ("미사 파스타(샘플)", "음식점 > 양식 > 이탈리안", 3.8, 300,
     [M("크림파스타", 18000), M("리조또", 19000), M("피자", 21000, "1판", 2, "side")],
     "공영", 4, 0.5,
     dict(t=(11, 6, 5), sv=5, hy=9, ww=3, grp=False, room=False, hours=("11:30", "15:00-17:00", None),
          pros=["분위기"], cons=["작업복 방문 부담"], kw=["파스타"], tips=[], flags=[])),
    ("풍산 백반(샘플)", "음식점 > 한식", 2.0, 350,
     [M("오늘의백반", 9500), M("생선구이", 11000)],
     "노상", 3, 0.0,
     dict(t=(11, 9, 5), sv=8, hy=6, ww=8, grp=False, room=False, hours=("07:00", None, "일"),
          pros=["반찬 많음"], cons=["좁음"], kw=["백반", "생선구이"], tips=[("반찬 7가지 매일 바뀜", 2)], flags=[])),
    ("미사 마라탕(샘플)", "음식점 > 중식", 3.5, 270,
     [], "공영", 3, 0.33,
     dict(t=(10, 6, 5), sv=7, hy=6, ww=6, grp=False, room=False, hours=(None, None, None),
          pros=["재료 선택"], cons=["무게당 가격"], kw=["마라탕"], tips=[], flags=[])),
    ("하남시청 한정식(샘플)", "음식점 > 한식 > 한정식", 4.6, 180,
     [M("점심정식", 25000), M("코스", 45000)],
     "전용무료", 4, 0.25,
     dict(t=(13, 9, 5), sv=5, hy=9, ww=3, grp=True, room=True, hours=("11:30", "15:00-17:30", None),
          pros=["룸 조용함"], cons=["가격 높음"], kw=["한정식"], tips=[], flags=[])),
    ("팔당 장어(샘플)", "음식점 > 한식 > 장어", 6.2, 60,
     [M("민물장어", 35000), M("장어탕", 13000), SOJU],
     "전용무료", 5, 0.4,
     dict(t=(13, 8, 5), sv=5, hy=8, ww=5, grp=True, room=True, hours=("11:00", None, None),
          pros=["강변 뷰"], cons=["비쌈"], kw=["장어"], tips=[("장어탕은 점심 단품 가능", 2)], flags=[])),
    ("신장 닭갈비(샘플)", "음식점 > 한식 > 닭요리", 4.4, 160,
     [M("닭갈비", 14000), M("볶음밥", 3000, "1인", 1, "rice"), SOJU],
     "공영", 5, 0.2,
     dict(t=(12, 8, 5), sv=7, hy=7, ww=7, grp=True, room=False, hours=("11:00", None, None),
          pros=["양 많음"], cons=[], kw=["닭갈비", "볶음밥"], tips=[], flags=[])),
    ("위례 냉면(샘플)", "음식점 > 한식 > 냉면", 5.1, 230,
     [M("물냉면", 12000), M("비빔냉면", 12000), M("편육", 18000, "소", 2, "side")],
     "전용무료", 5, 0.2,
     dict(t=(13, 8, 5), sv=9, hy=8, ww=6, grp=False, room=False, hours=("11:00", None, "수"),
          pros=["육수 진함"], cons=["여름 웨이팅"], kw=["냉면", "편육"], tips=[], flags=[])),
    ("덕풍 횟집(샘플)", "음식점 > 한식 > 해물,생선 > 회", 4.8, 140,
     [M("모둠회", 60000, "중", 3), M("모둠회", 80000, "대", 4), M("매운탕", 0, "1인", 1, "side"), SOJU],
     "전용무료", 4, 0.25,
     dict(t=(12, 8, 5), sv=6, hy=8, ww=6, grp=True, room=True, hours=("15:00", None, "월"),
          pros=["매운탕 서비스"], cons=[], kw=["모둠회", "매운탕"], tips=[("매운탕 무료", 2)], flags=[])),
    ("신장 중국집(샘플)", "음식점 > 중식 > 중화요리", 4.5, 170,
     [M("짜장면", 7000), M("짬뽕", 9000), M("탕수육", 20000, "중", 2, "side")],
     "노상", 3, 0.0,
     dict(t=(10, 6, 2), sv=6, hy=5, ww=8, grp=True, room=False, hours=("11:00", None, None),
          pros=["저렴"], cons=["최근 양 줄었다는 언급"], kw=["짜장면"], tips=[],
          flags=[("PORTION_DOWN", 2), ("SLOW_SERVING", 3)])),
    ("팔당 두부(샘플)", "음식점 > 한식 > 두부전문점", 6.5, 70,
     [M("순두부", 11000), M("두부보쌈", 30000, "중", 3, "side")],
     "전용무료", 4, 0.25,
     dict(t=(12, 8, 5), sv=8, hy=8, ww=7, grp=True, room=False, hours=("09:00", None, None),
          pros=["직접 만든 두부"], cons=[], kw=["순두부"], tips=[], flags=[])),
    ("하남 수제버거(샘플)", "음식점 > 양식 > 햄버거", 4.2, 200,
     [M("수제버거", 13500)], "공영", 5, 0.8,
     dict(t=(10, 5, 5), sv=6, hy=7, ww=5, grp=False, room=False, hours=("11:00", None, None),
          pros=[], cons=[], kw=["버거"], tips=[], flags=[])),
]


NEW_PLACE = ("교산 신상 국수(샘플)", "음식점 > 한식 > 국수", 0.6, 150,
             [M("잔치국수", 7000), M("비빔국수", 8000)], "공영", 3, 0.0,
             dict(t=(11, 7, 5), sv=9, hy=8, ww=7, grp=False, room=False, hours=("10:30", None, "일"),
                  pros=["새로 오픈"], cons=[], kw=["국수"], tips=[("오픈 기념 곱빼기 무료", 2)], flags=[]))


def _offset(lat: float, lng: float, km: float, bearing: float) -> tuple[float, float]:
    b = math.radians(bearing)
    dlat = km * math.cos(b) / 111.32
    dlng = km * math.sin(b) / (111.32 * math.cos(math.radians(lat)))
    return lat + dlat, lng + dlng


def places(lat: float, lng: float) -> list[dict]:
    """공공데이터 표준 형식으로 가상 식당 반환. MOCK_VARIANT=2 → 다음 달 시험: 1곳 폐업(목록 소멸), 신규 1곳."""
    import os
    from sources.public_data import main_category
    variant2 = os.environ.get("MOCK_VARIANT") == "2"
    rows = list(enumerate(PLACES, 1))
    if variant2:
        rows = [(i, p) for i, p in rows if i != 15]
        if NEW_PLACE not in PLACES:
            PLACES.append(NEW_PLACE)
        rows.append((PLACES.index(NEW_PLACE) + 1, NEW_PLACE))
    out = []
    for i, p in rows:
        y, x = _offset(lat, lng, p[2], p[3])
        out.append({"pid": f"9000{i:04d}", "name": p[0], "cat_raw": p[1].split(">")[-1].strip(),
                    "cat_main": main_category(p[1]), "road": "경기도 하남시 (샘플)로 0", "lot": "경기도 하남시 (샘플)동 0",
                    "lat": y, "lng": x, "phone": None, "permit": ""})
    return out


def _truth(pid: str) -> tuple:
    i = int(pid[-4:]) - 1
    return PLACES[i] if i < len(PLACES) else NEW_PLACE


def evidence(pid: str, month: str) -> list[dict]:
    p = _truth(pid)
    n, ad_ratio = p[6], p[7]
    n_ad = round(n * ad_ratio)
    out = []
    for i in range(min(n, 4)):
        out.append({"sid": f"W{i + 1}", "url": f"https://sample.invalid/{pid}/{i}", "domain": "sample.invalid",
                    "date": f"{month}-0{(i % 8) + 1}", "ad": i >= (min(n, 4) - n_ad),
                    "own": False, "excerpt": "(샘플 근거 — 실제 후기 아님)"})
    return out


def mentions(pid: str) -> int:
    """모의 인기도: 탐색 검색에 이름이 나온 횟수."""
    return _truth(pid)[6] * 2


def menu(pid: str) -> list[dict]:
    return [dict(m) for m in _truth(pid)[4] if m["price"] > 0]


def parking(pid: str) -> str:
    return _truth(pid)[5]


def assessment(pid: str, web: list[dict]) -> dict:
    """모의 LLM 출력 — 정답 표를 그대로 판정 결과 형식으로 변환."""
    p = _truth(pid)
    t = p[8]
    sids = [w["sid"] for w in web] or ["W1"]
    ev = lambda k: sids[: max(1, min(k, len(sids)))]
    return {
        "prices": [{"menu": m["name"], "price": m["price"], "unit": m["unit"], "serves": m["serves"],
                    "kind": m["kind"], "src_ids": ev(1)} for m in p[4] if m["price"] > 0],
        "parking": {"type": p[5], "peak_difficulty": {"전용무료": 2, "공영": 3, "노상": 4, "없음": 5}.get(p[5], 3),
                    "suv_ok": p[5] == "전용무료", "src_ids": ev(2)},
        "taste": {"revisit": t["t"][0], "side_soup": t["t"][1], "no_decline": t["t"][2], "src_ids": ev(3)},
        "serving_speed": t["sv"], "workwear_friendly": t["ww"], "hygiene_service": t["hy"],
        "group_seating": t["grp"], "room": t["room"],
        "hours": {"lunch_open": t["hours"][0], "break_time": t["hours"][1], "closed": t["hours"][2]},
        "pros": t["pros"], "cons": t["cons"], "keywords": t["kw"],
        "tips": [{"text": x, "src_ids": ev(n)} for x, n in t["tips"]],
        "flags": [{"code": c, "src_ids": ev(n)} for c, n in t["flags"]],
        "ad_sources": [w["sid"] for w in web if w["ad"]],
        "confidence": "high" if len(sids) >= 4 else "mid",
    }
