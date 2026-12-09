"""게시판(공지사항/학습자료실) 기반 과제 감지 + 질의응답 게시판 제출 확인.

예: 불교와인간은 과제를 '과목공지'에 안내하고 '질의응답'에 비밀글로 받는다.
- 공지/자료실 새 글 → 과제성 글이면 본문에서 마감 날짜 후보 추출
- 질의응답 게시판에서 내 이름으로 올라간 글 → 제목 키워드/날짜로 제출 여부 판정
"""
from __future__ import annotations

import re
from datetime import datetime

from bs4 import BeautifulSoup

from .eclass import KST, _cmid_from_url

NOTICE_RE = re.compile(r"공지|announce|notice|자료|file", re.I)
QNA_RE = re.compile(r"질의|q\s*&\s*a|qna|질문|과제\s*제출", re.I)
TASK_RE = re.compile(r"과제|보고서|리포트|레포트|제출|업로드|감상|에세이|인증")

_DOW = r"(?:\s*\(\s*[월화수목금토일]\s*(?:요일)?\s*\))?"
# 날짜 형식들 (월, 일 그룹 2개씩). 순서 중요: 긴 형식 먼저
DATE_PATTERNS = [
    re.compile(r"20\d{2}\s*(?:년|[.\-/])\s*(\d{1,2})\s*(?:월|[.\-/])\s*(\d{1,2})\s*일?\.?" + _DOW),   # 2026.11.30 / 2026년 11월 30일
    re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일" + _DOW),                                         # 11월 30일
    re.compile(r"(?<![\d/.:])(\d{1,2})\s*/\s*(\d{1,2})(?![\d/])" + _DOW),                          # 11/30
    re.compile(r"(?<![\d.:])(\d{1,2})\s*\.\s*(\d{1,2})\.?\s*\(\s*[월화수목금토일]\s*\)"),           # 11.30(일) — 요일 필수(3.13 같은 절 번호 오탐 방지)
]
_TIME_RE = re.compile(
    r"[\s,]*(?:(?P<special>자정|정오)|(?:(?P<ampm>오전|오후|밤|저녁|낮|새벽|AM|PM|am|pm)\s*)?"
    r"(?P<h>\d{1,2})(?:\s*:\s*(?P<m>\d{2})|\s*시(?:\s*(?P<m2>\d{1,2})\s*분|\s*반)?))")

DEADLINE_HINT = re.compile(r"기한|마감|제출|일시|기간|due|until|~|까지", re.I)
UNTIL_HINT = re.compile(r"까지|마감|이전|전까지|내로|due", re.I)
NOT_DEADLINE = re.compile(r"시험|중간고사|기말고사|수업\s*시간|휴강|대독|발표일|범위|보강일|개강|종강|공휴일")
STOP_TOKENS = {"학과", "이름", "성명", "학번", "형식", "제목", "학부", "전공"}


def classify(name: str) -> str | None:
    if QNA_RE.search(name):
        return "qna"
    if NOTICE_RE.search(name):
        return "notice"
    return None


def course_boards(course_html: str) -> list[tuple[str, str, str]]:
    soup = BeautifulSoup(course_html, "html.parser")
    out = []
    for li in soup.select("li.activity.modtype_ubboard"):
        cmid = (li.get("id") or "").replace("module-", "")
        el = li.select_one(".instancename")
        if el:
            hidden = el.select_one(".accesshide")
            if hidden:
                hidden.extract()
        name = el.get_text(" ", strip=True) if el else ""
        kind = classify(name)
        if cmid and kind:
            out.append((cmid, name, kind))
    return out


