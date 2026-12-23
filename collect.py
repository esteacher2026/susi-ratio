#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
2027 수시모집 경쟁률 수집기
- universities.json 의 경쟁률 공개 페이지(진학어플라이·유웨이어플라이)를 받아 표를 파싱한다.
- 산출: data/latest.json (최신 전체), data/history.json (대학별 총계 추이),
        data/snapshots/{year}_{YYYYMMDD_HHMM}.json (회차별 사본)
- 사용:
    python collect.py                 # 2027 실시간 수집
    python collect.py --final 2026    # 2026 최종 경쟁률 1회 수집 → data/final2026.json
    python collect.py --only u05,u09  # 일부 대학만
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
SNAP = os.path.join(DATA, "snapshots")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/128.0 Safari/537.36")
SUPPORTED_HOSTS = ("jinhakapply.com", "uwayapply.com")

# ---------------------------------------------------------------- 네트워크

HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.jinhakapply.com/",
    "Connection": "close",
}


def fetch(url, retries=2, timeout=40):
    import ssl
    last = None
    ctx = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
            return decode(raw, ctype)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
            # 일부 대학 서버가 중간 인증서를 보내지 않아 검증 실패 → 공개 페이지 읽기 전용이므로 비검증으로 1회 재시도
            if ctx is None and "CERTIFICATE_VERIFY_FAILED" in str(e):
                ctx = ssl._create_unverified_context()
                continue
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("fetch failed: %s (%s)" % (url, last))


def decode(raw, ctype=""):
    m = re.search(rb'charset=["\']?\s*([\w-]+)', raw[:4000], re.I)
    cands = []
    if m:
        cands.append(m.group(1).decode("ascii", "ignore"))
    m2 = re.search(r'charset=([\w-]+)', ctype or "", re.I)
    if m2:
        cands.append(m2.group(1))
    cands += ["utf-8", "cp949"]
    for enc in cands:
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "ignore")

# ---------------------------------------------------------------- HTML 유틸

TAG = re.compile(r"""<(?:"[^"]*"|'[^']*'|[^>"'])*>""")
WS = re.compile(r"\s+")


def text_of(fragment):
    s = TAG.sub(" ", fragment)
    s = html.unescape(s).replace("\xa0", " ")
    return WS.sub(" ", s).strip()


BLOCK = re.compile(r"<br\s*/?>|</(?:p|div|li|tr|h[1-6])\s*>", re.I)


