# -*- coding: utf-8 -*-
"""
표와 표를 잇는 규칙 (build.py 에서 쓴다)
1) map_units      모집단위 표 → 전형표의 전형 (같은 해)
2) link_types     올해 전형 → 작년 전형
3) link_units     같은 전형 안에서 올해 모집단위 → 작년 모집단위
4) link_timeline  교육청 정리표(작년 시점별 경쟁률)의 전형 묶음 → 올해 전형·모집단위
원칙: 이름이 비슷하다는 이유만으로 잇지 않는다. 가릴 수 없으면 잇지 않고 빈칸으로 둔다.
"""
import collections
import re

SQUARE_NOTE = re.compile(r"\[[^\[\]]*(?:%|\d점|단계|없음|반영|바로가기)[^\[\]]*\]")
ROUND_NOTE = re.compile(r"\((?:[^()]|\([^()]*\))*(?:%|\d점|단계|없음|반영|바로가기|상단)(?:[^()]|\([^()]*\))*\)")
CAMPUS_HEAD = re.compile(r"^\S*(?:\([^()]*\)\s*)?캠퍼스\s+(?=\S)")
KINDS = ("학생부교과", "학생부종합", "학생부위주", "실기실적위주", "실기실적", "실기위주", "논술위주")
UNIT_TAG = re.compile(r"[\[【][^\[\]【】]*(?:교직|사범|RISE|앵커|IPP|혁신|WACS|인증|신설|통합선발|학부제|년제)[^\[\]【】]*[\]】]")


# ---------------------------------------------------------------- 이름 비교용 열쇠

def norm(s):
    """전형명·모집단위명 정규화: 괄호종류 통일, 비율 설명 괄호 제거, 공백·기호 제거"""
    s = str(s or "")
    s = re.sub(r"\[[^\]]*(?:%|점|단계|없음|반영)[^\]]*\]", "", s)   # [학생부(교과) 70% + 면접 30%] 류 설명 제거
    s = s.replace("[", "(").replace("]", ")").replace("【", "(").replace("】", ")")
    s = re.sub(r"\([^()]*(?:%|점|단계|없음|반영)[^()]*\)", "", s)   # (교과 100%) 류 설명 제거
    s = re.sub(r"\s+[-–:]\s+.*(?:%|단계).*$", "", s)                  # ' - 교과70% + 면접30%' 류 꼬리 제거
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[·ㆍ\-–_/,.*※:]", "", s)
    s = s.replace("(정원내)", "").replace("(정원외)", "")
    s = s.replace("전형", "")
    return s.lower()


def type_key(name):
    """전형 이름 비교용 열쇠: 공백·기호·'전형'·'경쟁률 현황'·반영 비율 설명·[캠퍼스n] 꼬리만 없앤다.
    정원내·정원외, 숫자·로마자, 괄호 안 이름은 서로 다른 전형을 가르므로 남긴다."""
    s = re.sub(r"\[캠퍼스\d+\]", "", str(name or ""))
    s = re.sub(r"\s*경쟁률\s*(?:현황)?\s*", " ", s)
    s = ROUND_NOTE.sub("", SQUARE_NOTE.sub("", s))
    s = re.sub(r"\s+[-–:]\s+.*(?:%|단계).*$", "", s)
    head = re.split(r"※", s)[0]
    s = head if len(head.strip()) >= 2 else s
    s = re.sub(r"[\s·ㆍ•\-–_/,.*※:()\[\]【】「」<>&☞]", "", s)
    return s.replace("전형", "").lower()


def bare_key(k):
    """유형·정원 구분 접두어를 뗀 열쇠(제목과 전형표 가운데 한쪽에만 붙는 대학)"""
    k = re.sub(r"^정원[내외](?=.{2})", "", k)
    for p in KINDS:
        if k.startswith(p) and len(k) > len(p) + 1:
            return k[len(p):]
    return k


def campus_no(name):
    m = re.search(r"\[캠퍼스(\d+)\]$", str(name or "").strip())
    return m.group(1) if m else ""


def unit_key(s):
    return norm(str(s).replace("[실기]", ""))