def parse_board_list(html: str) -> list[dict]:
    """게시판 목록 표 → [{bwid, title, writer, date(YYYY-MM-DD), url}]"""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.select_one("table")
    if not table:
        return []
    heads = [th.get_text(strip=True) for th in table.select("thead th")]
    def col(*names):
        return next((i for i, h in enumerate(heads) if any(n in h for n in names)), None)
    ti, wi, di = col("제목", "Subject"), col("작성자", "Writer", "Author"), col("작성일", "Date")
    rows = []
    for tr in table.select("tbody tr"):
        tds = tr.find_all("td")
        if ti is None or len(tds) <= max(x for x in (ti, wi, di) if x is not None):
            continue
        a = tds[ti].select_one('a[href*="article.php"]')
        title = tds[ti].get_text(" ", strip=True)
        title = re.sub(r"\s*\[\d+\]\s*$", "", title)  # 댓글 수 제거
        bwid = None
        if a:
            m = re.search(r"bwid=(\d+)", a["href"])
            bwid = m.group(1) if m else None
        rows.append({
            "bwid": bwid,
            "title": title,
            "writer": tds[wi].get_text(strip=True) if wi is not None else "",
            "date": tds[di].get_text(strip=True) if di is not None else "",
            "url": a["href"] if a else None,
        })
    return rows


def parse_article(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    view = soup.select_one(".ubboard_view") or soup
    subject = view.select_one(".subject")
    content = view.select_one(".content")
    date_el = view.select_one(".date")
    posted = None
    if date_el:
        m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", date_el.get_text())
        if m:
            posted = int(datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=KST).timestamp())
    images = []
    for img in (content or view).select("img[src]"):
        src = img["src"]
        if "pluginfile" in src or "eclass.dongguk.edu" in src or src.startswith("/"):
            images.append(src)
    for a in view.select('a[href*="pluginfile.php"]'):
        if re.search(r"\.(png|jpe?g|gif|bmp|webp)(\?|$)", a["href"], re.I):
            images.append(a["href"])
    return {
        "images": list(dict.fromkeys(images))[:6],
        "title": subject.get_text(" ", strip=True) if subject else "",
        "body": content.get_text("\n", strip=True) if content else view.get_text("\n", strip=True),
        "posted": posted,
    }


def is_task_article(title: str, body: str) -> bool:
    return bool(TASK_RE.search(title) or TASK_RE.search(body))


def _to_ts(month: int, day: int, hour: int, minute: int, posted: int) -> int | None:
    p = datetime.fromtimestamp(posted, KST)
    year = p.year + (1 if month < p.month - 3 else 0)
    if hour >= 24:
        hour, minute = 23, 59
    try:
        return int(datetime(year, month, day, hour, minute, tzinfo=KST).timestamp())
    except ValueError:
        return None


def _parse_time(text: str, pos: int) -> tuple[int, int] | None:
    m = _TIME_RE.match(text, pos)
    if not m or not (m.group("special") or m.group("h")):
        return None
    if m.group("special"):
        return (23, 59) if m.group("special") == "자정" else (12, 0)
    h = int(m.group("h"))
    mi = int(m.group("m") or m.group("m2") or (30 if "반" in m.group(0) else 0))
    ap = (m.group("ampm") or "").lower()
    if ap in ("오후", "밤", "저녁", "pm") and h < 12:
        h += 12
    if h > 24 or mi > 59:
        return None
    return h, mi


def extract_deadlines(body: str, posted: int) -> list[dict]:
    """본문에서 마감 날짜 후보. [{deadline, snippet}]"""
    text = re.sub(r"[ \t\xa0]+", " ", body)
    found: dict[int, dict] = {}
    taken: list[tuple[int, int]] = []
    for pat in DATE_PATTERNS:
        for m in pat.finditer(text):
            if any(a <= m.start() < b for a, b in taken):
                continue  # 이미 더 긴 형식으로 잡은 자리
            month, day = int(m.group(1)), int(m.group(2))
            if not (1 <= month <= 12 and 1 <= day <= 31):
                continue
            t = _parse_time(text, m.end())
            end = m.end() if t is None else _TIME_RE.match(text, m.end()).end()
            before = text[max(0, m.start() - 25):m.start()]
            after = text[end:end + 15]
            if not (UNTIL_HINT.search(after) or DEADLINE_HINT.search(before)):
                continue
            if NOT_DEADLINE.search(after) or (NOT_DEADLINE.search(before) and not re.search(r"기한|마감|제출", before)):
                continue
            hour, minute = t if t else (23, 59)
            ts = _to_ts(month, day, hour, minute, posted)
            if ts is None or ts < posted - 86400:
                continue
            taken.append((m.start(), end))
            line_start = text.rfind("\n", 0, m.start()) + 1
            snippet = text[line_start:end + 6].strip().replace("\n", " ")
            found.setdefault(ts, {"deadline": ts, "snippet": snippet[-80:]})
    return sorted(found.values(), key=lambda x: x["deadline"])


