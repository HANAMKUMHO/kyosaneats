"""Tavily Search API — 식당별 1회 검색(본문 포함) → 같은 식당 글만 골라 발췌."""
from __future__ import annotations

from common import Http, log
from sources.evidence import domain_of, excerpt, find_date, has_ad_marker, has_own_marker, has_price, is_relevant

URL = "https://api.tavily.com/search"


class Tavily:
    def __init__(self, api_key: str, http: Http, cfg: dict):
        if not api_key:
            raise SystemExit("TAVILY_API_KEY 가 없습니다.")
        self.key = api_key
        self.http = http
        self.cfg = cfg
        self.credits = 0

    def _search(self, query: str, depth: str, n: int) -> list[dict]:
        cost = 2 if depth == "advanced" else 1
        if self.credits + cost > self.cfg["tavily"]["monthly_credit_budget"]:
            return []
        try:
            r = self.http.post_json(URL, "tavily", headers={"Authorization": f"Bearer {self.key}"},
                                    json={"query": query, "search_depth": depth, "max_results": n,
                                          "include_raw_content": True, "include_answer": False}, timeout=60)
            return r.get("results") or []
        except Exception as e:
            log.warning("Tavily 실패(%s): %s", query, e)
            return []
        finally:
            self.credits += cost

    def evidence(self, name: str, locality_tokens: list[str], area: str = "하남") -> list[dict]:
        """식당별 검색. 1차(후기·메뉴) → 가격이 안 보이면 '메뉴판 가격' 재검색 → 후기가 2건 미만이면 '방문 후기' 재검색.
        같은 식당 글(상호+지역명)만 남기고 URL 중복은 합친다."""
        t = self.cfg["tavily"]
        fmt = {"name": name, "area": area}
        results = self._search(t["query"].format(**fmt), t["search_depth"], t["max_results"])
        rel = lambda rs: [r for r in rs if is_relevant(r.get("raw_content") or r.get("content") or "", name, locality_tokens)]
        got = rel(results)
        if t.get("price_query") and not any(has_price(r.get("raw_content") or r.get("content")) for r in got):
            more = rel(self._search(t["price_query"].format(**fmt), "basic", t["max_results"]))
            results += more; got += more
        if t.get("review_query") and sum(1 for r in got if not has_ad_marker(r.get("raw_content") or "")) < 2:
            results += self._search(t["review_query"].format(**fmt), "basic", t["max_results"])
        seen, uniq = set(), []
        for r in results:
            if r.get("url") in seen:
                continue
            seen.add(r.get("url")); uniq.append(r)
        return build_evidence(uniq, name, locality_tokens, t)

    def discover(self, queries: list[str]) -> str:
        """'하남 점심 맛집' 같은 탐색 검색 → 본문을 이어 붙인 말뭉치(메모리에서만 사용, 저장 안 함).
        공공데이터 식당 이름이 여기에 많이 나올수록 인기 있는 집으로 본다."""
        t = self.cfg["tavily"]
        texts = []
        for q in queries:
            if self.credits + 1 > t["monthly_credit_budget"]:
                break
            try:
                r = self.http.post_json(URL, "tavily", headers={"Authorization": f"Bearer {self.key}"},
                                        json={"query": q, "search_depth": "basic", "max_results": 10,
                                              "include_raw_content": True, "include_answer": False}, timeout=60)
                for res in r.get("results") or []:
                    texts.append(str(res.get("raw_content") or res.get("content") or "")[:20000])
            except Exception as e:
                log.warning("Tavily 탐색 실패(%s): %s", q, e)
            finally:
                self.credits += 1
        return "\n".join(texts)


def build_evidence(results: list[dict], name: str, locality_tokens: list[str], t: dict) -> list[dict]:
    out = []
    for res in results:
        body = res.get("raw_content") or res.get("content") or ""
        if not is_relevant(body, name, locality_tokens):
            continue
        ex = excerpt(body, t["max_chars_per_source"])
        if len(ex) < 30:
            continue
        out.append({
            "url": res.get("url", ""), "domain": domain_of(res.get("url", "")),
            "date": res.get("published_date") or find_date(body),
            "ad": has_ad_marker(body), "own": has_own_marker(body),
            "excerpt": ex,                       # 임시 폴더에만 존재, 결과 파일·저장소 미반영
        })
    # 광고 아닌 글 → 가격 적힌 글 → 최신 글 우선
    out.sort(key=lambda e: (e["ad"], not has_price(e["excerpt"]), -(int((e["date"] or "0000").replace("-", "")[:8] or 0))))
    for i, e in enumerate(out[: t["max_sources_used"]], 1):
        e["sid"] = f"W{i}"
    return out[: t["max_sources_used"]]