def loose_key(s):
    """해마다 달라지는 꼬리표(교직·사업단·인증·주간·장학금 안내)와 괄호·기호를 뗀 모집단위 이름"""
    s = UNIT_TAG.sub("", str(s).replace("[실기]", "").replace("㈜", "(주)"))
    s = re.sub(r"\s(?:\+\d+명 증원|신설|(?:RISE|앵커)사업)(?=\s|$)", "", s)
    s = re.sub(r"\s/\s*.*(?:장학금|지급).*$", "", s)
    s = re.sub(r"\((?:주|주간|교직|일반학생|교과우수자)\)", "", s)
    s = re.sub(r"(?:^|(?<=[\s)\]]))교직(?=\s|$)", "", s)
    s = re.sub(r"[\s·ㆍ•\-–_/,.*※:()\[\]▲△◆◇●○◎■□☆★]", "", s)
    return s.lower()


# ---------------------------------------------------------------- 1) 모집단위 표 → 전형

def sums(rows):
    """(지원 합, 모집 합, 정원을 함께 쓰는 줄은 한 번만 센 모집 합). 세부 내역 줄(detail)은 뺀다"""
    rows = [x for x in rows if not x.get("detail")]
    return (sum(x.get("app") or 0 for x in rows), sum(x.get("quota") or 0 for x in rows),
            sum(x.get("quota") or 0 for x in rows if not x.get("quotaShared")))


def split_table(rows, parts):
    """한 표에 여러 캠퍼스 전형이 이어져 있으면 전형마다의 (지원, 모집) 합에 맞게 나눈다.
    두 갈래일 때는 앞뒤로 한 줄씩 자리가 섞여 있어도(중앙대) 나누되, 나누는 방법이 하나뿐일 때만 쓴다."""
    want = [((t.get("app") or 0), (t.get("quota") or 0)) for t in parts]
    val = [((x.get("app") or 0), 0 if x.get("quotaShared") else (x.get("quota") or 0)) for x in rows]
    out, i = [], 0
    for w in want:
        a = q = 0
        j = i
        while j < len(val) and (a, q) != w:
            a, q, j = a + val[j][0], q + val[j][1], j + 1
        if (a, q) != w:
            break
        out.append(list(range(i, j)))
        i = j
    if len(out) == len(want):
        out[-1] += [k for k in range(i, len(val))]
        return out if not any(v[0] for v in val[i:]) else None
    if len(want) != 2 or tuple(map(sum, zip(*val))) != tuple(map(sum, zip(*want))):
        return None
    found = {}
    pa = pq = 0
    for n in range(1, len(val)):
        pa, pq = pa + val[n - 1][0], pq + val[n - 1][1]
        da, dq = pa - want[0][0], pq - want[0][1]
        tail = {}
        for k in range(n, len(val)):
            tail.setdefault(val[k], []).append(k)
        moves = [(None, k) for k in tail.get((-da, -dq), [])] + [(j, None) for j in range(n) if val[j] == (da, dq)]
        moves += [(j, k) for j in range(n) for k in tail.get((val[j][0] - da, val[j][1] - dq), [])]
        for j, k in moves:
            first = frozenset((set(range(n)) - {j}) | ({k} if k is not None else set()))
            found.setdefault(first, (j is not None) + (k is not None))
    best = [f for f, c in found.items() if c == min(found.values())]
    if len(best) != 1:
        return None
    return [sorted(best[0]), [k for k in range(len(val)) if k not in best[0]]]


