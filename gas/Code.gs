/**
 * 교산 A-3 밥슐랭 — 직원 리뷰 백엔드 (Google Apps Script)
 * ------------------------------------------------------------
 * 시트에 붙어 있는(컨테이너 바인딩) 스크립트로 사용.
 * 웹앱 배포: 실행 계정 = 나 / 액세스 = 모든 사용자
 *
 * GET  ?action=ping                              동작 확인
 * GET  ?action=verify&code=현장코드               현장 코드 확인
 * GET  ?action=summary&code=…                    식당별 직원 리뷰 요약 + 공지
 * GET  ?action=reviews&code=…&place_id=k:123     식당 리뷰 목록 + 직원 제보 가격
 * GET  ?action=export&token=배치토큰              배치 수집용 전체 내보내기
 * POST (Content-Type: text/plain, 본문 JSON)
 *      {action:"review"|"price"|"place_new"|"correction"|"delete_review", code, author, hp, ...}
 *      {action:"admin_mark", token, updates:[{tab,id,status,applied_month}]}   배치 반영 표시
 */

const APP_VERSION = '1.0.0';
const TZ = 'Asia/Seoul';

/* ── 시트 구조 (1행 영문 키는 코드와 연결 — 변경 금지) ─────────── */
const TABS = {
  reviews:     ['review_id', 'created_at', 'place_id', 'place_name', 'nickname', 'team', 'rating', 'tags', 'comment', 'visit_type', 'party', 'spent_pp', 'menu_eaten', 'wait_min', 'drive_min', 'author_hash', 'status'],
  prices:      ['price_id', 'created_at', 'place_id', 'place_name', 'menu_name', 'price', 'unit', 'serves', 'author_hash', 'status'],
  places_new:  ['req_id', 'created_at', 'name', 'kakao_url_or_address', 'reason', 'author_hash', 'status', 'applied_month'],
  corrections: ['corr_id', 'created_at', 'place_id', 'place_name', 'type', 'detail', 'author_hash', 'status'],
  config:      ['key', 'value', '설명'],
  log:         ['ts', 'action', 'author_hash', 'result', 'detail']
};

const HEADER_NOTES = {
  review_id: '리뷰 번호(자동)', created_at: '작성 시각(자동)', place_id: '식당 ID(카카오 기반, 자동)', place_name: '식당명',
  nickname: '닉네임', team: '소속', rating: '별점 1~5', tags: '현장 체감 태그', comment: '한 줄 평(60자)',
  visit_type: '방문 유형', party: '인원', spent_pp: '1인 실지출(원)', menu_eaten: '먹은 메뉴', wait_min: '대기(분)',
  drive_min: '편도 이동(분)', author_hash: '작성자 식별값(해시, 실명 아님)', status: '공개·숨김·스팸·삭제 — 여기서 직접 변경 가능',
  price_id: '가격 제보 번호', menu_name: '메뉴명', price: '가격(원)', unit: '단위', serves: '몇 인분',
  req_id: '제보 번호', name: '식당명', kakao_url_or_address: '카카오맵 링크 또는 주소', reason: '추천 이유',
  applied_month: '반영 월(배치 자동 기입)', corr_id: '정정 번호', type: '정정 유형', detail: '내용',
  key: '설정 키(변경 금지)', value: '값', ts: '시각', action: '동작', result: '결과'
};

const STATUS = {
  reviews: ['공개', '숨김', '스팸', '삭제'],
  submissions: ['접수', '반영', '반려', '숨김', '스팸', '삭제']
};

const ALLOWED = {
  team: ['공사', '공무', '안전', '품질', '관리', '설계', '협력사', '기타'],
  tags: ['#법카넉넉', '#주차편함', '#주차헬', '#50분컷', '#회식강추', '#양많음', '#혼밥가능', '#웨이팅있음', '#룸있음', '#재방문각'],
  visit_type: ['점심', '저녁', '회식', '혼밥'],
  unit: ['1인', '2인', '3인', '4인', '소', '중', '대', '병', '기타'],
  corr_type: ['폐업', '휴업', '이전', '가격변동', '주차', '영업시간', '기타']
};

const DEFAULT_CONFIG = [
  ['extra_banned', '', '추가 금칙어 (쉼표로 구분)'],
  ['daily_limit', '8', '1인 하루 작성 한도 (리뷰·가격·제보·정정 합산)'],
  ['review_dup_hours', '20', '같은 식당 리뷰 재작성 제한 시간'],
  ['notice', '', '앱 상단 공지 문구 (비우면 미표시)']
];

const BASE_BANNED = ['씨발', '씨바', 'ㅅㅂ', 'ㅆㅂ', '병신', 'ㅂㅅ', '개새끼', '개새', '좆', '존나', '지랄', '염병', '닥쳐', '꺼져', '미친놈', '미친년'];

