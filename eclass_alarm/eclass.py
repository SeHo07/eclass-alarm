"""동국대 이클래스(Moodle/Coursemos) 수집기.

수집 경로 (docs/STRUCTURE.md 참고):
1. 강의실 페이지(/course/view.php?id=N)의 li.activity
   - 기간이 표시된 활동(동영상 등): 마감 시각 + 이수 여부(completion 아이콘)
2. Moodle AJAX API core_calendar_get_action_events_by_timesort
   - 아직 안 한(actionable) 과제/퀴즈/설문 등의 마감 시각
두 결과를 cmid 기준으로 합치고, 강의실 페이지에서 완료로 표시된 건 제외한다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import requests
from bs4 import BeautifulSoup

BASE = "https://eclass.dongguk.edu"
KST = timezone(timedelta(hours=9))
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"

# 마감으로 취급할 캘린더 이벤트 종류 (open/start 같은 시작 이벤트는 제외)
DEADLINE_EVENT_TYPES = {"due", "close", "stop", "expectcompletionon"}

TYPE_LABEL = {
    "assign": "과제",
    "vod": "동영상",
    "quiz": "퀴즈",
    "feedback": "설문",
    "forum": "토론",
    "ubboard": "게시판",
    "board": "게시판과제",
}

_DT = r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?)"
_RANGE_RE = re.compile(_DT + r"\s*~\s*" + _DT)
_LATE_RE = re.compile(r"지각\s*:\s*" + _DT)


class LoginError(Exception):
    pass


class CaptchaRequired(LoginError):
    """로그인 폼에 보안문자가 있음 → 자동 로그인 시도 자체를 하지 않는다."""


@dataclass
class Item:
    cmid: str
    course: str
    type: str          # modulename (assign, vod, quiz ...)
    name: str
    deadline: int      # unix seconds
    done: bool
    url: str
    late_deadline: int | None = None

    @property
    def label(self) -> str:
        return TYPE_LABEL.get(self.type, self.type)

    @property
    def deadline_dt(self) -> datetime:
        return datetime.fromtimestamp(self.deadline, KST)


def _parse_kst(s: str) -> int:
    fmt = "%Y-%m-%d %H:%M:%S" if s.count(":") == 2 else "%Y-%m-%d %H:%M"
    return int(datetime.strptime(s, fmt).replace(tzinfo=KST).timestamp())


def _cmid_from_url(url: str) -> str | None:
    q = parse_qs(urlparse(url.replace("&amp;", "&")).query)
    return q.get("id", [None])[0]


def _short_course_name(text: str) -> str:
    """'교과\\n기술창조와특허 - 5분반 [..] (2학기)\\n교수' -> '기술창조와특허'"""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for l in lines:
        if " - " in l:
            return l.split(" - ")[0].strip()
    for l in lines:
        if l not in ("교과", "자율강좌", "비교과"):
            return l
    return text.strip()


# ---------------------------------------------------------------- 파서 (네트워크 없음, 테스트 가능)

def parse_courses(main_html: str) -> dict[str, str]:
    soup = BeautifulSoup(main_html, "html.parser")
    courses: dict[str, str] = {}
    for a in soup.select('a[href*="course/view.php?id="]'):
        cid = _cmid_from_url(a["href"])
        name = _short_course_name(a.get_text("\n"))
        if cid and cid not in courses and name:
            courses[cid] = name
    return courses


def parse_course_page(html: str, course: str) -> tuple[list[Item], dict[str, bool]]:
    """강의실 페이지 -> (기간이 있는 활동 목록, cmid별 완료 여부)"""
    soup = BeautifulSoup(html, "html.parser")
    items: list[Item] = []
    completion: dict[str, bool] = {}
    for li in soup.select("li.activity"):
        cmid = (li.get("id") or "").replace("module-", "")
        if not cmid:
            continue
        m = re.search(r"modtype_(\w+)", " ".join(li.get("class", [])))
        mtype = m.group(1) if m else "unknown"

        done_icon = li.select_one('img[src*="completion-auto-y"], img[src*="completion-manual-y"], img[src*="completion-auto-pass"]')
        cstr = li.select_one(".completionstr")
        done = bool(done_icon) or (cstr is not None and "이수완료" in cstr.get_text())
        has_tracking = bool(li.select_one(".autocompletion, .togglecompletion, .completionstr"))
        if has_tracking:
            completion[cmid] = done

        opt = li.select_one(".displayoptions")
        if not opt:
            continue
        text = opt.get_text(" ", strip=True)
        rng = _RANGE_RE.search(text)
        if not rng:
            continue
        name_el = li.select_one(".instancename")
        if name_el:
            hidden = name_el.select_one(".accesshide")
            if hidden:
                hidden.extract()
            name = name_el.get_text(" ", strip=True)
        else:
            name = mtype
        late = _LATE_RE.search(text)
        a = li.select_one("a[href]")
        items.append(Item(
            cmid=cmid, course=course, type=mtype, name=name,
            deadline=_parse_kst(rng.group(2)), done=done,
            url=(a["href"] if a else f"{BASE}/course/view.php"),
            late_deadline=_parse_kst(late.group(1)) if late else None,
        ))
    return items, completion


def parse_course_assigns(html: str) -> list[dict]:
    """강의실 페이지의 과제 목록: cmid, 이름, 완료 여부(완료 추적이 없으면 None)"""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for li in soup.select("li.activity.modtype_assign"):
        cmid = (li.get("id") or "").replace("module-", "")
        name_el = li.select_one(".instancename")
        if name_el:
            hidden = name_el.select_one(".accesshide")
            if hidden:
                hidden.extract()
        name = name_el.get_text(" ", strip=True) if name_el else "과제"
        done = None
        if li.select_one(".autocompletion, .togglecompletion, .completionstr"):
            icon = li.select_one('img[src*="completion-auto-y"], img[src*="completion-manual-y"], img[src*="completion-auto-pass"]')
            cstr = li.select_one(".completionstr")
            done = bool(icon) or (cstr is not None and "이수완료" in cstr.get_text())
        out.append({"cmid": cmid, "name": name, "done": done})
    return out


def parse_assign_view(html: str) -> dict:
    """과제 페이지 제출 상태 표: submitted(True/False/None), due(unix|None), late(bool)"""
    soup = BeautifulSoup(html, "html.parser")
    info = {"submitted": None, "due": None, "late": False}
    for tr in soup.select(".submissionstatustable tr, table.generaltable tr"):
        cells = tr.find_all(["th", "td"])
        if len(cells) < 2:
            continue
        key, val = cells[0].get_text(" ", strip=True), cells[-1].get_text(" ", strip=True)
        if key.startswith("제출 여부") or key.lower().startswith("submission status"):
            if "제출 완료" in val or "submitted for grading" in val.lower():
                info["submitted"] = True
            elif "제출 안" in val or "no attempt" in val.lower() or "미제출" in val:
                info["submitted"] = False
        elif key.startswith("종료 일시") or key.lower().startswith("due date"):
            m = re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", val)
            if m:
                info["due"] = _parse_kst(m.group(0))
        elif key.startswith("마감까지") and "늦었습니다" in val:
            info["late"] = True
    return info


def parse_attendance(html: str) -> list[dict]:
    """동영상 출석부(user_progress_a2.php) 표 → 주차별 행"""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.select_one("table.user_progress_table")
    rows = []
    if not table:
        return rows
    week = ""
    for tr in table.select("tbody tr"):
        cells = tr.find_all("td")
        if not cells:
            continue
        first = cells[0].get_text(" ", strip=True)
        if re.fullmatch(r"\d+주차", first):
            week = first
        name_idx = next((i for i, c in enumerate(cells) if "text-left" in (c.get("class") or [])), None)
        if name_idx is None or name_idx + 3 >= len(cells):
            continue
        txt = lambda i: cells[i].get_text(" ", strip=True)
        learned = txt(name_idx + 2)
        rows.append({
            "week": week,
            "name": txt(name_idx),
            "required": txt(name_idx + 1),
            "learned": (re.search(r"\d{1,2}(?::\d{2}){1,2}", learned) or [learned])[0].strip(),
            "status": txt(name_idx + 3),  # O / ▲ / X / ''(아직)
        })
    return rows


def parse_action_events(events: list[dict]) -> list[Item]:
    items = []
    for e in events:
        action = e.get("action") or {}
        if not action.get("actionable", True):
            continue
        if e.get("eventtype") not in DEADLINE_EVENT_TYPES:
            continue
        cmid = _cmid_from_url(e.get("url", "")) or f"ev{e.get('id')}"
        name = re.sub(r"\s*(is due|마감|종료|: Progress stop)$", "", e.get("name", "")).strip()
        course = e.get("course") or {}
        items.append(Item(
            cmid=cmid,
            course=_short_course_name(course.get("fullname", "")),
            type=e.get("modulename") or "event",
            name=name,
            deadline=int(e["timesort"]),
            done=False,
            url=e.get("url", BASE),
        ))
    return items


def merge(page_items: list[Item], api_items: list[Item], completion: dict[str, bool]) -> list[Item]:
    by_cmid: dict[str, Item] = {}
    for it in page_items:
        by_cmid[it.cmid] = it
    for it in api_items:
        if it.cmid in by_cmid:
            continue  # 강의실 페이지 정보(이수 여부 포함)가 더 정확
        if completion.get(it.cmid):
            it.done = True
        by_cmid[it.cmid] = it
    return sorted(by_cmid.values(), key=lambda i: i.deadline)


# ---------------------------------------------------------------- 네트워크 클라이언트

class EclassClient:
    def __init__(self, username: str, password: str, timeout: tuple = (10, 45)):
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry

        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        # 학교 서버가 잠깐 느리거나 끊길 때(새벽 점검 등) 자동 재시도: 2초, 4초, 8초 간격
        retry = Retry(total=3, connect=3, read=3, backoff_factor=2,
                      status_forcelist=(502, 503, 504), allowed_methods=None, raise_on_status=False)
        self.s.mount("https://", HTTPAdapter(max_retries=retry))
        self.timeout = timeout
        self.username = username
        self.password = password
        self.sesskey: str | None = None
        self.main_html = ""
        self.course_html: dict[str, str] = {}

    # ------------------------------------------------------------ 세션 유지 / 사람이 푸는 보안문자 로그인
    def load_cookies(self, cookies: dict | None) -> None:
        for k, v in (cookies or {}).items():
            self.s.cookies.set(k, v, domain="eclass.dongguk.edu")

    def export_cookies(self) -> dict:
        return {c.name: c.value for c in self.s.cookies if "dongguk" in (c.domain or "")}

    def is_logged_in(self) -> bool:
        r = self.s.get(f"{BASE}/", timeout=self.timeout)
        m = re.search(r'"sesskey":"(\w+)"', r.text)
        if m and 'name="password"' not in r.text:
            self.sesskey, self.main_html = m.group(1), r.text
            return True
        self.sesskey = None
        return False

    def start_login(self) -> bytes | None:
        """로그인 폼을 열고 보안문자 이미지를 받아온다 (없으면 None)."""
        page = self.s.get(f"{BASE}/login/index.php", timeout=self.timeout).text
        m = re.search(r'src="([^"]*captcha_img\.php[^"]*)"', page)
        if not m and 'name="captcha"' not in page:
            return None
        src = (m.group(1) if m else f"{BASE}/login/captcha_img.php").replace("&amp;", "&")
        if src.startswith("/"):
            src = BASE + src
        return self.s.get(src, timeout=self.timeout).content

    def finish_login(self, captcha: str | None) -> None:
        data = {"username": self.username, "password": self.password}
        if captcha is not None:
            data["captcha"] = captcha.strip()
        self.s.post(f"{BASE}/login/index.php", data=data, timeout=self.timeout)
        if not self.is_logged_in():
            raise LoginError("로그인 실패 (보안문자 또는 아이디/비번 확인)")

    def touch(self) -> bool:
        """세션 연장. 살아 있으면 True."""
        try:
            if not self.sesskey and not self.is_logged_in():
                return False
            self._ajax("core_session_touch", {})
            return True
        except Exception:
            return self.is_logged_in()

    def login(self) -> None:
        page = self.s.get(f"{BASE}/login/index.php", timeout=self.timeout)
        if 'name="captcha"' in page.text or "captcha_img" in page.text:
            raise CaptchaRequired("로그인에 보안문자가 생겨서 자동 로그인을 중단했어")
        r = self.s.post(
            f"{BASE}/login/index.php",
            data={"username": self.username, "password": self.password},
            timeout=self.timeout,
        )
        r = self.s.get(f"{BASE}/", timeout=self.timeout)
        m = re.search(r'"sesskey":"(\w+)"', r.text)
        if not m or 'name="password"' in r.text:
            raise LoginError("이클래스 로그인 실패 (아이디/비번 또는 로그인 방식 변경 확인)")
        self.sesskey = m.group(1)
        self.main_html = r.text

    def logout(self) -> None:
        if not self.sesskey:
            return
        try:
            self.s.get(f"{BASE}/login/logout.php", params={"sesskey": self.sesskey}, timeout=self.timeout)
        except Exception:
            pass
        self.sesskey = None

    def _ajax(self, method: str, args: dict) -> dict:
        r = self.s.post(
            f"{BASE}/lib/ajax/service.php",
            params={"sesskey": self.sesskey, "info": method},
            data=json.dumps([{"index": 0, "methodname": method, "args": args}]),
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
        )
        res = r.json()[0]
        if res.get("error"):
            raise RuntimeError(f"{method} 실패: {res.get('exception')}")
        return res["data"]

    def courses(self) -> dict[str, str]:
        if not self.sesskey and not self.is_logged_in():
            self.login()
        return parse_courses(self.main_html)

    def get(self, path: str, **params) -> str:
        return self.s.get(f"{BASE}{path}", params=params, timeout=self.timeout).text

    def is_done_now(self, item_type: str, cmid: str, course_id: str | None = None) -> bool | None:
        """마감 임박 항목 하나만 가볍게 확인 (페이지 1장). 모르면 None"""
        if item_type == "assign":
            return parse_assign_view(self.get("/mod/assign/view.php", id=cmid)).get("submitted")
        if course_id:  # 동영상·퀴즈 등: 강의실 페이지의 이수 표시
            _, comp = parse_course_page(self.get("/course/view.php", id=course_id), "")
            return comp.get(cmid)
        return None

    def assignments(self) -> dict[str, list[dict]]:
        """과목별 과제 전체 + 제출 여부 + 마감 (완료 표시된 건 상세 조회 생략)"""
        out: dict[str, list[dict]] = {}
        for cid, cname in self.courses().items():
            rows = []
            for a in parse_course_assigns(self.get("/course/view.php", id=cid)):
                if a["done"] is True:
                    rows.append({**a, "submitted": True, "due": None, "late": False})
                    continue
                info = parse_assign_view(self.get("/mod/assign/view.php", id=a["cmid"]))
                rows.append({**a, **info})
            if rows:
                out[cname] = rows
        return out

    def attendance(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for cid, cname in self.courses().items():
            rows = parse_attendance(self.get("/report/ubcompletion/user_progress_a2.php", id=cid))
            if rows:
                out[cname] = rows
        return out

    def collect(self) -> list[Item]:
        courses = self.courses()
        page_items: list[Item] = []
        completion: dict[str, bool] = {}
        for cid, cname in courses.items():
            html = self.s.get(f"{BASE}/course/view.php", params={"id": cid}, timeout=self.timeout).text
            self.course_html[cid] = html
            its, comp = parse_course_page(html, cname)
            page_items += its
            completion.update(comp)

        now = int(datetime.now(KST).timestamp())
        events: list[dict] = []
        after = None
        for _ in range(5):  # 페이지네이션 (50개씩)
            args = {"timesortfrom": now - 86400, "limitnum": 50}
            if after:
                args["aftereventid"] = after
            data = self._ajax("core_calendar_get_action_events_by_timesort", args)
            batch = data.get("events", [])
            events += batch
            if len(batch) < 50:
                break
            after = batch[-1]["id"]
        return merge(page_items, parse_action_events(events), completion)


    # ------------------------------------------------------------ 게시판 과제
    def scan_boards(self, bstate: dict, lookback_days: int = 60) -> list[str]:
        """공지/자료실 새 글(본문 + 이미지 OCR)에서 과제 후보를 찾고, 질의응답 게시판으로 제출 여부를 갱신.
        bstate = {"seen2": [bwid...], "tasks": {key: {...}}, "log": [...]}. 새 후보 key 목록을 반환.
        status: pending(확인 대기) / added / ignored / undated(과제 같은데 날짜를 못 읽음)"""
        from . import boards as B

        now = int(datetime.now(KST).timestamp())
        cutoff = datetime.fromtimestamp(now - lookback_days * 86400, KST).strftime("%Y-%m-%d")
        seen = set(bstate.get("seen2", []))
        tasks = bstate.setdefault("tasks", {})
        log = bstate.setdefault("log", [])
        name = B.my_name(self.main_html, self.username)
        new: list[str] = []
        for cid, cname in self.courses().items():
            html = self.course_html.get(cid) or self.get("/course/view.php", id=cid)
            bds = B.course_boards(html)
            for bcm, bname, kind in bds:
                if kind != "notice":
                    continue
                for row in B.parse_board_list(self.get("/mod/ubboard/view.php", id=bcm)):
                    if not row["bwid"] or row["bwid"] in seen:
                        continue
                    seen.add(row["bwid"])
                    if row["date"] < cutoff:
                        continue
                    art = B.parse_article(self.get("/mod/ubboard/article.php", id=bcm, bwid=row["bwid"]))
                    if not art["posted"]:
                        continue
                    text = art["body"]
                    ocr_used = False
                    for src in art.get("images", [])[:4]:  # 사진으로만 공지하는 경우
                        try:
                            url = src if src.startswith("http") else BASE + src
                            data = self.s.get(url, timeout=self.timeout).content
                            t = B.ocr_image(data)
                            if t.strip():
                                text += "\n" + t
                                ocr_used = True
                        except Exception:
                            pass
                    url = f"{BASE}/mod/ubboard/article.php?id={bcm}&bwid={row['bwid']}"
                    task_like = B.is_task_article(art["title"], text)
                    found = [c for c in B.extract_deadlines(text, art["posted"]) if c["deadline"] > now] if task_like else []
                    base = {"course": cname, "cid": cid, "name": art["title"] or row["title"], "posted": art["posted"],
                            "keywords": B.title_keywords(text), "done": False, "url": url, "ocr": ocr_used,
                            **B.submit_via(text)}
                    for n, c in enumerate(found):
                        key = f"b{row['bwid']}-{n}"
                        if key in tasks:
                            continue
                        tasks[key] = {**base, "deadline": c["deadline"], "snippet": c["snippet"], "status": "added"}
                        new.append(key)
                    if task_like and not found and row["date"] >= datetime.fromtimestamp(now - 30 * 86400, KST).strftime("%Y-%m-%d"):
                        key = f"b{row['bwid']}-u"
                        if key not in tasks:  # 최근 30일 과제 글인데 마감을 못 읽음 → 날짜 모름으로 목록에 추가
                            tasks[key] = {**base, "deadline": 0, "snippet": "", "status": "undated"}
                            new.append(key)
                    result = (f"마감 {len(found)}개" if found else ("과제 같은데 날짜 못 읽음" if task_like else "과제 아님"))
                    log.append({"course": cname, "board": bname, "title": art["title"] or row["title"],
                                "date": row["date"], "result": result + (" (사진 OCR)" if ocr_used else ""), "url": url})
            # 제출 확인: 이 과목에 추적 중인 게시판 과제가 있으면 질의응답에서 내 글 찾기
            active = [t for t in tasks.values() if t["cid"] == cid and (
                (t["status"] in ("pending", "added") and t["deadline"] > now - 7 * 86400)
                or (t["status"] == "undated" and t.get("keywords") and t["posted"] > now - 30 * 86400))]
            if not active or not name:
                continue
            oldest = datetime.fromtimestamp(min(t["posted"] for t in active), KST).strftime("%Y-%m-%d")
            mine: list[dict] = []
            for bcm, _bname, kind in bds:
                if kind != "qna":
                    continue
                for page in range(1, 16):
                    rows = B.parse_board_list(self.get("/mod/ubboard/view.php", id=bcm, page=page))
                    if not rows:
                        break
                    mine += [r for r in rows if r["writer"] == name]
                    if rows[-1]["date"] and rows[-1]["date"] < oldest:
                        break
            B.judge_done(active, mine)
        bstate["seen2"] = sorted(seen)[-1500:]
        bstate["log"] = sorted(log, key=lambda x: x["date"])[-40:]
        return new