def map_units(types, units):
    """모집단위 표마다 어느 전형의 표인지 찾는다. 이름이 같은 전형을 먼저 보고, 겹치거나 이름이 다르면 모집·지원 합으로 가린다.
    끝까지 가릴 수 없는 표는 잇지 않는다. 반환: (유형 합계 줄을 뺀 전형 목록, 표 묶음 [{head, group, rows, t(전형 번호 또는 None)}])"""
    T = [t for t in types if not t.get("sum")]
    groups = collections.OrderedDict()
    for x in units:
        groups.setdefault((x.get("typeRaw") or x["type"], x.get("group") or "", x.get("tb")), []).append(x)
    TK = [type_key(t["name"]) for t in T]
    TB = [bare_key(k) for k in TK]
    G = []
    for (head, grp, tb), rows in groups.items():
        a, q, once = sums(rows)
        camp = type_key(CAMPUS_HEAD.sub("", head))
        G.append({"head": head, "group": grp, "tb": tb, "rows": rows, "k": type_key(head), "c": camp, "b": bare_key(camp),
                  "a": a, "q": q, "once": once, "t": None, "how": None})
    used = set()

    def ok_group(g, t):
        return not g["group"] or not t.get("group") or g["group"] == t["group"]

    def fits(g, t):
        return g["a"] == (t.get("app") or 0)

    def full(g, t):
        return fits(g, t) and (t.get("quota") or 0) in (g["q"], g["once"])

    def link(g, i, how):
        g["t"], g["how"] = i, how
        used.add(i)

    def named(g, lv, strict=True):
        """이름이 같은 전형 번호. lv 0: 제목 그대로, 1: 캠퍼스 이름을 떼고, 2: 유형 접두어까지 떼고"""
        gk, tk = (g["k"], TK) if lv == 0 else (g["c"], TK) if lv == 1 else (g["b"], TB)
        return [i for i, t in enumerate(T) if gk and tk[i] == gk and (not strict or ok_group(g, t))]

    for lv in (0, 1, 2):
        # 이름이 같고 합도 같은 전형 → 이름이 같은 전형도 표도 하나뿐이면 합이 달라도(정원을 함께 쓰는 표) 잇는다
        for test in (full, fits):
            for g in G:
                if g["t"] is None:
                    c = [i for i in named(g, lv) if i not in used and test(g, T[i])]
                    if c:
                        link(g, c[0], "이름+합")
        for g in G:
            if g["t"] is None:
                c = [i for i in named(g, lv) if i not in used]
                if len(c) == 1 and not [h for h in G if h is not g and h["t"] is None and c[0] in named(h, lv)]:
                    link(g, c[0], "이름")
        # 캠퍼스마다 표가 나뉘고 전형은 한 줄(경희대)
        for i, t in enumerate(T):
            gs = [g for g in G if i not in used and g["t"] is None and i in named(g, lv)]
            if len(gs) > 1 and sum(g["a"] for g in gs) == (t.get("app") or 0):
                for g in gs:
                    link(g, i, "표 여러 개의 합")
        # 한 표에 캠퍼스별 전형이 이어짐(중앙대·한국외대)
        for g in list(G):
            c = [i for i in named(g, lv) if i not in used] if g["t"] is None else []
            parts = split_table(g["rows"], [T[i] for i in c]) if len(c) > 1 else None
            if parts:
                pos = G.index(g)
                G[pos:pos + 1] = [dict(g, rows=[g["rows"][n] for n in p], t=i, how="표 하나를 나눔") for i, p in zip(c, parts)]
                used.update(c)
    # 이름이 같고 합도 같은데 정원 구분 표시만 다른 전형
    for g in G:
        if g["t"] is None:
            c = [i for i in named(g, 2, False) if i not in used and full(g, T[i])]
            if len(c) == 1:
                link(g, c[0], "이름+합(정원 표시 다름)")
    # 제목이 없거나 달리 적힌 표: 아직 표가 없는 전형 가운데 이름이 서로를 품고 합이 같은 것 → 합이 같은 전형이 하나뿐인 것
    for need in (True, False):
        for g in G:
            if g["t"] is None and (g["a"] or need):
                c = [i for i, t in enumerate(T) if i not in used and ok_group(g, t) and full(g, t)]
                if not c and (g["a"] >= 20 or (need and g["a"])):
                    c = [i for i, t in enumerate(T) if i not in used and ok_group(g, t) and fits(g, t)]
                if need:
                    c = [i for i in c if len(TB[i]) >= 2 and len(g["b"]) >= 2 and (TB[i] in g["b"] or g["b"] in TB[i])]
                if len(c) == 1:
                    link(g, c[0], "이름 일부+합" if need else "합")
    # 한 표에 세부 전형이 섞여 있고 전형표에는 한 줄(건양대 의학과)
    by_tb = collections.defaultdict(list)
    for g in G:
        by_tb[g["tb"]].append(g)
    for tb, gs in by_tb.items():
        if tb is not None and len(gs) > 1 and all(g["t"] is None for g in gs):
            c = [i for i, t in enumerate(T) if i not in used and sum(g["a"] for g in gs) == (t.get("app") or 0) > 0 and sum(g["q"] for g in gs) == t.get("quota")]
            if len(c) == 1:
                for g in gs:
                    link(g, c[0], "세부 전형 표의 합")
    return T, G


# ---------------------------------------------------------------- 2) 올해 전형 → 작년 전형