const ERR = {
  BODY: '요청 형식이 올바르지 않습니다.',
  ACTION: '알 수 없는 요청입니다.',
  CODE: '현장 코드가 맞지 않습니다.',
  LOCKED: '코드 오류가 많아 10분간 잠겼습니다. 잠시 후 다시 시도하세요.',
  AUTH: '인증 토큰이 맞지 않습니다.',
  AUTHOR: '브라우저 식별값 오류입니다. 페이지를 새로고침하세요.',
  RATE_DAY: '오늘 작성 한도를 넘었습니다. 내일 다시 작성해 주세요.',
  RATE_MIN: '너무 빠르게 작성하고 있습니다. 1분 뒤 다시 시도하세요.',
  BUSY: '요청이 몰리고 있습니다. 잠시 후 다시 시도하세요.',
  DUP: '이 식당에는 오늘 이미 리뷰를 남겼습니다.',
  BAD_WORD: '사용할 수 없는 표현이 포함되어 있습니다.',
  NO_LINK: '링크·전화번호·이메일은 입력할 수 없습니다.',
  PLACE: '식당 정보가 올바르지 않습니다.',
  NICK: '닉네임은 2~10자로 입력하세요.',
  TEAM: '소속을 선택하세요.',
  RATING: '별점을 선택하세요.',
  COMMENT: '한 줄 평은 2~60자로 입력하세요.',
  VISIT: '방문 유형을 선택하세요.',
  NUMBER: '숫자 입력값을 확인하세요.',
  MENU: '메뉴명은 1~20자로 입력하세요.',
  PRICE: '가격은 500원~500,000원 사이로 입력하세요.',
  UNIT: '단위를 선택하세요.',
  NAME: '식당명은 1~30자로 입력하세요.',
  WHERE: '카카오맵 링크 또는 주소를 입력하세요.',
  TYPE: '정정 유형을 선택하세요.',
  NOT_FOUND: '대상을 찾을 수 없습니다.',
  NOT_OWNER: '본인이 작성한 글만 삭제할 수 있습니다.',
  SERVER: '서버 오류입니다. 잠시 후 다시 시도하세요.'
};

const LIMITS = { perAuthorPerMin: 3, globalPerMin: 40, codeFailsPer10Min: 60, logMaxRows: 6000 };

/* ════════════════════════════════════════════════════════════
 *  진입점
 * ════════════════════════════════════════════════════════════ */

function doGet(e) {
  try {
    const p = (e && e.parameter) || {};
    const action = p.action || 'ping';

    if (action === 'ping') return json_({ ok: true, version: APP_VERSION, time: now_() });

    if (action === 'export') {
      if (!checkExportToken_(p.token)) return json_(fail_('AUTH'));
      return json_({ ok: true, version: APP_VERSION, exported_at: now_(), data: exportAll_() });
    }

    const codeErr = verifyCode_(p.code);
    if (codeErr) return json_(fail_(codeErr));

    if (action === 'verify') return json_({ ok: true });
    if (action === 'summary') return json_({ ok: true, summary: summary_(), notice: config_().notice || '' });
    if (action === 'reviews') {
      const placeId = cleanPlaceId_(p.place_id);
      if (!placeId) return json_(fail_('PLACE'));
      return json_({ ok: true, place_id: placeId, reviews: publicReviews_(placeId), prices: staffPrices_(placeId) });
    }
    return json_(fail_('ACTION'));
  } catch (err) {
    logError_('doGet', err);
    return json_(fail_('SERVER'));
  }
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  let locked = false;
  try {
    const body = parseBody_(e);
    if (!body) return json_(fail_('BODY'));

    // 허니팟: 사람에게 보이지 않는 입력칸이 채워져 있으면 봇으로 간주, 성공한 척 응답
    if (body.hp) return json_({ ok: true, id: 'ok' });

    const action = String(body.action || '');

    if (action === 'admin_mark') {
      if (!checkExportToken_(body.token)) return json_(fail_('AUTH'));
      if (!(locked = lock.tryLock(15000))) return json_(fail_('BUSY'));
      return json_(adminMark_(body.updates));
    }

    const codeErr = verifyCode_(body.code);
    if (codeErr) return json_(fail_(codeErr));

    const author = String(body.author || '');
    if (!/^[A-Za-z0-9_-]{16,64}$/.test(author)) return json_(fail_('AUTHOR'));
    const authorHash = sha256_('author:' + author).slice(0, 24);

    const rl = rateLimit_(authorHash);
    if (rl) return json_(fail_(rl));

    if (!(locked = lock.tryLock(10000))) return json_(fail_('BUSY'));

    let res;
    switch (action) {
      case 'review':        res = addReview_(body, authorHash); break;
      case 'price':         res = addPrice_(body, authorHash); break;
      case 'place_new':     res = addPlaceNew_(body, authorHash); break;
      case 'correction':    res = addCorrection_(body, authorHash); break;
      case 'delete_review': res = deleteReview_(body, authorHash); break;
      default:              res = fail_('ACTION');
    }
    log_(action, authorHash, res.ok ? 'OK' : res.error, res.id || '');
    if (res.ok) { countWrite_(authorHash); bumpCache_(); }
    return json_(res);
  } catch (err) {
    logError_('doPost', err);
    return json_(fail_('SERVER'));
  } finally {
    if (locked) { try { lock.releaseLock(); } catch (_) {} }
  }
}

