"""공공기관 전산직 채용공고 수집기 (GitHub Actions용, 외부 패키지 불필요)

- 잡알리오:  재정경제부_공공기관 채용정보 조회서비스 (data.go.kr 15125273)
- 나라일터:  인사혁신처_공공취업정보 조회 서비스   (data.go.kr 15156780)
결과는 jobs.json에 저장한다. 인증키는 환경변수 DATA_GO_KR_KEY로만 받고, 출력하지 않는다.
"""
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

BASE = os.environ.get("API_BASE", "https://apis.data.go.kr")
OUT = os.environ.get("OUT_FILE", "jobs.json")
KST = dt.timezone(dt.timedelta(hours=9))
TODAY = dt.datetime.now(KST).date()

SOURCES = ["잡알리오"]  # 나라일터도 쓰려면 활용신청 후 ["잡알리오", "나라일터"]로 바꾼다
NCS_IT = "R600020"  # 정보통신. 코드 정의서로 확인할 것
TITLE_WORDS = ["전산", "정보보안", "정보보호", "정보화", "정보시스템", "ICT", "데이터"]
IT_RE = re.compile(r"전산|정보\s*(보안|보호|화|시스템|통신|기술)|ICT|(?<![A-Za-z])(IT|AI|SW)(?![A-Za-z])|소프트웨어|데이터|사이버|네트워크|클라우드|인공지능|디지털", re.I)
RESULT_RE = re.compile(r"합격자|최종\s*합격|(서류|면접|필기|시험|채용|전형)\s*(전형\s*)?결과|면접\s*(시험\s*)?(일정|안내|계획)|공고\s*취소|채용\s*취소")
NOT_IT_RE = re.compile(r"미화|청소|경비원|조리|운전원|운전직|간호|요양보호|시설관리")
REGULAR_RE = re.compile(r"정규직|무기계약")


class ApiError(Exception):
    pass


def service_key():
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if not key:
        sys.exit("DATA_GO_KR_KEY가 비어 있습니다. 저장소 Settings > Secrets and variables > Actions에 등록하세요.")
    return urllib.parse.unquote(key) if "%" in key else key  # Encoding 키를 넣어도 동작


def get(path, params):
    """호출 후 본문을 돌려준다. 주소에 키가 있으므로 오류 메시지에 주소를 넣지 않는다."""
    url = f"{BASE}{path}?{urllib.parse.urlencode({'serviceKey': service_key(), **params})}"
    last = ""
    for attempt in range(3):
        if attempt:
            time.sleep(3 * attempt)
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in (401, 403):
                raise ApiError(f"{last}: 활용신청 승인 여부와 인증키를 확인하세요 (승인 직후에는 1시간쯤 걸릴 수 있음)") from None
            if e.code == 429:
                raise ApiError(f"{last}: 호출 한도를 넘었습니다") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = type(e).__name__
    raise ApiError(f"연결 실패 ({last})")


def gateway_error(body):
    """인증키 오류 등은 HTTP 200에 XML로 오기도 한다."""
    m = re.search(r"<(returnAuthMsg|returnReasonCode|errMsg|resultMsg)>([^<]*)<", body)
    return m.group(2)[:120] if m else "예상하지 못한 응답 형식"


def pick(row, *names):
    for n in names:
        v = row.get(n)
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v)
        if v not in (None, ""):
            return re.sub(r"[ \t]+", " ", str(v)).strip()
    return ""


def iso(value):
    d = re.sub(r"\D", "", value or "")[:8]
    try:
        return dt.datetime.strptime(d, "%Y%m%d").date().isoformat()
    except ValueError:
        return ""


def is_open(deadline):
    return not deadline or deadline >= TODAY.isoformat()


def career_of(text):
    new, old = "신입" in text, "경력" in text
    return "신입+경력" if new and old else "신입" if new else "경력" if old else ""


DROPPED = []  # 걸러낸 공고와 이유. jobs.json에 남겨 빠진 공고가 없는지 확인한다


def drop(jid, org, title, why):
    DROPPED.append({"id": jid, "org": org, "title": title, "why": why})