def cell_text(fragment):
    """표 셀 텍스트: <br>·블록 끝을 줄바꿈으로 남긴다(모집단위명 뒤에 붙은 설명 분리용)"""
    s = BLOCK.sub("\n", fragment)
    s = TAG.sub(" ", s)
    s = html.unescape(s).replace("\xa0", " ")
    lines = [WS.sub(" ", ln).strip() for ln in s.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def first_line(s):
    return (s or "").split("\n")[0].strip()


def flat(s):
    return (s or "").replace("\n", " ").strip()


def strip_noise(doc):
    return re.sub(r"<(script|style)\b.*?</\1>", "", doc, flags=re.S | re.I)


# 따옴표는 '=' 바로 뒤에 온 것만 속성값으로 본다. <td class="unit" "> 처럼 짝이 없는 따옴표가 있으면
# 다음 칸까지 한꺼번에 읽혀 값이 한 칸씩 밀린다(단국대·명지대·한남대)
CELL = re.compile(r"""<t([hd])\b((?:=\s*"[^"]*"|=\s*'[^']*'|=(?!\s*["'])|[^>=])*)>(.*?)</t[hd]>""", re.S | re.I)
HIDDEN = re.compile(r"display\s*:\s*none", re.I)      # 화면에 보이지 않는 칸은 세지 않는다(성균관대)
ROW_TAG = re.compile(r"</tr\s*>|<tr\b[^>]*>", re.I)   # 여는 <tr> 이 빠진 줄도 읽는다(동명대)


def table_grid(table_html):
    """rowspan/colspan 을 펼쳐 (is_header, [cell,...]) 목록으로 반환"""
    grid = []
    pending = {}  # col -> [text, remaining]
    for r in ROW_TAG.split(table_html):
        cells = [c for c in CELL.findall(r) if not HIDDEN.search(c[1])]
        if not cells:
            continue
        out = []
        spanned = set()
        col = 0

        def flush_pending():
            nonlocal col
            while col in pending:
                txt, rem = pending[col]
                out.append(txt)
                spanned.add(col)
                rem -= 1
                if rem <= 0:
                    del pending[col]
                else:
                    pending[col][1] = rem
                col += 1

        for kind, attrs, inner in cells:
            flush_pending()
            rs = re.search(r"rowspan\s*=\s*[\"']?\s*(\d+)", attrs, re.I)
            cs = re.search(r"colspan\s*=\s*[\"']?\s*(\d+)", attrs, re.I)
            rs = int(rs.group(1)) if rs else 1
            cs = int(cs.group(1)) if cs else 1
            txt = cell_text(inner)
            for _ in range(max(cs, 1)):
                out.append(txt)
                if rs > 1:
                    pending[col] = [txt, rs - 1]
                col += 1
        flush_pending()
        is_header = all(k.lower() == "h" for k, _, _ in cells)
        grid.append((is_header, out, spanned))
    return grid


def to_int(s):
    if s is None:
        return None
    s = s.replace(",", "").strip()
    m = re.fullmatch(r"-?\d+", s)
    return int(m.group(0)) if m else None


def to_ratio(s):
    if not s:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*:", s)
    if m:
        return float(m.group(1))
    m = re.fullmatch(r"\d+(?:\.\d+)?", s.strip())
    return float(m.group(0)) if m else None


def find_asof(doc_text):
    pats = [
        r"(20\d\d)-(\d{1,2})-(\d{1,2})\s*(오전|오후)?\s*(\d{1,2}):(\d{2})",
        r"(20\d\d)\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일\s*(오전|오후)?\s*(\d{1,2})\s*시\s*(\d{2})\s*분",
        r"(20\d\d)[.\-/]\s*(\d{1,2})[.\-/]\s*(\d{1,2})[^\d]{0,8}(오전|오후)?\s*(\d{1,2}):(\d{2})",
    ]
    for p in pats:
        m = re.search(p, doc_text)
        if m:
            y, mo, d, ampm, h, mi = m.groups()
            h = int(h)
            if ampm == "오후" and h < 12:
                h += 12
            if ampm == "오전" and h == 12:
                h = 0
            try:
                return dt.datetime(int(y), int(mo), int(d), h, int(mi)).strftime("%Y-%m-%dT%H:%M")
            except ValueError:
                continue
    return None

# ---------------------------------------------------------------- 파서

SUBTOTAL = {"소계", "합계", "총계", "계", "총합계", "합 계", "총 계"}
SUM_ROW = re.compile(r"(?:.*(?:소계|합계|총계)|.*캠퍼스계|전체경쟁률)[\d,]*")


def is_subtotal(name):
    """전형·모집단위가 아니라 합계를 적은 줄인가(예: '학생부종합 소계', '죽전캠퍼스 계', '총계 116').
    전형 목록에 넣으면 같은 인원이 두 번 더해진다."""
    return name in SUBTOTAL or bool(SUM_ROW.fullmatch(re.sub(r"\s+", "", name)))


def total_rank(name):
    """대학 전체 합계에 가까운 순서: 총계 → 합계 → 소계(정원내만 또는 한 캠퍼스만의 합일 수 있음)"""
    k = re.sub(r"\s+", "", name)
    return 2 if "소계" in k or "캠퍼스계" in k else 0 if "총" in k or k == "전체경쟁률" else 1


def header_map(hdr):
    hdr = [h.replace(" ", "").replace("\n", "") for h in hdr]

    def idx_all(pred):
        return [i for i, h in enumerate(hdr) if pred(h)]
    m = {}
    q = idx_all(lambda h: ("모집인원" in h and "최대" not in h) or h in ("모집", "모집정원", "정원"))
    a = idx_all(lambda h: "지원인원" in h or h in ("지원", "지원자", "지원자수", "지원현황"))
    r = idx_all(lambda h: "경쟁률" in h)
    u = idx_all(lambda h: "모집단위" in h or (("학과" in h or "전공" in h)
                                            and not any(k in h for k in ("홈페이지", "소개", "진로"))))
    c = idx_all(lambda h: h == "대학" or h.startswith("대학(") or h == "단과대학")
    if not c:
        c = idx_all(lambda h: h and ("대학" in h or "계열" in h or "단과" in h) and "모집단위" not in h)
    t = idx_all(lambda h: h in ("전형명", "전형", "전형유형")) or idx_all(lambda h: h == "전형구분")
    g = idx_all(lambda h: h == "구분")
    if not u and not t and not g:
        u = idx_all(lambda h: h == "학부")
    m["quota"] = q[0] if q else None
    m["app"] = a[0] if a else None
    m["ratio"] = r[0] if r else None
    m["units"] = u
    m["college"] = c[0] if c else None
    m["type"] = t[-1] if t else (g[-1] if g else None)
    m["typeStrict"] = t[-1] if t else None      # '전형명' 류 명시 열만 (모집단위 표의 '구분' 열은 정원/단과대 구분)
    m["typeSub"] = None
    if len(t) == 3 and t[2] - t[0] == 2:        # '전형' 한 칸이 유형·전형명·세부 세 층에 걸친 표(대구대) → 전형명은 가운데 칸
        m["type"] = m["typeStrict"] = t[1]
        m["typeSub"] = t[2]
    m["gubun"] = g[-1] if g else None
    m["maxsel"] = idx_all(lambda h: "최대선발" in h)
    return m


def clean_heading(h):
    h = h.strip()
    group = ""
    m = re.match(r"\[\s*(정원내|정원외)\s*\]\s*", h) or re.match(r"(정원내|정원외)\s+", h)
    if m:
        group = m.group(1)
        h = h[m.end():]
    h = re.sub(r"\s*경쟁률\s*현황\s*$", "", h).strip()
    h = re.sub(r"^\d+\.\s+", "", h)            # '1. 일반학생전형'
    return h, group


def simplify(s):
    """제목↔전형명 대조용 단순화"""
    s = str(s or "")
    s = re.sub(r"\s*경쟁률\s*현황\s*", "", s)
    s = re.sub(r"\[[^\]]*\]", "", s)
    s = re.sub(r"\([^()]*(?:%|점|단계|없음|반영)[^()]*\)", "", s)
    s = re.sub(r"[\s\-–·ㆍ_/,.*※:()\[\]]", "", s)
    s = s.replace("전형", "")
    return s.lower()


GROUP_RE = re.compile(r"\[?\s*정원\s*\(?\s*(내|외)\s*\)?\s*\]?")


def heading_kind(text):
    """제목 텍스트 분류: ('group','정원내') / ('type', text) / None"""
    t = re.sub(r"\s*경쟁률\s*현황\s*$", "", text).strip()
    if not t:
        return None
    g = GROUP_RE.fullmatch(t)
    if g:
        return ("group", "정원" + g.group(1))
    return ("type", text)


def pick_type_heading(stack, known_types):
    """제목 스택(오래된→최근)에서 전형 제목과 그 아래 소제목(단과대학 등)을 고른다"""
    cands = [(i, lv, tx) for i, (lv, tx) in enumerate(stack) if heading_kind(tx) and heading_kind(tx)[0] == "type"]
    if not cands:
        return "", ""
    if known_types:
        ks = [(simplify(k), k) for k in known_types]
        for i, lv, tx in reversed(cands):
            h = simplify(clean_heading(tx)[0])
            if len(h) < 2:
                continue
            for sk, k in ks:
                if sk and (h == sk or (len(sk) >= 2 and sk in h) or (len(h) >= 2 and h in sk)):
                    below = [t for j, l, t in cands if j > i]
                    return tx, (below[-1] if below else "")
    return cands[-1][2], ""


KIND = re.compile(r"학생부교과|학생부종합|학생부위주|실기\s*/\s*실적|논술|실기|교과|종합")


def titled_type_table(grid):
    """제목·안내문과 한 표로 묶인 전형표(대구대·경남대): 오른쪽 세 칸이 모집·지원·경쟁률인 줄의 아래쪽을 돌려준다"""
    for n, g in enumerate(grid[:4]):
        tail = [re.sub(r"\s+", "", c) for c in g[1][-3:]]
        if not g[0] and len(g[1]) > 3 and re.fullmatch(r"(총?모집(인원)?)\|지원(인원)?\|경쟁률", "|".join(tail)):
            return [r[1] for r in grid[n + 1:]]
    return None


def read_titled(rows):
    """위 표의 줄을 (전형명, 모집, 지원, 경쟁률)로 읽는다. '유형 | 전형명 | 세부' 세 층이면 전형명까지로 묶어 더한다"""
    out, sums = [], []
    for row in rows:
        if len(row) < 4:
            continue
        quota, app, ratio = to_int(flat(row[-3])), to_int(flat(row[-2])), to_ratio(flat(row[-1]))
        parts = list(dict.fromkeys(flat(c) for c in row[:-3] if flat(c)))
        if not parts or (quota is None and app is None):
            continue
        rec = {"quota": quota, "app": app, "ratio": ratio}
        if is_subtotal(parts[-1]) or GROUP_RE.fullmatch(parts[-1]):
            sums.append((parts[-1], rec))
            continue
        kind = KIND.search(parts[0]) if len(parts) > 1 else None
        name = "[%s] %s" % (kind.group(0), parts[1]) if kind else parts[0]
        if out and len(parts) > 2 and out[-1]["name"] == name:
            o = out[-1]
            o["quota"], o["app"] = (o["quota"] or 0) + (quota or 0), (o["app"] or 0) + (app or 0)
            o["ratio"] = round(o["app"] / o["quota"], 2) if o["quota"] else None
        else:
            out.append(dict(rec, name=name, group=""))
    return out, sums


def wide_table(hdr_rows, body):
    """전형을 가로로 늘어놓은 표(대구대): 머리글 첫 줄에 전형 이름, 둘째 줄에 모집·지원·경쟁률이 되풀이된다"""
    if len(hdr_rows) < 2:
        return []
    top, low = ([re.sub(r"\s+", "", h) for h in r[1]] for r in hdr_rows[:2])
    if len(top) != len(low):
        return []
    trio = [i for i in range(len(low) - 2) if re.fullmatch(r"모집(인원)?\|지원(인원)?\|경쟁률", "|".join(low[i:i + 3])) and top[i] == top[i + 2]]
    unit = [i for i, h in enumerate(top) if "모집단위" in h]
    college = [i for i, h in enumerate(top) if h in ("대학", "단과대학")]
    if len(trio) < 2 or not unit:
        return []
    out = []
    for i in trio:
        for row, _spanned in body:
            if len(row) != len(top):
                continue
            name = first_line(row[unit[0]])
            quota, app = to_int(flat(row[i])), to_int(flat(row[i + 1]))
            if not name or is_subtotal(name) or (quota is None and app is None):
                continue
            col = first_line(row[college[0]]) if college else ""
            out.append({"type": flat(hdr_rows[0][1][i]), "group": "", "college": "" if col == name else col, "unit": name,
                        "quota": quota, "app": app, "ratio": to_ratio(flat(row[i + 2]))})
    return out


def parse_page(doc):
    doc = strip_noise(doc)
    plain = text_of(doc)
    result = {"asOf": find_asof(plain), "total": None, "types": [], "units": [], "warnings": []}
    totals = []         # (순위, 합계 줄) — 총계가 있으면 소계보다 먼저 쓴다
    unit_totals = {}    # (전형 제목, 정원 구분) → 모집단위 표 끝의 총계 줄
    wide = []           # 가로로 늘어놓은 표에서 읽은 모집단위
    tables = 0

    inner = r"((?:(?!<table\b).)*?)"        # 닫히지 않은 <b> 가 뒤의 표까지 삼키지 않게 제목은 표 앞에서 끊는다
    seq = re.finditer(
        r"(<(h[1-6])\b[^>]*>" + inner + r"</h[1-6]>|<(caption)\b[^>]*>" + inner + r"</caption>"
        r"|<(strong|b)\b[^>]*>" + inner + r"</(?:strong|b)>|<table\b[^>]*>.*?</table>)", doc, re.S | re.I)
    stack = []          # [(level, text)] 오래된→최근

    def push(level, text):
        text = text.strip()
        if not text or len(text) > 120:
            return
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, text))

    for m in seq:
        tok = m.group(0)
        low = tok[:8].lower()
        if not low.startswith("<table"):
            if m.group(2):
                push(int(m.group(2)[1]), text_of(m.group(3)))
            elif m.group(4):
                push(7, text_of(m.group(5)))
            else:
                t = text_of(m.group(7))
                if 2 <= len(t) <= 60:
                    push(6, t)
            continue
        grid = table_grid(tok)
        if not grid:
            continue
        hdr_rows = [g for g in grid if g[0]]
        hdr = hdr_rows[0][1] if hdr_rows else grid[0][1]
        body = [(g[1], g[2]) for g in grid if not g[0]]
        hm = header_map(hdr)
        if hm["quota"] is None or hm["app"] is None:
            titled = titled_type_table(grid)
            if titled is not None:
                found, sums = read_titled(titled)
                result["types"] += found
                totals += [(total_rank(k), v) for k, v in sums if is_subtotal(k) and total_rank(k) < 2]
                continue
            wide += wide_table(hdr_rows, body)
            # 제목 역할만 하는 표(예: '학생부교과(일반전형) 경쟁률 현황' 한 칸짜리)
            cells = [flat(c) for r in grid for c in r[1] if flat(c)]
            if 1 <= len(grid) <= 2 and cells and len(cells[0]) <= 80 and ("경쟁률" in cells[0] or "전형" in cells[0] or GROUP_RE.fullmatch(cells[0])):
                push(6, cells[0])
            continue
        max_sel = hm["maxsel"]
        tables += 1

        if hm["units"]:
            known = [t["name"] for t in result["types"]]
            type_h, sub_h = pick_type_heading(stack, known)
            tname, group = clean_heading(type_h)
            # 정원 구분 소제목: 전형 제목보다 최근에 나온 것
            for lv, tx in reversed(stack):
                hk = heading_kind(tx)
                if hk and hk[0] == "group":
                    if not group:
                        group = hk[1]
                    break
                if tx == type_h:
                    break
            sub_college = ""
            if sub_h:
                hk = heading_kind(sub_h)
                if hk and hk[0] == "type":
                    sub_college = clean_heading(sub_h)[0]
            unit_cols = [i for i in hm["units"] if "모집단위" in hdr[i].replace(" ", "")] or hm["units"]
            for row, spanned in body:
                if len(row) <= max(hm["quota"], hm["app"]):
                    continue
                unit_parts = []
                for i in unit_cols:
                    if i < len(row):
                        v = first_line(row[i])
                        if v and v not in unit_parts:
                            unit_parts.append(v)
                unit = " ".join(unit_parts).strip()
                quota = to_int(flat(row[hm["quota"]]))
                app = to_int(flat(row[hm["app"]]))
                ratio = to_ratio(flat(row[hm["ratio"]])) if hm["ratio"] is not None and hm["ratio"] < len(row) else None
                if is_subtotal(unit):
                    unit_totals[(tname, group, tables)] = {"quota": quota, "app": app, "ratio": ratio}
                    continue
                if not unit or (quota is None and app is None):
                    continue
                if ratio is None and quota and app is not None:
                    ratio = round(app / quota, 2)
                college = first_line(row[hm["college"]]) if hm["college"] is not None and hm["college"] < len(row) else ""
                if college == unit:
                    college = ""
                if not college and sub_college:
                    college = sub_college
                row_type = tname
                row_group = group
                if hm["typeStrict"] is not None and hm["typeStrict"] not in hm["units"] and hm["typeStrict"] < len(row) and flat(row[hm["typeStrict"]]):
                    row_type = flat(row[hm["typeStrict"]])
                    if not college:
                        college = tname
                if hm["gubun"] is not None and hm["gubun"] not in hm["units"] and hm["gubun"] < len(row):
                    gv = flat(row[hm["gubun"]])
                    gm = GROUP_RE.fullmatch(gv) if gv else None
                    if gm:
                        row_group = "정원" + gm.group(1)
                    elif gv and not college and gv != unit:
                        college = gv
                rec = {
                    "type": row_type, "group": row_group, "college": college, "unit": unit,
                    "quota": quota, "app": app, "ratio": ratio, "tb": tables,
                }
                desc = row[unit_cols[0]] if unit_cols and unit_cols[0] < len(row) else ""
                if "\n" in desc:
                    rec["unitNote"] = flat(desc.split("\n", 1)[1])[:120]
                if max_sel or hm["quota"] in spanned:
                    rec["quotaShared"] = True
                    if max_sel and max_sel[0] < len(row) and flat(row[max_sel[0]]):
                        rec["maxSel"] = flat(row[max_sel[0]])
                result["units"].append(rec)
        elif hm["type"] is not None:
            for row, _spanned in body:
                if len(row) <= max(hm["quota"], hm["app"], hm["type"]):
                    continue
                tname = flat(row[hm["type"]])
                quota = to_int(flat(row[hm["quota"]]))
                app = to_int(flat(row[hm["app"]]))
                ratio = to_ratio(flat(row[hm["ratio"]])) if hm["ratio"] is not None and hm["ratio"] < len(row) else None
                if ratio is None and quota and app is not None:
                    ratio = round(app / quota, 2)
                if not tname or (quota is None and app is None and ratio is None):
                    continue
                if is_subtotal(tname):
                    if quota is not None and app is not None:
                        totals.append((total_rank(tname), {"quota": quota, "app": app, "ratio": ratio}))
                    continue
                group = ""
                first = flat(row[0])
                if GROUP_RE.fullmatch(first) and hm["type"] != 0:
                    group = "정원" + GROUP_RE.fullmatch(first).group(1)
                if GROUP_RE.fullmatch(tname):       # '정원 내'·'정원 외' 만 적힌 줄은 전형이 아니라 합계
                    continue
                kind = " ".join(dict.fromkeys(flat(c) for c in row[:hm["type"]] if flat(c) and not GROUP_RE.fullmatch(flat(c)) and flat(c) != tname))
                last = result["types"][-1] if result["types"] else None
                if hm["typeSub"] is not None and kind:
                    tname, kind = "[%s] %s" % (kind, tname), ""
                if hm["typeSub"] is not None and flat(row[hm["typeSub"]]) != flat(row[hm["type"]]) and last and last["name"] == tname:
                    last["quota"], last["app"] = (last["quota"] or 0) + (quota or 0), (last["app"] or 0) + (app or 0)
                    last["ratio"] = round(last["app"] / last["quota"], 2) if last["quota"] else None
                    continue
                result["types"].append({"name": tname, "group": group, "quota": quota, "app": app, "ratio": ratio,
                                        "kind": kind, "strict": hm["typeStrict"] is not None})

    # 낱낱의 전형표('전형명' 열)와 따로 '구분' 열만 있는 표는 유형 합계표이다(공주대) → "sum" 으로 표시해 전형 수·합계에서 뺀다
    if any(t.get("strict") for t in result["types"]):
        for t in result["types"]:
            if t.get("strict") is False:
                t["sum"] = True
    kinds = {id(t): t.pop("kind", "") for t in result["types"]}
    for t in result["types"]:
        t.pop("strict", None)
    # 대학 전체 합계: 총계 → 합계 순으로 먼저 나온 줄. 소계뿐이면 쓰지 않고 전형을 더한다
    totals = sorted((x for x in totals if x[0] < 2), key=lambda x: x[0])
    if totals:
        result["total"] = totals[0][1]
    # 가로로 늘어놓은 표는 따로 모집단위 표가 없는 전형만 쓴다
    have = {simplify(x["type"]) for x in result["units"]}
    result["units"] += [x for x in wide if simplify(x["type"]) not in have]

    # 캠퍼스 합계 행(서울캠퍼스/국제캠퍼스 …)이 전형표에 섞인 경우 → 총계로 쓰고 전형 목록에서 제외
    campus_rows = [t for t in result["types"] if re.search(r"캠퍼스$", t["name"].strip())]
    if campus_rows and len(campus_rows) >= 2:
        q = sum(t["quota"] or 0 for t in campus_rows)
        a = sum(t["app"] or 0 for t in campus_rows)
        if result["total"] is None and q:
            result["total"] = {"quota": q, "app": a, "ratio": round(a / q, 2), "campusSum": True}
        result["types"] = [t for t in result["types"] if t not in campus_rows]
    # 같은 전형명이 여러 번 나오는 경우:
    #  (a) 전체 전형표 뒤에 캠퍼스별 표가 반복(첫 값 = 뒤 값들의 합) → 첫 등장만 유지
    #  (b) 캠퍼스별 표만 있는 페이지(합이 아님) → 모두 유지하되 캠퍼스 순번을 붙여 구분
    groups = {}
    for i, t in enumerate(result["types"]):
        groups.setdefault((t["name"], t["group"]), []).append(i)
    drop, rename = set(), {}
    for k, idxs in groups.items():
        if len(idxs) < 2:
            continue
        first = result["types"][idxs[0]]
        rest = [result["types"][i] for i in idxs[1:]]
        same_sum = first["quota"] is not None and first["quota"] == sum(t["quota"] or 0 for t in rest)
        same_one = len(rest) == 1 and same_sum and first["app"] == rest[0]["app"]   # 전체 표 + 한 캠퍼스에만 있는 전형
        if same_sum and (len(rest) >= 2 or same_one):
            drop.update(idxs[1:])
        else:
            for n, i in enumerate(idxs, 1):
                rename[i] = n
    if drop or rename:
        new = []
        for i, t in enumerate(result["types"]):
            if i in drop:
                continue
            if i in rename:
                kind = kinds.get(id(t))
                t = dict(t)
                t["campusNo"] = rename[i]
                if kind:                    # 무엇으로 갈리는지(캠퍼스 이름 또는 학생부교과·학생부종합 등)
                    t["kind"] = kind
                t["name"] = "%s [캠퍼스%d]" % (t["name"], rename[i])
            new.append(t)
        if drop:
            result["warnings"].append("전형 %d건 중복(전체+캠퍼스별 반복)으로 제외" % len(drop))
        if rename:
            result["warnings"].append("캠퍼스별 동명 전형 %d건에 캠퍼스 순번 표기" % len(rename))
        result["types"] = new

    if not result["types"] and result["units"]:
        agg = {}
        for x in result["units"]:
            k = (x["type"], x["group"])
            a = agg.setdefault(k, {"name": x["type"], "group": x["group"], "quota": 0, "app": 0, "tb": set()})
            a["quota"] += x["quota"] or 0
            a["app"] += x["app"] or 0
            a["tb"].add(x.get("tb"))
        for (name, group), a in agg.items():
            tb = a.pop("tb")
            own = unit_totals.get((name, group, max(tb))) if len(tb) == 1 else None
            rows = [x for x in result["units"] if (x["type"], x["group"]) == (name, group)]
            q0, r0 = rows[0]["quota"], rows[0]["ratio"]
            if own and own["app"] == a["app"] and own["quota"] is not None:     # 여러 단위가 정원 하나를 함께 쓰면 표의 총계를 따른다
                a["quota"] = own["quota"]
            elif len(rows) > 1 and q0 and a["app"] and all((x["quota"], x["ratio"]) == (q0, r0) for x in rows) and round(a["app"] / q0, 2) == r0:
                a["quota"] = q0                 # 모집단위마다 전형 총원을 되풀이해 적은 표(연세대 특수교육대상자)
            a["ratio"] = round(a["app"] / a["quota"], 2) if a["quota"] else None
            a["derived"] = True
        result["types"] = list(agg.values())
    if result["total"] is None and result["types"]:
        q = sum(t["quota"] or 0 for t in result["types"] if not t.get("sum"))
        a = sum(t["app"] or 0 for t in result["types"] if not t.get("sum"))
        result["total"] = {"quota": q, "app": a, "ratio": round(a / q, 2) if q else None, "derived": True}
    if not result["types"] and not result["units"]:
        result["warnings"].append("표를 찾지 못했습니다")
    return result