/* ════════════════════════════════════════════════════════════
 *  작성 처리
 * ════════════════════════════════════════════════════════════ */

function addReview_(b, authorHash) {
  const placeId = cleanPlaceId_(b.place_id);
  const placeName = clean_(b.place_name, 40);
  if (!placeId || !placeName) return fail_('PLACE');

  const nickname = clean_(b.nickname, 10);
  if (nickname.length < 2) return fail_('NICK');
  const team = clean_(b.team, 10);
  if (ALLOWED.team.indexOf(team) < 0) return fail_('TEAM');
  const rating = int_(b.rating, 1, 5, false);
  if (rating === null) return fail_('RATING');
  const comment = clean_(b.comment, 60);
  if (comment.length < 2) return fail_('COMMENT');
  const visit = clean_(b.visit_type, 10);
  if (ALLOWED.visit_type.indexOf(visit) < 0) return fail_('VISIT');
  const tags = tags_(b.tags);

  const party = int_(b.party, 1, 30, true);
  const spent = int_(b.spent_pp, 0, 500000, true);
  const wait = int_(b.wait_min, 0, 120, true);
  const drive = int_(b.drive_min, 0, 120, true);
  if (party === null || spent === null || wait === null || drive === null) return fail_('NUMBER');
  const menuEaten = clean_(b.menu_eaten, 20);

  const textErr = textCheck_([nickname, comment, menuEaten]);
  if (textErr) return fail_(textErr);

  if (isDuplicateReview_(placeId, authorHash)) return fail_('DUP');

  const id = newId_('r');
  append_('reviews', {
    review_id: id, created_at: now_(), place_id: placeId, place_name: placeName,
    nickname: nickname, team: team, rating: rating, tags: tags.join(','), comment: comment,
    visit_type: visit, party: party, spent_pp: spent === '' ? '' : Math.round(spent / 100) * 100,
    menu_eaten: menuEaten, wait_min: wait, drive_min: drive, author_hash: authorHash, status: '공개'
  });
  return { ok: true, id: id };
}

function addPrice_(b, authorHash) {
  const placeId = cleanPlaceId_(b.place_id);
  const placeName = clean_(b.place_name, 40);
  if (!placeId || !placeName) return fail_('PLACE');
  const menu = clean_(b.menu_name, 20);
  if (menu.length < 1) return fail_('MENU');
  const price = int_(b.price, 500, 500000, false);
  if (price === null) return fail_('PRICE');
  const unit = clean_(b.unit, 5);
  if (ALLOWED.unit.indexOf(unit) < 0) return fail_('UNIT');
  const defServes = { '1인': 1, '2인': 2, '3인': 3, '4인': 4, '소': 2, '중': 3, '대': 4, '병': 1, '기타': 1 }[unit];
  let serves = int_(b.serves, 1, 10, true);
  if (serves === null) return fail_('NUMBER');
  if (serves === '') serves = defServes;

  const textErr = textCheck_([menu]);
  if (textErr) return fail_(textErr);

  const id = newId_('p');
  append_('prices', {
    price_id: id, created_at: now_(), place_id: placeId, place_name: placeName,
    menu_name: menu, price: price, unit: unit, serves: serves, author_hash: authorHash, status: '접수'
  });
  return { ok: true, id: id };
}

function addPlaceNew_(b, authorHash) {
  const name = clean_(b.name, 30);
  if (name.length < 1) return fail_('NAME');
  const where = clean_(b.kakao_url_or_address, 200);
  if (where.length < 2) return fail_('WHERE');
  const reason = clean_(b.reason, 100);

  // 링크는 지도 서비스 주소만 허용, 그 외 링크·연락처는 차단
  const isMapLink = isAllowedMapUrl_(where);
  const textErr = textCheck_(isMapLink ? [name, reason] : [name, where, reason]);
  if (textErr) return fail_(textErr);

  const id = newId_('n');
  append_('places_new', {
    req_id: id, created_at: now_(), name: name, kakao_url_or_address: where,
    reason: reason, author_hash: authorHash, status: '접수', applied_month: ''
  });
  return { ok: true, id: id };
}

function addCorrection_(b, authorHash) {
  const placeId = cleanPlaceId_(b.place_id);
  const placeName = clean_(b.place_name, 40);
  if (!placeId || !placeName) return fail_('PLACE');
  const type = clean_(b.type, 10);
  if (ALLOWED.corr_type.indexOf(type) < 0) return fail_('TYPE');
  const detail = clean_(b.detail, 100);

  const textErr = textCheck_([detail]);
  if (textErr) return fail_(textErr);

  const id = newId_('c');
  append_('corrections', {
    corr_id: id, created_at: now_(), place_id: placeId, place_name: placeName,
    type: type, detail: detail, author_hash: authorHash, status: '접수'
  });
  return { ok: true, id: id };
}