def link_types(T, F, table, log=None):
    """올해 전형 번호 → 작년 전형 번호. 이름이 같을 때만 잇고, 이름이 바뀐 전형은 data/type_links.json 에 적힌 짝(table)만 쓴다"""
    def key(name):
        return type_key(name), campus_no(name)

    def grp(t):
        return t.get("group") or ""
    ft, tt = collections.defaultdict(list), collections.defaultdict(list)
    for i, t in enumerate(F):
        ft[key(t["name"])].append(i)
    for i, t in enumerate(T):
        tt[key(t["name"])].append(i)
        if grp(t):
            tt[key(grp(t) + " " + t["name"])].append(i)
    out, used, off = {}, set(), set()
    for a, b in table.items():
        ia = tt.get(key(a), [])
        ib = ft.get(key(b), []) if b else []
        if len(ia) > 1 and ib:
            ia = [i for i in ia if grp(T[i]) == grp(F[ib[0]])] or ia
        if len(ib) > 1 and len(ia) == 1:
            ib = [i for i in ib if grp(F[i]) == grp(T[ia[0]])] or ib
        if len(ia) != 1 or (b and len(ib) != 1):
            if log is not None:
                log.append((a, b))
            continue
        off.add(ia[0])
        if b:
            out[ia[0]] = ib[0]
            used.add(ib[0])
    # 이름·정원 구분·캠퍼스가 모두 같은 전형
    new, old = collections.defaultdict(list), collections.defaultdict(list)
    for i, t in enumerate(T):
        if i not in off:
            new[(key(t["name"]), grp(t))].append(i)
    for i, t in enumerate(F):
        if i not in used:
            old[(key(t["name"]), grp(t))].append(i)
    for k, js in new.items():
        if len(js) == len(old.get(k, [])) == 1:
            out[js[0]] = old[k][0]
            used.add(old[k][0])
            off.add(js[0])
    # 정원 구분 표시나 캠퍼스 번호가 한쪽에만 있는 것: 이름이 같은 전형이 두 해 모두 하나뿐일 때
    new, old = collections.defaultdict(list), collections.defaultdict(list)
    for i, t in enumerate(T):
        new[type_key(t["name"])].append(i)
    for i, t in enumerate(F):
        old[type_key(t["name"])].append(i)
    for k, js in new.items():
        fs = old.get(k, [])
        if len(js) == len(fs) == 1 and js[0] not in off and fs[0] not in used:
            a, b = grp(T[js[0]]), grp(F[fs[0]])
            if not a or not b or a == b:
                out[js[0]] = fs[0]
                used.add(fs[0])
                off.add(js[0])
    return out


# ---------------------------------------------------------------- 3) 같은 전형 안에서 모집단위 잇기

def link_units(new, old, renamed=None):
    """반환 [(올해 줄, 작년 줄, 근거)]. renamed: 이름만 바뀐 모집단위 {올해 이름: 작년 이름}"""
    out, left, rest, renamed = [], list(new), list(old), renamed or {}
    for how, key in (("같은 이름", unit_key), ("꼬리표만 다름", loose_key)):
        a, b = collections.defaultdict(list), collections.defaultdict(list)
        for x in left:
            a[key(renamed.get(x["unit"], x["unit"]))].append(x)
        for x in rest:
            b[key(x["unit"])].append(x)
        done = set()
        for k, xs in a.items():
            if k and len(xs) == len(b.get(k, [])):
                for x, o in zip(xs, b[k]):
                    out.append((x, o, how))
                    done |= {id(x), id(o)}
        left, rest = [x for x in left if id(x) not in done], [x for x in rest if id(x) not in done]
    # 한쪽 이름이 다른 쪽 이름의 앞부분이고 그런 짝이 서로 하나뿐일 때(주·야간이 다르면 잇지 않는다)
    ka, kb = [loose_key(x["unit"]) for x in left], [loose_key(x["unit"]) for x in rest]

    def night(k):
        return "야간" in k or k.endswith("야")

    def pre(p, q):
        return len(min(p, q, key=len)) >= 3 and (p.startswith(q) or q.startswith(p)) and night(p) == night(q)
    for i, x in enumerate(left):
        c = [j for j in range(len(rest)) if pre(ka[i], kb[j])]
        if len(c) == 1 and sum(pre(p, kb[c[0]]) for p in ka) == 1:
            out.append((x, rest[c[0]], "앞부분 같음"))
    done = {id(v) for r in out for v in r[:2]}
    left, rest = [x for x in left if id(x) not in done], [x for x in rest if id(x) not in done]
    # 학과·학부·전공만 바뀌고 모집인원도 비슷한 단위

    def stem(x):
        return re.sub(r"(?:학과|학부|전공|과|부)$", "", loose_key(re.sub(r"\([^()]*\)$", "", x["unit"])))
    a, b = collections.defaultdict(list), collections.defaultdict(list)
    for x in left:
        a[stem(x)].append(x)
    for x in rest:
        b[stem(x)].append(x)
    for k, xs in a.items():
        if len(k) >= 2 and len(xs) == len(b.get(k, [])) == 1 and "(" not in xs[0]["unit"] + b[k][0]["unit"]:
            q, p = xs[0].get("quota") or 0, b[k][0].get("quota") or 0
            if q and p and 0.7 <= q / p <= 1.43:
                out.append((xs[0], b[k][0], "학과·학부만 바뀜"))
    return out