def fetch_alio():
    rows = {}
    searches = [{"ncsCdLst": NCS_IT}] + [{"recrutPbancTtl": w} for w in TITLE_WORDS]
    for cond in searches:
        for page in range(1, 11):
            body = get("/1051000/recruitment/list", {"resultType": "json", "ongoingYn": "Y", "numOfRows": 100, "pageNo": page, **cond})
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                raise ApiError(gateway_error(body)) from None
            if not isinstance(data, dict) or str(data.get("resultCode", "200")) not in ("200", "0", "00"):
                raise ApiError(str(data.get("resultMsg", "응답 오류") if isinstance(data, dict) else "응답 오류")[:120])
            items = data.get("result") or []
            for it in items:
                sn = pick(it, "recrutPblntSn")
                if sn:
                    rows[sn] = (it, "ncsCdLst" in cond or (sn in rows and rows[sn][1]))
            if len(items) < 100:
                break
    if rows:
        print("  잡알리오 응답 항목:", ", ".join(sorted(next(iter(rows.values()))[0])))
    jobs = []
    for sn, (it, by_ncs) in rows.items():
        title = pick(it, "recrutPbancTtl")
        hire = pick(it, "hireTypeNmLst", "hireTypeLstNm")
        ncs = pick(it, "ncsCdNmLst", "ncsCdNm")
        deadline = iso(pick(it, "pbancEndYmd"))
        if not is_open(deadline):
            continue
        why = ("결과·일정 안내" if RESULT_RE.search(title) else
               "인턴" if "인턴" in title else
               f"고용형태: {hire}" if hire and not REGULAR_RE.search(hire.replace("비정규직", "")) else
               "대체인력" if pick(it, "replmprYn") == "Y" else
               "전산 직무 아님" if not by_ncs and (not IT_RE.search(title) or NOT_IT_RE.search(title)) else "")
        if why:
            drop(f"alio-{sn}", pick(it, "instNm"), title, why)
            continue
        src = pick(it, "srcUrl")
        jobs.append({
            "id": f"alio-{sn}", "org": pick(it, "instNm"), "title": title, "type": "",
            "career": career_of(pick(it, "recrutSeNm")), "field": ncs, "hire": hire,
            "region": pick(it, "workRgnNmLst", "workRgnNm"), "deadline": deadline,
            "posted": iso(pick(it, "pbancBgngYmd")),
            "url": f"https://job.alio.go.kr/recruitview.do?idx={urllib.parse.quote(sn)}",
            "apply": src if re.match(r"https?://\S+$", src) else "",
            "req": pick(it, "aplyQlfcCn")[:1500], "prefer": pick(it, "prefCondCn")[:600], "source": "잡알리오",
        })
    return jobs


def fetch_nara():
    rows = {}
    begin = (TODAY - dt.timedelta(days=21)).isoformat()
    for kind, career in (("e01", ""), ("e02", "경력")):  # 공개경쟁, 경력경쟁
        for page in range(1, 31):
            body = get("/1760000/PblJobService/getList", {
                "Pblanc_ty": kind, "Instt_se": "", "Sort_order": 1, "Begin_de": begin,
                "End_de": TODAY.isoformat(), "numOfRows": 100, "pageNo": page})
            try:
                root = ET.fromstring(body)
            except ET.ParseError:
                raise ApiError("예상하지 못한 응답 형식") from None
            code = (root.findtext(".//resultCode") or root.findtext(".//returnReasonCode") or "").strip()
            if code and code.strip("0") and code != "200":
                if code in ("03", "3"):  # 데이터 없음
                    break
                raise ApiError(gateway_error(body))
            items = list(root.iter("item"))
            fresh = 0
            for el in items:
                it = {c.tag: (c.text or "") for c in el}
                idx = pick(it, "idx")
                if idx and idx not in rows:
                    rows[idx] = (it, career)
                    fresh += 1
            if len(items) < 100 or not fresh:
                break
    if rows:
        print("  나라일터 응답 항목:", ", ".join(sorted(next(iter(rows.values()))[0])))
    jobs = []
    for idx, (it, career) in rows.items():
        title = pick(it, "title")
        deadline = iso(pick(it, "enddate"))
        if not IT_RE.search(title) or NOT_IT_RE.search(title) or RESULT_RE.search(title) or "인턴" in title or not is_open(deadline):
            continue
        jobs.append({
            "id": f"nara-{idx}", "org": pick(it, "insttname"), "title": title, "type": "",
            "career": career_of(title) or career, "field": "", "hire": "", "region": "", "deadline": deadline,
            "posted": iso(pick(it, "regdate")),
            "url": f"https://www.gojobs.go.kr/apmView.do?empmnsn={urllib.parse.quote(idx)}",
            "req": "", "prefer": "", "source": "나라일터",
        })
    return jobs


def main():
    service_key()
    try:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f).get("jobs", [])
    except (OSError, ValueError):
        old = []
    jobs, status = [], {}
    for name, prefix, fetch in (("잡알리오", "alio-", fetch_alio), ("나라일터", "nara-", fetch_nara)):
        if name not in SOURCES:
            continue
        try:
            got = fetch()
            status[name] = {"ok": True, "count": len(got)}
        except ApiError as e:  # 한쪽이 실패하면 그쪽은 지난 결과를 유지
            got = [j for j in old if j["id"].startswith(prefix) and is_open(j.get("deadline"))]
            status[name] = {"ok": False, "error": str(e), "count": len(got)}
        print(f"{name}: {status[name]}")
        jobs += got
    seen, unique = set(), []
    for j in jobs:  # 두 곳에 함께 올라온 공고는 잡알리오 것을 남긴다
        k = re.sub(r"[\W_]", "", j["org"] + j["title"]).lower()
        if j["org"] and j["title"] and k not in seen:
            seen.add(k)
            unique.append(j)
    unique.sort(key=lambda j: (j["deadline"] or "9999", j["id"]))
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"updated": dt.datetime.now(KST).isoformat(timespec="seconds"), "sources": status, "jobs": unique, "dropped": DROPPED}, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"저장: {len(unique)}건, 제외: {len(DROPPED)}건")
    if not any(s["ok"] for s in status.values()):
        sys.exit("수집에 실패했습니다. 위 메시지를 확인하세요.")


if __name__ == "__main__":
    main()