function deleteReview_(b, authorHash) {
  const id = clean_(b.review_id, 40);
  if (!/^r_\d{8}_[0-9a-f]{6}$/.test(id)) return fail_('NOT_FOUND');
  const sh = sheet_('reviews');
  const head = TABS.reviews;
  const last = sh.getLastRow();
  if (last < 2) return fail_('NOT_FOUND');
  const ids = sh.getRange(2, 1, last - 1, 1).getValues();
  for (let i = ids.length - 1; i >= 0; i--) {
    if (String(ids[i][0]) === id) {
      const row = i + 2;
      const owner = String(sh.getRange(row, head.indexOf('author_hash') + 1).getValue());
      if (owner !== authorHash) return fail_('NOT_OWNER');
      sh.getRange(row, head.indexOf('status') + 1).setValue('삭제');
      return { ok: true, id: id };
    }
  }
  return fail_('NOT_FOUND');
}

/** 배치가 반영 결과를 시트에 표시 (제보 '반영', 반영 월 기입 등) */
function adminMark_(updates) {
  if (!Array.isArray(updates)) return fail_('BODY');
  const tabs = ['prices', 'places_new', 'corrections', 'reviews'];
  const allowed = STATUS.submissions.concat(STATUS.reviews);
  const cache = {};
  let done = 0, skipped = 0;
  updates.slice(0, 500).forEach(function (u) {
    const tab = String(u && u.tab || '');
    if (tabs.indexOf(tab) < 0) { skipped++; return; }
    if (!cache[tab]) {
      const sh = sheet_(tab);
      const last = sh.getLastRow();
      const ids = last < 2 ? [] : sh.getRange(2, 1, last - 1, 1).getValues().map(function (r) { return String(r[0]); });
      cache[tab] = { sh: sh, ids: ids };
    }
    const c = cache[tab];
    const idx = c.ids.indexOf(String(u.id));
    if (idx < 0) { skipped++; return; }
    const row = idx + 2;
    const head = TABS[tab];
    if (u.status && allowed.indexOf(u.status) >= 0) c.sh.getRange(row, head.indexOf('status') + 1).setValue(u.status);
    if (tab === 'places_new' && u.applied_month && /^\d{4}-\d{2}$/.test(u.applied_month)) {
      c.sh.getRange(row, head.indexOf('applied_month') + 1).setValue("'" + u.applied_month);
    }
    done++;
  });
  bumpCache_();
  log_('admin_mark', 'batch', 'OK', 'done=' + done + ' skipped=' + skipped);
  return { ok: true, done: done, skipped: skipped };
}

/* ════════════════════════════════════════════════════════════
 *  조회 처리
 * ════════════════════════════════════════════════════════════ */

function publicReviews_(placeId) {
  const key = 'rv:' + placeId;
  const hit = cacheGet_(key);
  if (hit) return hit;
  const list = rows_('reviews')
    .filter(function (r) { return r.place_id === placeId && r.status === '공개'; })
    .sort(function (a, b) { return String(b.created_at).localeCompare(String(a.created_at)); })
    .slice(0, 50)
    .map(function (r) {
      return {
        id: r.review_id, at: String(r.created_at).slice(0, 10), nickname: r.nickname, team: r.team,
        rating: Number(r.rating), tags: splitTags_(r.tags), comment: r.comment, visit_type: r.visit_type,
        menu_eaten: r.menu_eaten || '', spent_pp: numOrNull_(r.spent_pp), wait_min: numOrNull_(r.wait_min)
      };
    });
  cachePut_(key, list);
  return list;
}

/** 직원 제보 가격 — 메뉴별 최신 1건 (배치 반영 전에도 화면에 표시) */
function staffPrices_(placeId) {
  const key = 'pr:' + placeId;
  const hit = cacheGet_(key);
  if (hit) return hit;
  const latest = {};
  rows_('prices')
    .filter(function (r) { return r.place_id === placeId && (r.status === '접수' || r.status === '반영'); })
    .forEach(function (r) {
      const k = String(r.menu_name) + '|' + String(r.unit);
      if (!latest[k] || String(r.created_at) > String(latest[k].created_at)) latest[k] = r;
    });
  const list = Object.keys(latest).map(function (k) {
    const r = latest[k];
    return { menu_name: r.menu_name, price: Number(r.price), unit: r.unit, serves: Number(r.serves) || 1, at: String(r.created_at).slice(0, 10) };
  });
  cachePut_(key, list);
  return list;
}