# ---------------------------------------------------------------- 4) 교육청 정리표 → 올해 전형·모집단위

def same_final(x, row):
    """모집단위의 작년 최종과 정리표의 작년 최종을 견준다: True 같음(지원자 한 명 차이까지), False 다름, None 견줄 값 없음"""
    a, b = x.get("finRatio"), (row.get("fin") or [None])[0]
    if a is None or b is None:
        return None
    return abs(a - b) < 0.02 or abs(a - b) * (x.get("finQuota") or 0) < 1.5


def link_timeline(T, units_of, rows, old_name, renamed=None):
    """정리표에서 전형 이름이 같은 묶음(rows)이 올해 어느 전형인지 모집단위마다의 올해 모집인원·작년 최종 경쟁률로 고른다.
    T: 올해 전형, units_of: 전형 번호 → 모집단위 줄, old_name: 전형 번호 → 작년 전형 이름, renamed: 이름만 바뀐 모집단위 {올해: 작년}
    반환 [(모집단위 줄, 정리표 줄)]"""
    me = [{"unit": r["unit"], "quota": int(r["quota27"]) if r.get("quota27") is not None else None, "row": r} for r in rows]
    want = bare_key(type_key(rows[0]["type"]))
    cand = {}
    for j, xs in units_of.items():
        good, q, f, diff = [], 0, 0, 0
        for a, x, _how in link_units(me, [x for x in xs if not x.get("detail")], {v: k for k, v in (renamed or {}).items()}):
            eq = a["quota"] is not None and x.get("quota") == a["quota"]
            fin = same_final(x, a["row"])
            q, f, diff = q + eq, f + (fin is True), diff + (fin is False)
            good.append((a, x, eq, fin))
        if not good or diff > f:            # 작년 값이 다른 전형
            continue
        names = [bare_key(type_key(n)) for n in (T[j]["name"], old_name.get(j)) if n]
        cand[j] = {"n": len(good), "ev": q + 2 * f, "f": f, "good": good, "same": want in names,
                   "part": any(len(min(want, n, key=len)) >= 2 and (want in n or n in want) for n in names)}
    order = sorted(cand, key=lambda j: -(cand[j]["ev"] + (0.5 if cand[j]["same"] else 0.25 if cand[j]["part"] else 0)))
    if not order:
        return []
    top, second = cand[order[0]], cand[order[1]]["ev"] if len(order) > 1 else 0
    if top["ev"] < 0.5 * top["n"] or not (top["same"] or top["part"] or (top["ev"] >= 3 and top["ev"] >= 2 * second)):
        return []
    key = type_key(T[order[0]]["name"])
    pick = [order[0]] + [j for j in order[1:] if type_key(T[j]["name"]) == key or (cand[j]["part"] and cand[j]["f"] >= 0.5 * cand[j]["n"])]
    got = collections.defaultdict(list)
    for j in pick:
        for a, x, eq, fin in cand[j]["good"]:
            if fin is not False and (j == order[0] or eq or fin):      # 두 번째 전형부터는 수치가 맞는 줄만
                got[id(a)].append((2 * (fin is True) + eq, x, a["row"]))
    out = []
    for c in got.values():
        c.sort(key=lambda z: -z[0])
        if len(c) == 1 or c[0][0] > c[1][0]:
            out.append((c[0][1], c[0][2]))
    return out