# ---------------------------------------------------------------- 실행

def load_json(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, obj, compact=False):
    if os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        if compact:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(obj, f, ensure_ascii=False, indent=1)


def collect_one(u, year):
    url = (u.get("ratio") or {}).get(str(year))
    rec = {"id": u["id"], "name": u["name"], "url": url, "ok": False}
    if not url:
        rec["error"] = "경쟁률 페이지 링크 없음"
        return rec
    rec["vendor"] = "jinhak" if "jinhakapply" in url else ("uway" if "uwayapply" in url else "own")
    try:
        doc = fetch(url)
        parsed = parse_page(doc)
        rec.update(parsed)
        rec["ok"] = bool(parsed["types"] or parsed["units"])
        if not rec["ok"]:
            rec["error"] = "; ".join(parsed["warnings"]) or "파싱 결과 없음"
        # 페이지 제목에 대학명이 없으면 링크 오류 가능성 → 경고 표시(수집은 유지)
        tm = re.search(r"<title[^>]*>(.*?)</title>", doc, re.S | re.I)
        title = text_of(tm.group(1)) if tm else ""
        rec["pageTitle"] = title[:60]
        stem = re.sub(r"\(.*?\)|대학교|학교|국립|\s", "", u["name"])[:3]
        if stem and title and stem not in title.replace(" ", ""):
            rec["nameWarning"] = "페이지 제목 '%s' 에 대학명이 없음(링크 확인 필요)" % title[:30]
            rec.setdefault("warnings", []).append(rec["nameWarning"])
    except Exception as e:  # noqa
        rec["error"] = str(e)
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, default=2027)
    ap.add_argument("--final", type=int, help="지정 학년도 최종 경쟁률을 1회 수집해 data/final{year}.json 저장")
    ap.add_argument("--only", help="쉼표로 구분한 대학 id")
    ap.add_argument("--vendor", help="경쟁률 페이지 호스트 필터 (예: jinhakapply)")
    ap.add_argument("--out", help="결과를 이 파일에만 저장(피드용). latest/history 는 건드리지 않음")
    ap.add_argument("--feed", help="다른 곳(내 PC 등)에서 수집한 피드 JSON 경로 또는 URL. 더 새로운 기록으로 병합")
    ap.add_argument("--feed-out", help="전체 수집 후 일부(--feed-vendor)만 추려 이 파일에도 저장(피드 업로드용)")
    ap.add_argument("--feed-vendor", default="jinhakapply", help="--feed-out 에 담을 페이지 호스트 (기본 jinhakapply)")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    unis = load_json(os.path.join(ROOT, "universities.json"), [])
    if args.only:
        keep = set(args.only.split(","))
        unis = [u for u in unis if u["id"] in keep]
    if args.vendor:
        unis = [u for u in unis if args.vendor in ((u.get("ratio") or {}).get(str(args.final or args.year)) or "")]

    year = args.final or args.year
    started = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))   # 한국 시간(러너는 UTC)
    # 별도 수집기(예: 서울대 PDF → snu_collect.py)가 남긴 기록: data/extra/*.json (대학명으로 대응)
    extra = {}
    if not args.final:
        for f in sorted(os.listdir(os.path.join(DATA, "extra"))) if os.path.isdir(os.path.join(DATA, "extra")) else []:
            if f.endswith(".json"):
                r = load_json(os.path.join(DATA, "extra", f), {})
                if r.get("name"):
                    extra[r["name"]] = r
    print("[%s] %d개교 %d학년도 수집 시작%s" % (started.strftime("%H:%M:%S"), len(unis), year,
                                           (" (별도 수집 %d)" % len(extra)) if extra else ""))

    def collect_or_extra(u):
        r = extra.get(u["name"])
        if r is not None:
            rec = dict(r)
            rec["id"] = u["id"]
            rec.setdefault("url", (u.get("ratio") or {}).get(str(year)))
            return rec
        return collect_one(u, year)
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        recs = list(ex.map(collect_or_extra, unis))

    ok = [r for r in recs if r["ok"]]
    for r in recs:
        if r["ok"]:
            t = r["total"] or {}
            print("  OK  %-16s 기준 %s  전형 %2d  모집단위 %4d  총 %s/%s (%s)" % (
                r["name"], r.get("asOf") or "-", len(r["types"]), len(r["units"]),
                t.get("app"), t.get("quota"), t.get("ratio")))
        else:
            print("  --  %-16s %s" % (r["name"], r.get("error")))
    print("성공 %d / %d" % (len(ok), len(recs)))

    now_iso = started.strftime("%Y-%m-%dT%H:%M")
    # 대학 목록(id↔이름) 버전: 목록이 바뀌면 이전 상태(latest/history)를 이어 쓰지 않는다
    import hashlib
    uver = hashlib.sha1("|".join(u["id"] + ":" + u["name"] for u in load_json(os.path.join(ROOT, "universities.json"), [])).encode("utf-8")).hexdigest()[:10]
    payload = {"collectedAt": now_iso, "year": year, "uver": uver, "universities": {r["id"]: r for r in recs}}

    if args.final:
        save_json(os.path.join(DATA, "final%d.json" % year), payload)
        print("저장: data/final%d.json" % year)
        return

    if args.out:
        # 피드 모드: 이 결과만 파일로 남긴다(다른 머신의 워크플로가 --feed 로 병합)
        save_json(args.out, payload, compact=True)
        print("저장: %s (피드, %d개교)" % (args.out, len(ok)))
        return

    if args.feed:
        # 외부 피드 병합: 이번 수집이 실패했거나 피드가 더 최신이면 피드 기록을 사용
        try:
            if re.match(r"https?://", args.feed):
                feed = json.loads(fetch(args.feed + ("&" if "?" in args.feed else "?") + "nocache=%d" % int(time.time())))
            else:
                feed = load_json(args.feed, {})
        except Exception as e:  # noqa
            feed = {}
            print("피드 읽기 실패: %s" % e)
        fu = feed.get("universities", {}) if isinstance(feed, dict) else {}
        merged = 0
        for i, r in enumerate(recs):
            f = fu.get(r["id"])
            if not (f and f.get("ok")):
                continue
            if f.get("name") != r["name"]:   # 대학 목록 번호가 바뀐 옛 피드 → 무시
                continue
            newer = (not r["ok"]) or ((f.get("asOf") or "") > (r.get("asOf") or "")) or (f.get("asOf") == r.get("asOf") and not r["ok"])
            if newer:
                f = dict(f)
                f["source"] = "feed"
                f["feedCollectedAt"] = feed.get("collectedAt")
                # 피드가 오래됐으면(PC 꺼짐 등) 직전 자료 유지와 같은 표시
                try:
                    age_h = (dt.datetime.strptime(now_iso, "%Y-%m-%dT%H:%M") - dt.datetime.strptime(feed.get("collectedAt", now_iso), "%Y-%m-%dT%H:%M")).total_seconds() / 3600
                except ValueError:
                    age_h = 0
                if age_h > 1.5:
                    f["stale"] = True
                    f["staleSince"] = feed.get("collectedAt")
                    f["staleError"] = "국내 PC 피드가 %.0f시간 전 것(PC 꺼짐·절전)" % age_h
                recs[i] = f
                merged += 1
        ok = [r for r in recs if r["ok"]]
        payload["universities"] = {r["id"]: r for r in recs}
        print("피드 병합: %d개교 (피드 수집시각 %s) → 성공 %d / %d" % (merged, feed.get("collectedAt"), len(ok), len(recs)))

    # 직전 수집분과 비교해 모집단위별 이전 지원인원(prevApp) 기록
    prev = load_json(os.path.join(DATA, "latest.json"), {})
    if prev and prev.get("uver") != uver:
        print("이전 latest.json 의 대학 목록 버전이 달라 무시합니다 (%s → %s)" % (prev.get("uver"), uver))
        prev = {}
    prev_unis = prev.get("universities", {})
    # 이번에 실패(차단·일시 오류)한 대학은 직전 성공분을 유지하고 stale 표시
    for i, r in enumerate(recs):
        p = prev_unis.get(r["id"])
        if not r["ok"] and r.get("url") and p and p.get("ok"):
            kept = dict(p)
            kept["stale"] = True
            kept["staleError"] = r.get("error")
            kept["staleSince"] = kept.get("staleSince") or now_iso
            recs[i] = kept
            print("  ~~  %-16s 직전 수집분 유지 (%s)" % (r["name"], r.get("error")))
    payload["universities"] = {r["id"]: r for r in recs}
    for r in recs:
        p = prev_unis.get(r["id"])
        if not (r["ok"] and p and p.get("ok")) or r.get("stale"):
            continue
        r["prevAsOf"] = p.get("asOf")
        pm = {(x["type"], x["group"], x["unit"]): x["app"] for x in p.get("units", [])}
        for x in r["units"]:
            key = (x["type"], x["group"], x["unit"])
            if key in pm:
                x["prevApp"] = pm[key]
        ptm = {(x["name"], x["group"]): x["app"] for x in p.get("types", [])}
        for x in r["types"]:
            if (x["name"], x["group"]) in ptm:
                x["prevApp"] = ptm[(x["name"], x["group"])]

    # 추이 기록(대학별 총계, asOf 기준 중복 제거)
    hist = load_json(os.path.join(DATA, "history.json"), {})
    if hist and hist.get("_uver") != uver:
        print("이전 history.json 의 대학 목록 버전이 달라 새로 시작합니다")
        hist = {}
    hist["_uver"] = uver
    for r in ok:
        t = r["total"] or {}
        stamp = r.get("asOf") or now_iso
        arr = hist.setdefault(r["id"], [])
        if arr and arr[-1]["t"] == stamp:
            arr[-1] = {"t": stamp, "app": t.get("app"), "quota": t.get("quota"), "ratio": t.get("ratio")}
        else:
            arr.append({"t": stamp, "app": t.get("app"), "quota": t.get("quota"), "ratio": t.get("ratio")})

    save_json(os.path.join(DATA, "latest.json"), payload)
    save_json(os.path.join(DATA, "history.json"), hist)
    snap = os.path.join(SNAP, "%d_%s.json" % (year, started.strftime("%Y%m%d_%H%M")))
    save_json(snap, payload, compact=True)
    print("저장: data/latest.json, data/history.json, %s" % os.path.relpath(snap, ROOT))

    if args.feed_out:
        # 전체 수집분 중 지정 호스트(진학어플라이 등)만 추려 피드 파일로 저장
        sub = {k: v for k, v in payload["universities"].items()
               if not v.get("stale") and ((v.get("url") and args.feed_vendor in v["url"]) or v.get("source") == "pdf" or v.get("vendor") == "own")}
        save_json(args.feed_out, {"collectedAt": now_iso, "year": year, "uver": uver, "universities": sub}, compact=True)
        print("저장: %s (피드, %d개교)" % (args.feed_out, sum(1 for v in sub.values() if v.get("ok"))))


if __name__ == "__main__":
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    main()