function summary_() {
  const hit = cacheGet_('sum');
  if (hit) return hit;
  const agg = {};
  rows_('reviews').forEach(function (r) {
    if (r.status !== '공개' || !r.place_id) return;
    const a = agg[r.place_id] || (agg[r.place_id] = { n: 0, sum: 0, last: '', tags: {} });
    a.n++;
    a.sum += Number(r.rating) || 0;
    const at = String(r.created_at).slice(0, 10);
    if (at > a.last) a.last = at;
    splitTags_(r.tags).forEach(function (t) { a.tags[t] = (a.tags[t] || 0) + 1; });
  });
  const out = {};
  Object.keys(agg).forEach(function (id) {
    const a = agg[id];
    out[id] = {
      count: a.n,
      avg: Math.round((a.sum / a.n) * 10) / 10,
      last: a.last,
      top_tags: Object.keys(a.tags).sort(function (x, y) { return a.tags[y] - a.tags[x]; }).slice(0, 3)
        .map(function (t) { return [t, a.tags[t]]; })
    };
  });
  cachePut_('sum', out);
  return out;
}

function exportAll_() {
  const hide = ['숨김', '스팸', '삭제'];
  const pick = function (tab) {
    return rows_(tab).filter(function (r) { return hide.indexOf(r.status) < 0; });
  };
  return { reviews: pick('reviews'), prices: pick('prices'), places_new: pick('places_new'), corrections: pick('corrections') };
}

/* ════════════════════════════════════════════════════════════
 *  인증 · 도배 방지
 * ════════════════════════════════════════════════════════════ */

function verifyCode_(code) {
  const c = CacheService.getScriptCache();
  const win = 'cf:' + Math.floor(Date.now() / 600000);   // 10분 창
  const fails = Number(c.get(win) || 0);
  if (fails >= LIMITS.codeFailsPer10Min) return 'LOCKED';
  const h = props_().getProperty('SITE_CODE_HASH');
  if (h && safeEq_(sha256_('site:' + normCode_(code)), h)) return null;
  c.put(win, String(fails + 1), 660);
  return 'CODE';
}

function checkExportToken_(token) {
  const h = props_().getProperty('EXPORT_TOKEN_HASH');
  return !!h && !!token && safeEq_(sha256_('export:' + String(token)), h);
}

/** 현장 코드 정규화 — 대소문자·공백·하이픈 무시 (ab-12cd = AB12CD). 화면·배치 암호화도 같은 규칙 사용 */
function normCode_(code) {
  return String(code || '').toUpperCase().replace(/[\s\-]/g, '');
}

function rateLimit_(authorHash) {
  const c = CacheService.getScriptCache();
  const minute = Math.floor(Date.now() / 60000);
  const g = Number(c.get('rg:' + minute) || 0);
  if (g >= LIMITS.globalPerMin) return 'BUSY';
  const m = Number(c.get('rm:' + authorHash + ':' + minute) || 0);
  if (m >= LIMITS.perAuthorPerMin) return 'RATE_MIN';
  const d = Number(c.get('rd:' + authorHash + ':' + today_()) || 0);
  const limit = Number(config_().daily_limit) || 8;
  if (d >= limit) return 'RATE_DAY';
  c.put('rg:' + minute, String(g + 1), 120);
  c.put('rm:' + authorHash + ':' + minute, String(m + 1), 120);
  return null;
}

function countWrite_(authorHash) {
  const c = CacheService.getScriptCache();
  const k = 'rd:' + authorHash + ':' + today_();
  c.put(k, String(Number(c.get(k) || 0) + 1), 90000);
}

function isDuplicateReview_(placeId, authorHash) {
  const hours = Number(config_().review_dup_hours) || 20;
  const sh = sheet_('reviews');
  const last = sh.getLastRow();
  if (last < 2) return false;
  const start = Math.max(2, last - 499);
  const vals = sh.getRange(start, 1, last - start + 1, TABS.reviews.length).getValues();
  const iPlace = TABS.reviews.indexOf('place_id'), iAuthor = TABS.reviews.indexOf('author_hash');
  const iAt = TABS.reviews.indexOf('created_at'), iStatus = TABS.reviews.indexOf('status');
  const limit = Date.now() - hours * 3600 * 1000;
  return vals.some(function (r) {
    return r[iPlace] === placeId && r[iAuthor] === authorHash && r[iStatus] !== '삭제' && toMs_(r[iAt]) >= limit;
  });
}

function textCheck_(texts) {
  const banned = BASE_BANNED.concat(
    String(config_().extra_banned || '').split(',').map(function (s) { return s.trim(); }).filter(String)
  );
  for (let i = 0; i < texts.length; i++) {
    const s = String(texts[i] || '');
    if (!s) continue;
    const low = s.toLowerCase();
    if (banned.some(function (w) { return w && low.indexOf(w.toLowerCase()) >= 0; })) return 'BAD_WORD';
    if (/(https?:\/\/|www\.)/i.test(s) ||
        /\b[a-z0-9-]+\.(com|net|kr|co|io|me|ly|xyz|shop|site)\b/i.test(s) ||
        /\S+@\S+\.\S+/.test(s) ||
        /01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}/.test(s) ||
        /0\d{1,2}[-\s.]\d{3,4}[-\s.]\d{4}/.test(s)) return 'NO_LINK';
  }
  return null;
}