def title_keywords(body: str) -> list[str]:
    """공지에 적힌 '제출 글 제목 형식'에서 대표 키워드 추출 (예: '중간보고, 나의 아픔, 학과, 이름' → 중간보고)"""
    keys: list[str] = []
    for m in re.finditer(r"제목", body):
        window = body[m.start():m.start() + 120]
        for q in re.findall(r"['\"“‘\[]([^'\"”’\]]{2,60})['\"”’\]]", window):
            if not re.search(r"학과|이름|성명|학번", q):  # 제목 '형식' 템플릿만 사용
                continue
            toks = [t.strip() for t in re.split(r"[,\s\-·/_]+", q)]
            first = next((t for t in toks if len(t) >= 2 and t not in STOP_TOKENS), None)
            if first and first not in keys:  # 형식마다 첫 토큰만 대표로
                keys.append(first)
    return keys


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def submit_via(text: str) -> dict:
    """제출 방법 추정: email(메일 제출) / qna(질의응답 게시판) / unknown"""
    addr = EMAIL_RE.search(text)
    mail = re.search(r"(이|e[\s-]?)?메일|e-?mail|mail로|메일로", text, re.I)
    qna = re.search(r"질의\s*응답|Q\s*&\s*A|게시판에\s*(올|업로드|제출)", text, re.I)
    if (addr or mail) and re.search(r"제출|보내|송부|발송|첨부", text):
        if not qna or (addr and text.find(addr.group(0)) < (qna.start() if qna else 10**9)):
            return {"via": "email", "addr": addr.group(0) if addr else ""}
    if qna:
        return {"via": "qna", "addr": ""}
    return {"via": "unknown", "addr": ""}


def my_name(main_html: str, student_id: str) -> str | None:
    text = BeautifulSoup(main_html, "html.parser").get_text(" ")
    m = re.search(r"([가-힣A-Za-z]{2,10})\s*\(\s*" + re.escape(student_id) + r"\s*\)", text)
    return m.group(1) if m else None


def judge_done(tasks: list[dict], my_posts: list[dict]) -> None:
    """tasks[i]['done'] 갱신. 키워드가 제목에 들어간 내 글이 공지 이후에 있으면 제출.
    키워드가 없는 과제는 공지~마감+3일 사이에 올린, 다른 과제에 안 쓰인 내 글로 판정."""
    def day(ts):
        return datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d")
    used = set()
    # 직접 '제출함' 누른 것, 메일 제출 과제는 게시판으로 판정하지 않음
    tasks = [t for t in tasks if not t.get("manual_done") and t.get("via", "qna") != "email"]
    for t in sorted(tasks, key=lambda t: not t.get("keywords")):
        start = day(t["posted"])
        end = day(t["deadline"] + 3 * 86400)
        hit = None
        for i, p in enumerate(my_posts):
            if p["date"] < start:
                continue
            if t.get("keywords"):
                if any(k in p["title"] for k in t["keywords"]):
                    hit = i
                    break
            elif i not in used and p["date"] <= end:
                hit = i
                break
        if hit is not None:
            used.add(hit)
        t["done"] = hit is not None


def ocr_image(data: bytes) -> str:
    """이미지 공지 OCR (tesseract kor+eng). 실패하면 빈 문자열."""
    try:
        import io

        import pytesseract
        from PIL import Image, ImageOps

        img = Image.open(io.BytesIO(data))
        img = ImageOps.grayscale(img)
        if img.width < 1400:  # 작은 글씨 인식률 개선
            r = 1400 / img.width
            img = img.resize((1400, int(img.height * r)))
        return pytesseract.image_to_string(img, lang="kor+eng")
    except Exception:
        return ""
