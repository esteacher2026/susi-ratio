#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
2027 수시 경쟁률 상황판 빌드
- universities.json + data/latest.json + data/history.json + data/final2026.json(있으면)
  → template.html 에 JSON 을 심어 2027susi-ratio.html 단일 파일 생성
- 전형·모집단위와 작년 값은 linking.py 의 규칙으로 잇는다(이름이 바뀐 전형은 data/type_links.json)
- 사용: python build.py   (수집 후 실행)
"""
import collections
import copy
import datetime as dt
import json
import os
import re
import sys

from linking import CAMPUS_HEAD, campus_no, link_timeline, link_types, link_units, map_units, norm, type_key  # noqa: F401  (norm 은 보고서 작업에서도 쓴다)

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
DOCS = os.path.join(ROOT, "docs")               # GitHub Pages 배포 폴더 (index.html + data.json)
OUT_EMBED = os.path.join(ROOT, "2027susi-ratio.html")   # 오프라인용 단일 파일(--embed)
REGION_ORDER = ["충남", "대전", "세종", "충북", "서울", "경기", "인천", "강원", "대구", "경북", "부산", "울산", "경남", "광주", "전남", "전북", "제주"]


def load(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def category(type_name):
    n = str(type_name or "")
    if "논술" in n:
        return "논술"
    if any(k in n for k in ("실기", "특기", "실적")):
        return "실기·특기"
    if any(k in n for k in ("종합", "학종", "서류", "면접")):
        return "학생부종합"
    if any(k in n for k in ("교과", "학생부우수", "일반", "지역인재", "지역학생", "추천")):
        return "학생부교과"
    return "기타"


def label(t):
    """이름이 같아 [캠퍼스n] 을 붙인 전형을 무엇으로 갈리는지(캠퍼스 이름, 학생부교과·학생부종합 등)로 바꿔 적는다"""
    if t.get("kind") and campus_no(t["name"]):
        return re.sub(r"\[캠퍼스\d+\]$", "[%s]" % t["kind"], t["name"])
    return None


TRACKS = "세부 전형 표의 합"      # 전형표에는 한 줄, 모집단위 표에는 세부 전형마다 따로 적은 곳(건양대 의학과)


def attach_units(item):
    """모집단위마다 전형 이름을 전형표의 이름으로 맞춘다. 반환: (유형 합계 줄을 뺀 전형 목록, {전형 번호: 모집단위 줄})"""
    T, groups = map_units(item["types"], item["units"])
    for t in item["types"]:
        t.pop("fin", None)              # 옛 상태 파일에는 앞선 빌드가 붙인 값이 남아 있다
        lb = label(t)
        if lb:
            t["label"] = lb
        t["cat"] = category(lb or t["name"])
    units_of = collections.defaultdict(list)
    for g in groups:
        t = T[g["t"]] if g["t"] is not None else None
        for x in g["rows"]:
            for k in ("typeRaw", "track", "campus", "finRatio", "finApp", "tl"):
                x.pop(k, None)
            x["type"] = t["name"] if t else g["head"]
            if x["type"] != g["head"]:
                x["typeRaw"] = g["head"]
            if t:
                x["group"] = t.get("group") or x.get("group") or ""
                units_of[g["t"]].append(x)
            x["cat"] = t["cat"] if t else category(g["head"])
            if g["how"] == TRACKS:
                x["track"], x["cat"] = g["head"], category(g["head"])
            elif t and CAMPUS_HEAD.match(g["head"]) and not campus_no(t["name"]) and "캠퍼스" not in t["name"]:
                x["campus"] = CAMPUS_HEAD.match(g["head"]).group(0).strip()     # 전형표에는 캠퍼스를 묶어 한 줄(경희대)
    return T, units_of


def attach_final(item, T, units_of, fin, table, renamed):
    """작년 최종(fin)을 같은 전형, 그 안의 같은 모집단위에만 붙인다. 반환: {올해 전형 번호: 작년 전형 이름}"""
    if not (fin and fin.get("ok")) or fin.get("notFinal"):      # notFinal: 마감 전 시각에 멈춘 쪽
        return {}
    F, groups = map_units(copy.deepcopy(fin.get("types", [])), copy.deepcopy(fin.get("units", [])))
    old_units = collections.defaultdict(lambda: collections.defaultdict(list))      # {작년 전형 번호: {세부 전형: 모집단위 줄}}
    for g in groups:
        if g["t"] is not None:
            old_units[g["t"]][type_key(g["head"]) if g["how"] == TRACKS else ""] += g["rows"]
    log = []
    pairs = link_types(T, F, table, log)
    tracks = {x["track"] for xs in units_of.values() for x in xs if x.get("track")}
    for a, b in log:
        if a not in tracks:
            print("  type_links.json 확인: %s %s ← %s 를 찾지 못함" % (item["name"], a, b))
    for j, k in pairs.items():
        f = F[k]
        T[j]["fin"] = {"quota": f.get("quota"), "app": f.get("app"), "ratio": f.get("ratio"), "name": f["name"]}
        new_units = collections.defaultdict(list)
        for x in units_of.get(j, []):
            h = x.get("track")
            new_units[type_key(table.get(h) or h) if h else ""].append(x)
        for h, xs in new_units.items():
            for x, o, _how in link_units(xs, old_units[k].get(h, []), renamed):
                x["finRatio"], x["finApp"], x["finQuota"] = o.get("ratio"), o.get("app"), o.get("quota")
    ft = fin.get("total")
    if ft:
        item["finTotal"] = {"quota": ft.get("quota"), "app": ft.get("app"), "ratio": ft.get("ratio")}
    return {j: F[k]["name"] for j, k in pairs.items()}


# ---------------------------------------------------------------- 엑셀(과거 시점별 경쟁률) 결합

def ubase(name):
    """대학명 → (기본키, 캠퍼스토큰)  예: '고려대학교(세종)' → ('고려대','세종'), '서울과기대' → ('서울과기대','')"""
    name = str(name or "").strip()
    m = re.search(r"\((.*?)\)", name)
    campus = m.group(1) if m else ""
    base = re.sub(r"\(.*?\)", "", name)
    for a, b in (("대학교", "대"), ("학교", ""), ("여자대", "여대"), ("과학기술대", "과기대"), ("외국어대", "외대"),
                 ("기술교육대", "기술교대"), ("교육대", "교대"), ("국립", ""), (" ", "")):
        base = base.replace(a, b)
    return base, campus.replace(" ", "")


CAMPUS_ALIAS = {"국제": "용인", "글로벌": "용인", "메디컬": "인천", "다빈치": "안성", "죽전": "죽전", "강릉원주": "강릉원주"}


def build_univ_alias(unis, excel_names):
    """엑셀 대학명 → 우리 대학 id"""
    by_base = {}
    for u in unis:
        b, c = ubase(u["name"])
        by_base.setdefault(b, []).append((u, c))
    out = {}
    for name in excel_names:
        b, c = ubase(name)
        cands = by_base.get(b) or []
        if not cands:
            continue
        pick = None
        if len(cands) == 1:
            pick = cands[0][0]
        elif c:
            tok = CAMPUS_ALIAS.get(c, c)
            for u, uc in cands:
                if tok in uc or c in uc:
                    pick = u
                    break
        if pick is None:
            for u, uc in cands:
                if not uc or "서울" in uc:
                    pick = u
                    break
        out[name] = (pick or cands[0][0])["id"]
    return out


def attach_timeline(out_unis, linked, renamed, excel_rows):
    """엑셀 시점별 경쟁률(2026·2025 D-3~최종, 3개년 최종)을 모집단위에 붙이고, 못 붙인 행은 참고용 목록으로 반환"""
    alias = build_univ_alias(out_unis, {r["univ"] for r in excel_rows})
    by_id = {u["id"]: u for u in out_unis}
    ref = []
    stats = {"rows": len(excel_rows), "univ_mapped": 0, "attached": 0}
    grouped = collections.OrderedDict()
    for r in excel_rows:
        grouped.setdefault((r["univ"], r["cat"], r["type"]), []).append(r)
    for (exname, _cat, _type), rows in grouped.items():
        uid = alias.get(exname)
        u = by_id.get(uid) if uid else None
        if u:
            stats["univ_mapped"] += len(rows)
        got = {}
        if u and u.get("ok") and u.get("units"):
            T, units_of, old_name = linked[uid]
            got = {id(r): x for x, r in link_timeline(T, units_of, rows, old_name, renamed.get(u["name"]))}
        for r in rows:
            tl = {"t26": r["t26"], "t25": r["t25"], "j26": r["jump26"], "j25": r["jump25"], "fin": r["fin"], "q27": r["quota27"]}
            target = got.get(id(r))
            if target is not None and "tl" not in target:
                target["tl"] = tl
                stats["attached"] += 1
            else:
                ref.append({"u": u["name"] if u else exname, "uid": uid, "r": r["region"], "c": r["cat"], "t": r["type"], "n": r["unit"], "tl": tl})
    return ref, stats


def main():
    unis = load(os.path.join(ROOT, "universities.json"), [])
    latest = load(os.path.join(DATA, "latest.json"), {})
    hist = load(os.path.join(DATA, "history.json"), {})
    fin26 = load(os.path.join(DATA, "final2026.json"), {}).get("universities", {})
    fin25 = load(os.path.join(DATA, "final2025.json"), {}).get("universities", {})
    pairs = load(os.path.join(DATA, "type_links.json"), {})
    links, renamed = pairs.get("links", {}), pairs.get("units", {})
    lu = latest.get("universities", {})

    out_unis, linked = [], {}
    for u in unis:
        rec = lu.get(u["id"], {})
        item = {
            "id": u["id"], "name": u["name"], "region": u["region"], "founder": u["founder"],
            "uniType": u.get("uniType"), "campus": u.get("campus"),
            "uniUrl": u.get("uniUrl"), "admissionUrl": u.get("admissionUrl"),
            "deadline": u.get("deadline"), "links": u.get("ratio", {}),
            "ok": bool(rec.get("ok")), "error": rec.get("error"),
            "asOf": rec.get("asOf"), "prevAsOf": rec.get("prevAsOf"),
            "stale": bool(rec.get("stale")), "staleError": rec.get("staleError"), "staleSince": rec.get("staleSince"),
            "source": rec.get("source"), "final": bool(rec.get("final")),
            "total": rec.get("total"), "types": copy.deepcopy(rec.get("types", [])), "units": copy.deepcopy(rec.get("units", [])),
            "history": [{"t": h["t"], "app": h["app"], "ratio": h["ratio"]} for h in hist.get(u["id"], [])],
        }
        T, units_of = attach_units(item)
        linked[u["id"]] = T, units_of, attach_final(item, T, units_of, fin26.get(u["id"]), links.get(u["name"], {}), renamed.get(u["name"]))
        f25 = fin25.get(u["id"])
        if f25 and f25.get("ok") and f25.get("total"):
            item["fin25Total"] = f25["total"]
        out_unis.append(item)

    # 엑셀(과거 시점별 경쟁률) 결합
    excel_rows = load(os.path.join(DATA, "prior_timeline.json"), [])
    ref, tl_stats = attach_timeline(out_unis, linked, renamed, excel_rows) if excel_rows else ([], {})
    if excel_rows:
        print("시점별 과거자료: %d행 중 대학 매칭 %d, 모집단위 결합 %d, 참고용 %d" % (
            tl_stats["rows"], tl_stats["univ_mapped"], tl_stats["attached"], len(ref)))

    for u in out_unis:                  # 잇는 데만 쓴 값은 화면용 자료에서 뺀다
        for x in u["units"]:
            x.pop("tb", None)
            x.pop("finQuota", None)

    regions = [r for r in REGION_ORDER if any(u["region"] == r for u in out_unis)]
    regions += sorted({u["region"] for u in out_unis} - set(regions))
    payload = {
        "builtAt": dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M"),
        "collectedAt": latest.get("collectedAt"),
        "year": latest.get("year", 2027),
        "regions": regions,
        "universities": out_unis,
        "ref": ref,
        "tlStats": tl_stats,
    }
    js = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    with open(os.path.join(ROOT, "template.html"), encoding="utf-8") as f:
        tpl = f.read()
    if "/*__DATA__*/null" not in tpl:
        raise SystemExit("template.html 에 /*__DATA__*/null 자리표시자가 없습니다")

    # 1) 웹 배포용: docs/index.html (데이터는 data.json 을 fetch) + docs/data.json + 상태 사본
    os.makedirs(os.path.join(DOCS, "state"), exist_ok=True)
    with open(os.path.join(DOCS, "index.html"), "w", encoding="utf-8") as f:
        f.write(tpl)
    with open(os.path.join(DOCS, "data.json"), "w", encoding="utf-8") as f:
        f.write(js)
    for name, obj in (("latest.json", latest), ("history.json", hist)):
        with open(os.path.join(DOCS, "state", name), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    # 보고서 등 정적 파일(reports/*.html)을 배포 폴더로 복사
    rep = os.path.join(ROOT, "reports")
    if os.path.isdir(rep):
        import shutil
        for fn in os.listdir(rep):
            if fn.endswith(".html"):
                shutil.copy(os.path.join(rep, fn), os.path.join(DOCS, fn))
    ok = sum(1 for x in out_unis if x["ok"])
    units = sum(len(x["units"]) for x in out_unis)
    print("빌드 완료: docs/index.html + docs/data.json (%.1f KB) — 대학 %d/%d 수집, 모집단위 %d건, 수집시각 %s" % (
        len(js.encode("utf-8")) / 1024, ok, len(out_unis), units, payload["collectedAt"]))

    # 2) 오프라인용 단일 파일(--embed)
    if "--embed" in sys.argv:
        html = tpl.replace("/*__DATA__*/null", js.replace("</", "<\\/"), 1)
        with open(OUT_EMBED, "w", encoding="utf-8") as f:
            f.write(html)
        print("임베드 완료: %s (%.1f KB)" % (os.path.basename(OUT_EMBED), len(html.encode("utf-8")) / 1024))


if __name__ == "__main__":
    main()