function isAllowedMapUrl_(s) {
  const m = String(s).match(/^https?:\/\/([^\/\s?#]+)[^\s]*$/i);
  if (!m) return false;
  return /(^|\.)(map\.kakao\.com|place\.map\.kakao\.com|kko\.to|naver\.me|map\.naver\.com|m\.place\.naver\.com)$/i.test(m[1]);
}

/* ════════════════════════════════════════════════════════════
 *  시트 · 캐시 · 공통 유틸
 * ════════════════════════════════════════════════════════════ */

function sheet_(name) {
  const sh = SpreadsheetApp.getActive().getSheetByName(name);
  if (!sh) throw new Error('NO_SHEET:' + name + ' — 메뉴 [밥슐랭 관리 > ① 초기 설정]을 먼저 실행하세요.');
  return sh;
}

function rows_(name) {
  const sh = sheet_(name);
  const last = sh.getLastRow();
  const head = TABS[name];
  if (last < 2) return [];
  return sh.getRange(2, 1, last - 1, head.length).getValues().map(function (r) {
    const o = {};
    head.forEach(function (h, i) { o[h] = r[i] instanceof Date ? fmt_(r[i], 'yyyy-MM-dd HH:mm') : r[i]; });
    return o;
  });
}

function append_(name, obj) {
  sheet_(name).appendRow(TABS[name].map(function (h) { return cell_(obj[h]); }));
}

/** 시트 수식 주입 방지 — =,+,-,@ 로 시작하는 문자열 앞에 ' 추가 */
function cell_(v) {
  if (v === undefined || v === null) return '';
  if (typeof v === 'string' && /^[=+\-@]/.test(v)) return "'" + v;
  return v;
}

function config_() {
  const hit = cacheGet_('cfg');
  if (hit) return hit;
  const out = {};
  try {
    rows_('config').forEach(function (r) { if (r.key) out[String(r.key)] = String(r.value); });
  } catch (_) {}
  cachePut_('cfg', out);
  return out;
}

function props_() { return PropertiesService.getScriptProperties(); }

function cacheVer_() { return props_().getProperty('CACHE_VER') || '1'; }
function bumpCache_() { props_().setProperty('CACHE_VER', String(Date.now())); }
function cacheGet_(k) {
  const v = CacheService.getScriptCache().get(cacheVer_() + ':' + k);
  return v ? JSON.parse(v) : null;
}
function cachePut_(k, obj) {
  const s = JSON.stringify(obj);
  if (s.length < 95000) CacheService.getScriptCache().put(cacheVer_() + ':' + k, s, 600);   // 10분
}

function parseBody_(e) {
  try {
    const raw = e && e.postData && e.postData.contents;
    if (!raw || raw.length > 5000) return null;
    const o = JSON.parse(raw);
    return o && typeof o === 'object' && !Array.isArray(o) ? o : null;
  } catch (_) { return null; }
}

function clean_(v, max) {
  if (v === undefined || v === null) return '';
  let s = String(v);
  if (s.normalize) s = s.normalize('NFC');
  s = s.replace(/[\u0000-\u001F\u007F\u200B-\u200F\u2028\u2029\uFEFF]/g, ' ')
       .replace(/[<>]/g, '')
       .replace(/\s+/g, ' ')
       .trim();
  return max && s.length > max ? s.slice(0, max) : s;
}

/** 정수 검증: 빈 값 허용(optional) 시 '' 반환, 범위 밖이면 null */
function int_(v, min, max, optional) {
  if (v === undefined || v === null || v === '') return optional ? '' : null;
  const n = Number(String(v).replace(/[,\s원]/g, ''));
  if (!isFinite(n) || Math.floor(n) !== n || n < min || n > max) return null;
  return n;
}

function tags_(v) {
  const arr = Array.isArray(v) ? v : String(v || '').split(',');
  const out = [];
  arr.forEach(function (t) {
    const s = clean_(t, 10);
    if (ALLOWED.tags.indexOf(s) >= 0 && out.indexOf(s) < 0) out.push(s);
  });
  return out.slice(0, 4);
}

function splitTags_(s) { return String(s || '').split(',').map(function (t) { return t.trim(); }).filter(String); }
function numOrNull_(v) { return v === '' || v === null || v === undefined ? null : Number(v); }
function cleanPlaceId_(v) { const s = String(v || '').trim(); return /^[a-z]{1,2}:[A-Za-z0-9_-]{1,40}$/.test(s) ? s : ''; }

function sha256_(s) {
  const bytes = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, String(s), Utilities.Charset.UTF_8);
  return bytes.map(function (b) { return ('0' + (b & 0xff).toString(16)).slice(-2); }).join('');
}

function safeEq_(a, b) {
  a = String(a || ''); b = String(b || '');
  if (a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}

function newId_(prefix) {
  return prefix + '_' + fmt_(new Date(), 'yyyyMMdd') + '_' + Utilities.getUuid().replace(/-/g, '').slice(0, 6);
}

function fmt_(d, pattern) { return Utilities.formatDate(d, TZ, pattern); }
function now_() { return fmt_(new Date(), 'yyyy-MM-dd HH:mm'); }
function today_() { return fmt_(new Date(), 'yyyyMMdd'); }

function toMs_(v) {
  if (v instanceof Date) return v.getTime();
  const m = String(v || '').match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})/);
  return m ? new Date(m[1] + '-' + m[2] + '-' + m[3] + 'T' + m[4] + ':' + m[5] + ':00+09:00').getTime() : 0;
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function fail_(code) { return { ok: false, error: code, msg: ERR[code] || code }; }

function log_(action, authorHash, result, detail) {
  try {
    const sh = SpreadsheetApp.getActive().getSheetByName('log');
    if (!sh) return;
    sh.appendRow([now_(), action, authorHash, result, cell_(String(detail || '').slice(0, 200))]);
    if (sh.getLastRow() > LIMITS.logMaxRows) sh.deleteRows(2, 1000);
  } catch (_) {}
}

function logError_(where, err) {
  console.error(where, err && err.stack || err);
  log_(where, '', 'ERROR', String(err && err.message || err));
}

/* ════════════════════════════════════════════════════════════
 *  관리자 메뉴 (시트 상단 '밥슐랭 관리')
 * ════════════════════════════════════════════════════════════ */

function onOpen() {
  SpreadsheetApp.getUi().createMenu('밥슐랭 관리')
    .addItem('① 초기 설정', 'menuSetup')
    .addItem('현장 코드 변경', 'menuSetCode')
    .addItem('배치용 토큰 재발급', 'menuNewToken')
    .addSeparator()
    .addItem('선택한 행 숨김', 'menuHide')
    .addItem('선택한 행 공개', 'menuShow')
    .addItem('앱 화면 즉시 갱신 (캐시 비우기)', 'menuBump')
    .addSeparator()
    .addItem('자가 점검', 'menuSelfTest')
    .addToUi();
}

function menuSetup() {
  const ui = SpreadsheetApp.getUi();
  const msg = ensureSheets_();
  if (!props_().getProperty('SITE_CODE_HASH')) promptCode_();
  if (!props_().getProperty('EXPORT_TOKEN_HASH')) showNewToken_();
  ui.alert('초기 설정 완료',
    msg + '\n\n다음 순서: 오른쪽 위 [배포] > [새 배포] > 유형 [웹 앱]\n실행 계정 [나], 액세스 권한 [모든 사용자]',
    ui.ButtonSet.OK);
}

function menuSetCode() { promptCode_(); }

function menuNewToken() {
  const ui = SpreadsheetApp.getUi();
  const r = ui.alert('배치용 토큰 재발급', '기존 토큰은 즉시 무효가 됩니다. GitHub Secrets의 GAS_EXPORT_TOKEN도 새 값으로 바꿔야 합니다. 진행할까요?', ui.ButtonSet.YES_NO);
  if (r === ui.Button.YES) showNewToken_();
}

function menuHide() { setSelectedStatus_('숨김'); }
function menuShow() { setSelectedStatus_('공개'); }

function menuBump() {
  bumpCache_();
  SpreadsheetApp.getActive().toast('앱 화면에 바로 반영됩니다.', '캐시 비움', 4);
}

function menuSelfTest() {
  const ui = SpreadsheetApp.getUi();
  ui.alert('자가 점검 결과', selfTest().join('\n'), ui.ButtonSet.OK);
}

/** 편집기에서 직접 실행해도 됨 (실행 로그에 결과 표시) */
function selfTest() {
  const out = [];
  const ok = function (b, t) { out.push((b ? '✔ ' : '✘ ') + t); };
  const ss = SpreadsheetApp.getActive();
  Object.keys(TABS).forEach(function (t) { ok(!!ss.getSheetByName(t), '탭 ' + t); });
  ok(!!props_().getProperty('SITE_CODE_HASH'), '현장 코드 설정');
  ok(!!props_().getProperty('EXPORT_TOKEN_HASH'), '배치용 토큰 설정');
  try {
    const ping = JSON.parse(doGet({ parameter: { action: 'ping' } }).getContent());
    ok(ping.ok, 'ping 응답 (v' + ping.version + ')');
    const bad = JSON.parse(doGet({ parameter: { action: 'verify', code: '__wrong__' } }).getContent());
    ok(!bad.ok && bad.error === 'CODE', '틀린 코드 차단');
    ok(Object.keys(summary_()).length >= 0, '리뷰 요약 계산 (' + Object.keys(summary_()).length + '개 식당)');
  } catch (err) {
    ok(false, '응답 점검 오류: ' + err.message);
  }
  console.log(out.join('\n'));
  return out;
}

function ensureSheets_() {
  const ss = SpreadsheetApp.getActive();
  const made = [], kept = [], warn = [];
  Object.keys(TABS).forEach(function (name) {
    let sh = ss.getSheetByName(name);
    const head = TABS[name];
    if (!sh) { sh = ss.insertSheet(name); made.push(name); } else { kept.push(name); }
    if (sh.getLastRow() === 0) {
      sh.getRange(1, 1, 1, head.length).setValues([head]);
    } else {
      const cur = sh.getRange(1, 1, 1, head.length).getValues()[0].map(String);
      if (cur.join('|') !== head.join('|')) { warn.push(name); return; }
    }
    const hr = sh.getRange(1, 1, 1, head.length);
    hr.setFontWeight('bold').setBackground('#242A5C').setFontColor('#FFFFFF');
    head.forEach(function (h, i) { if (HEADER_NOTES[h]) sh.getRange(1, i + 1).setNote(HEADER_NOTES[h]); });
    sh.setFrozenRows(1);
    // 날짜·ID 열은 텍스트 서식 (자동 날짜 변환 방지)
    ['review_id', 'price_id', 'req_id', 'corr_id', 'created_at', 'place_id', 'ts', 'applied_month'].forEach(function (k) {
      const i = head.indexOf(k);
      if (i >= 0 && sh.getMaxRows() > 1) sh.getRange(2, i + 1, sh.getMaxRows() - 1, 1).setNumberFormat('@');
    });
    const si = head.indexOf('status');
    if (si >= 0 && sh.getMaxRows() > 1) {
      const list = name === 'reviews' ? STATUS.reviews : STATUS.submissions;
      const rule = SpreadsheetApp.newDataValidation().requireValueInList(list, true).setAllowInvalid(false).build();
      sh.getRange(2, si + 1, sh.getMaxRows() - 1, 1).setDataValidation(rule);
    }
  });
  const cfg = ss.getSheetByName('config');
  if (cfg && cfg.getLastRow() < 2) {
    cfg.getRange(2, 1, DEFAULT_CONFIG.length, 3).setValues(DEFAULT_CONFIG);
  }
  // 빈 기본 시트 정리
  ss.getSheets().forEach(function (sh) {
    if (['Sheet1', '시트1'].indexOf(sh.getName()) >= 0 && sh.getLastRow() === 0 && ss.getSheets().length > 1) ss.deleteSheet(sh);
  });
  bumpCache_();
  let msg = '생성: ' + (made.join(', ') || '없음') + '\n유지: ' + (kept.join(', ') || '없음');
  if (warn.length) msg += '\n⚠ 머리글이 다른 탭(수정 안 함): ' + warn.join(', ');
  return msg;
}

function promptCode_() {
  const ui = SpreadsheetApp.getUi();
  const r = ui.prompt('현장 코드 설정',
    '앱 첫 화면에서 입력할 코드 (영문·숫자·하이픈 4~20자, 6자 이상 권장)\n대소문자·하이픈은 구분하지 않습니다.\n※ GitHub Secrets의 SITE_PASSCODE와 같은 값이어야 합니다.',
    ui.ButtonSet.OK_CANCEL);
  if (r.getSelectedButton() !== ui.Button.OK) return false;
  const raw = String(r.getResponseText() || '').trim();
  const code = normCode_(raw);
  if (!/^[0-9A-Za-z\-\s]{4,20}$/.test(raw) || code.length < 4) { ui.alert('영문·숫자·하이픈 4~20자로 입력하세요.'); return false; }
  props_().setProperty('SITE_CODE_HASH', sha256_('site:' + code));
  props_().setProperty('SITE_CODE_SET_AT', now_());
  ui.alert('현장 코드가 저장되었습니다.' + (code.length < 6 ? '\n(6자리 이상을 권장합니다)' : ''));
  return true;
}

function showNewToken_() {
  const token = (Utilities.getUuid() + Utilities.getUuid()).replace(/-/g, '');
  props_().setProperty('EXPORT_TOKEN_HASH', sha256_('export:' + token));
  SpreadsheetApp.getUi().alert('배치용 토큰 (지금 한 번만 표시)',
    token + '\n\n위 값을 복사해 GitHub 저장소 > Settings > Secrets and variables > Actions 에\nGAS_EXPORT_TOKEN 이름으로 저장하세요.',
    SpreadsheetApp.getUi().ButtonSet.OK);
}

function setSelectedStatus_(value) {
  const sh = SpreadsheetApp.getActiveSheet();
  const head = TABS[sh.getName()];
  const ui = SpreadsheetApp.getUi();
  if (!head || head.indexOf('status') < 0) { ui.alert('reviews·prices·places_new·corrections 탭에서 행을 선택하세요.'); return; }
  const col = head.indexOf('status') + 1;
  const valid = sh.getName() === 'reviews' ? STATUS.reviews : STATUS.submissions;
  const v = valid.indexOf(value) >= 0 ? value : (value === '공개' ? '접수' : value);
  let n = 0;
  sh.getActiveRangeList().getRanges().forEach(function (rg) {
    for (let r = rg.getRow(); r < rg.getRow() + rg.getNumRows(); r++) {
      if (r < 2) continue;
      sh.getRange(r, col).setValue(v); n++;
    }
  });
  bumpCache_();
  SpreadsheetApp.getActive().toast(n + '개 행을 [' + v + ']로 변경했습니다.', '상태 변경', 4);
}
