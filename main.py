"""이클래스 마감 알림 봇.

사용법:
  python main.py check    # 10분마다: 미완료 항목 마감 3시간/1시간 전 반복 알림
  python main.py weekly   # 주 1회: 이번 주 일정 정리
  python main.py test     # 연결 테스트: 로그인 + 텔레그램 발송
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import sys
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

from eclass_alarm.eclass import KST, CaptchaRequired, EclassClient, Item, LoginError
from eclass_alarm.telegram import Telegram

CAPTCHA_WAIT = int(os.environ.get("CAPTCHA_WAIT", "300"))  # 보안문자 답장 대기
CAPTCHA_COOLDOWN = 30 * 60  # 답이 없으면 이만큼 뒤에 다시 물어봄
MAX_CAPTCHA_TRIES = 3
CAPTCHA_RE = re.compile(r"^[A-Za-z0-9]{3,10}$")

STATE_PATH = Path(os.environ.get("STATE_PATH", "state/state.json"))
WINDOWS = [(2, 60 * 60, "🚨🚨 마감 1시간 전"), (1, 3 * 60 * 60, "⏰ 마감 3시간 전")]  # (level, 초, 제목)
LOOP_SECONDS = int(os.environ.get("LOOP_SECONDS", "480"))   # 한 번 실행에서 반복 알림을 유지하는 시간
REFRESH_HOURS = float(os.environ.get("REFRESH_HOURS", "3"))  # 마감 없을 때 정기 확인 간격
ALERT_MARGIN = 15 * 60  # 알림 구간 직전부터 미리 확인
RESEND_SECONDS = int(os.environ.get("RESEND_SECONDS", "60"))  # 반복 간격
WEEKDAYS = "월화수목금토일"
ACK_WORDS = {"확인", "ㅇㅋ", "ok", "OK", "/ack"}


# ---------------------------------------------------------------- 명령어 목록 (/help, 텔레그램 '/' 메뉴)

COMMANDS = [
    ("help", "명령어 전체 보기"),
    ("list", "미완료 항목 (7일)"),
    ("week", "이번 주 일정 전체"),
    ("hw", "과제 현황 (이클래스 직접 확인)"),
    ("att", "동영상 출석 현황"),
    ("tasks", "게시판 과제 다시 불러오기 (날짜 지정·빼기 버튼)"),
    ("removed", "뺀 과제 보기·되돌리기"),
    ("boards", "최근 공지·자료실 판독 결과"),
    ("add", "직접 추가: /add 과목 과제명 12/6 23:59"),
    ("date", "날짜 지정: /date 키 12/6 23:59"),
    ("done", "제출 완료 처리: /done 키 (메일 제출 등)"),
    ("del", "삭제: /del 키"),
    ("refresh", "지금 바로 이클래스 다시 확인"),
    ("pause", "알림 일시정지: /pause 3h, /pause 2d"),
    ("resume", "알림 다시 켜기"),
    ("relogin", "이클래스 다시 로그인"),
    ("debug", "봇 상태·최근 오류 보기"),
]


def help_text() -> str:
    lines = ["<b>🤖 이클래스 알림봇 명령어</b>", "(입력창에 / 를 치면 목록이 떠)\n"]
    lines += [f"/{c} — {esc(d)}" for c, d in COMMANDS]
    lines += ["",
              "<b>자동으로 하는 것</b>",
              "• 마감 하루 전 리마인드 1번 (반복 없음)",
              "• 과제·동영상·퀴즈·게시판 과제 마감 3시간/1시간 전 반복 알림 → [확인]으로 끄기",
              "• '확인'이라고 보내면 울리는 알림 전부 정지",
              "• 날짜 모르는 과제는 [📅 날짜 정하기] 버튼 또는 그 메시지에 <i>답장</i>으로 12/6 18:00",
              "• 월요일 아침 주간 정리, 로그인 필요하면 보안문자 사진 전송"]
    return "\n".join(lines)


# ---------------------------------------------------------------- 상태

def log_error(state: dict, msg: str) -> None:
    """최근 오류를 상태에 남겨서 /debug 로 폰에서 볼 수 있게"""
    msg = re.sub(r"bot\d+:[\w-]+", "bot***", msg)  # 토큰 가리기
    print(msg, file=sys.stderr)
    log = state.setdefault("errlog", [])
    log.append(f"{datetime.now(KST):%m/%d %H:%M} {msg[:400]}")
    state["errlog"] = log[-15:]


def load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text())
    except Exception:
        return {}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    # 오래된 확인 기록 정리 (14일)
    cutoff = time.time() - 14 * 86400
    state["acked"] = {k: v for k, v in state.get("acked", {}).items() if v > cutoff}
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=1))


# ---------------------------------------------------------------- 포맷

def fmt_dt(ts: int) -> str:
    d = datetime.fromtimestamp(ts, KST)
    return f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]}) {d:%H:%M}"


def fmt_left(ts: int, now: float) -> str:
    sec = int(ts - now)
    if sec <= 0:
        return "마감 지남"
    h, m = divmod(sec // 60, 60)
    return f"{h}시간 {m}분" if h else f"{m}분"


def esc(s: str) -> str:
    return html.escape(s, quote=False)


def alert_text(it: Item, title: str, now: float, count: int) -> str:
    rep = f" (알림 {count}회차)" if count > 1 else ""
    return (
        f"<b>{title}</b>{rep}\n"
        f"📚 {esc(it.course)}\n"
        f"📝 [{it.label}] {esc(it.name)}\n"
        f"🕐 {fmt_dt(it.deadline)} · <b>{fmt_left(it.deadline, now)} 남음</b>\n"
        f"<a href=\"{esc(it.url)}\">바로가기</a>"
    )


def list_text(items: list[Item], now: float, days: int = 7, include_done: bool = True, title: str | None = None,
              undated: list[dict] | None = None) -> str:
    end = now + days * 86400
    upcoming = [i for i in items if now < i.deadline <= end and (include_done or not i.done)]
    late = [i for i in items if not i.done and i.deadline <= now and i.late_deadline and now < i.late_deadline]
    lines = [title or f"<b>📅 앞으로 {days}일 일정</b>"]
    if not upcoming:
        lines.append("\n마감 예정 항목 없음 🎉")
    day = None
    for i in upcoming:
        d = datetime.fromtimestamp(i.deadline, KST)
        key = d.date()
        if key != day:
            day = key
            lines.append(f"\n<b>{d.month}/{d.day}({WEEKDAYS[d.weekday()]})</b>")
        mark = "✅" if i.done else "⬜"
        lines.append(f"{mark} {d:%H:%M} [{i.label}] {esc(i.course)} · {esc(i.name)}")
    todo = sum(1 for i in upcoming if not i.done)
    lines.append(f"\n미완료 {todo}개 / 전체 {len(upcoming)}개")
    if late:
        lines.append("\n<b>⚠️ 지각 인정 기간 남은 동영상</b>")
        for i in late:
            lines.append(f"⬜ ~{fmt_dt(i.late_deadline)} {esc(i.course)} · {esc(i.name)}")
    if undated:
        lines.append("\n<b>❓ 날짜 모름</b> (/tasks 에서 버튼으로 날짜 지정)")
        for t in undated:
            lines.append(f"⬜ {esc(t['course'])} · <a href=\"{esc(t['url'])}\">{esc(t['name'])}</a> <code>{t['key']}</code>")
    return "\n".join(lines)


# ---------------------------------------------------------------- 텔레그램 입력 처리

def handle_updates(tg: Telegram, state: dict, items: list[Item] | None, pending: dict, wait: int = 0) -> None:
    """버튼 클릭(확인)과 명령어(/list, /week)를 처리한다."""
    ups = tg.updates(state.get("tg_offset"), wait=wait)
    for u in ups:
        state["tg_offset"] = u["update_id"] + 1
        now = time.time()
        cb = u.get("callback_query")
        if cb:
            if str(cb.get("message", {}).get("chat", {}).get("id")) != tg.chat_id:
                continue
            data = cb.get("data", "")
            if data.startswith(("dpick:", "dday:", "dset:", "dcancel:")):
                parts = data.split(":")
                key = parts[1]
                task = state.get("boards", {}).get("tasks", {}).get(key)
                mid = cb["message"]["message_id"]
                tg.answer_callback(cb["id"])
                if not task:
                    continue
                head = f"📚 {esc(task['course'])} · {esc(task['name'])}\n"
                if parts[0] == "dpick":
                    tg.edit(mid, head + "📅 <b>마감 날짜</b>를 골라줘", day_picker(key, now))
                elif parts[0] == "dday":
                    ymd = parts[2]
                    tg.edit(mid, head + f"📅 20{ymd[:2]}/{int(ymd[2:4])}/{int(ymd[4:])} — <b>몇 시</b> 마감이야?",
                            time_picker(key, ymd))
                elif parts[0] == "dset":
                    ymd, hm = parts[2], parts[3]
                    ts = int(datetime(2000 + int(ymd[:2]), int(ymd[2:4]), int(ymd[4:]), int(hm[:2]), int(hm[2:]),
                                      tzinfo=KST).timestamp())
                    set_task_date(state, key, ts)
                    tg.edit(mid, head + f"✅ 마감 <b>{fmt_dt(ts)}</b>로 지정. 3시간·1시간 전에 알려줄게", [])
                else:
                    tg.edit(mid, undated_text(task, key), [[("📅 날짜 정하기", f"dpick:{key}")],
                                                           [("❌ 과제 아님 (빼기)", f"bign:{key}")]])
                continue
            if data.startswith("bdone:"):
                key = data[6:]
                t = mark_done(state, key)
                tg.answer_callback(cb["id"], "제출 처리!" if t else "")
                for pk in [k for k in pending if k.split(":")[0] == key]:  # 울리던 알림도 끔
                    pending.pop(pk)
                if t:
                    tg.edit(cb["message"]["message_id"], f"✅ 제출함: {esc(t['course'])} · {esc(t['name'])}", [])
                continue
            if data.startswith(("badd:", "bign:")):
                key = data[5:]
                t = state.get("boards", {}).get("tasks", {}).get(key)
                if t:
                    added = data.startswith("badd:")
                    t["status"] = ("added" if t.get("deadline") else "undated") if added else "ignored"
                    tg.answer_callback(cb["id"], "추가함" if added else "무시함")
                    if not added:
                        state["items"] = [d for d in state.get("items", []) if d.get("cmid") != key]
                    tg.edit(cb["message"]["message_id"],
                            ("↩ 되돌림: " if added else "❌ 뺐음 (되돌리기: /removed): ") + esc(t["course"]) + " · " + esc(t["name"])
                            + (f" ({fmt_dt(t['deadline'])})" if added and t["deadline"] else ""))
                    if added and t["status"] == "added":  # 캐시 목록에도 바로 반영
                        cached = [d for d in state.get("items", []) if d.get("cmid") != key]
                        cached.append(asdict(next(i for i in board_items(state) if i.cmid == key)))
                        state["items"] = sorted(cached, key=lambda d: d["deadline"])
                continue
            if data.startswith("ack:"):
                key = data[4:]
                state.setdefault("acked", {})[key] = now
                tg.answer_callback(cb["id"], "확인! 알림 멈출게")
                p = pending.pop(key, None)
                msg_id = p["msg"] if p else cb["message"]["message_id"]
                tg.edit(msg_id, "✅ 확인함 — " + esc(p["item"].name if p else "알림"))
            continue
        msg = u.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != tg.chat_id:
            continue
        text = (msg.get("text") or "").strip()
        if state.get("awaiting_captcha") and CAPTCHA_RE.match(text):
            state["captcha_answer"] = text
            continue
        reply_to = str((msg.get("reply_to_message") or {}).get("message_id", ""))
        if reply_to and reply_to in state.get("date_msgs", {}) and not text.startswith("/"):
            key = state["date_msgs"][reply_to]
            t = parse_add(f"/add x x {text}", now)
            if t and set_task_date(state, key, t["deadline"]):
                tg.send(f"✅ 마감 <b>{fmt_dt(t['deadline'])}</b>로 지정. 3시간·1시간 전에 알려줄게")
            else:
                tg.send("날짜를 못 알아들었어. <code>12/6</code> 또는 <code>12/6 18:00</code> 형식으로 답장해줘")
            continue
        if text in ACK_WORDS:
            for key, p in list(pending.items()):
                state.setdefault("acked", {})[key] = now
                tg.edit(p["msg"], "✅ 확인함 — " + esc(p["item"].name))
                pending.pop(key)
            tg.send("✅ 지금 울리는 알림 전부 확인 처리했어")
        elif text.startswith(("/pause", "일시정지")):
            until = parse_pause(text, now)
            state["paused_until"] = until
            when = "다시 켤 때까지(/resume)" if until == float("inf") else fmt_dt(int(until)) + "까지"
            for key in list(pending):
                tg.edit(pending.pop(key)["msg"], "⏸ 일시정지로 알림 중단")
            tg.send(f"⏸ 마감 알림 일시정지: {when}\n주간 정리와 /list는 계속 동작해.")
        elif text in ("/relogin", "로그인"):
            state.pop("login_disabled", None)
            state.pop("captcha_cooldown_until", None)
            state["force_refresh"] = True
            tg.send("🔄 자동 로그인 다시 시도할게 (실패하면 다시 멈춤)")
        elif text in ("/resume", "재개"):
            state.pop("paused_until", None)
            tg.send("▶️ 마감 알림 다시 켬")
        elif text.startswith("/add"):
            t = parse_add(text, now)
            if not t:
                tg.send("형식: <code>/add 과목 과제이름 12/6 23:59</code> (시간 생략하면 23:59)")
            else:
                key = f"m{int(now)}"
                state.setdefault("boards", {}).setdefault("tasks", {})[key] = {
                    **t, "cid": "", "posted": int(now), "keywords": [], "status": "added", "done": False,
                    "url": "https://eclass.dongguk.edu/", "snippet": "직접 추가"}
                cached = [d for d in state.get("items", []) if d.get("cmid") != key]
                cached.append(asdict(next(i for i in board_items(state) if i.cmid == key)))
                state["items"] = sorted(cached, key=lambda d: d["deadline"])
                tg.send(f"✅ 추가: {esc(t['course'])} · {esc(t['name'])} · {fmt_dt(t['deadline'])}\n지울 땐 <code>/del {key}</code>")
        elif text.startswith("/done"):
            key = text[5:].strip()
            t = mark_done(state, key)
            tg.send(f"✅ 제출함: {esc(t['course'])} · {esc(t['name'])}" if t else "형식: <code>/done 키</code> (키는 /tasks 에서 확인)")
        elif text in ("/debug", "로그"):
            log = state.get("errlog", [])
            info = [f"세션 저장: {'있음' if state.get('session') else '없음'}",
                    f"마지막 로그인: {datetime.fromtimestamp(state['last_login_at'], KST):%m/%d %H:%M}" if state.get("last_login_at") else "마지막 로그인: 없음",
                    f"마지막 확인: {datetime.fromtimestamp(state['fetched_at'], KST):%m/%d %H:%M}" if state.get("fetched_at") else "마지막 확인: 없음",
                    f"자동 로그인: {'멈춤 - ' + state['login_disabled'] if state.get('login_disabled') else '정상'}"]
            send_long(tg, "<b>🔧 상태</b>\n" + "\n".join(esc(x) for x in info) + "\n\n<b>최근 오류</b>\n"
                      + ("\n".join(f"<code>{esc(l)}</code>" for l in log[-10:]) or "없음"))
        elif text.startswith("/date"):
            m = re.match(r"^/date\s+(\S+)\s+(.+)$", text)
            tasks = state.get("boards", {}).get("tasks", {})
            t = parse_add(f"/add x x {m.group(2)}", now) if m else None
            if not m or m.group(1) not in tasks or not t:
                tg.send("형식: <code>/date 키 12/6 23:59</code> (키는 /tasks 에서 확인)")
            else:
                task = set_task_date(state, m.group(1), t["deadline"])
                tg.send(f"📅 날짜 지정: {esc(task['course'])} · {esc(task['name'])} · {fmt_dt(t['deadline'])}\n마감 알림 켜짐")
        elif text.startswith("/del"):
            key = text[4:].strip()
            tasks = state.get("boards", {}).get("tasks", {})
            if key in tasks:
                tasks[key]["status"] = "ignored"
                state["items"] = [d for d in state.get("items", []) if d.get("cmid") != key]
                tg.send(f"🗑 삭제: {esc(tasks[key]['name'])}")
            else:
                tg.send("그런 항목이 없어. /tasks 로 목록 확인")
        elif text in ("/tasks", "게시판과제", "/removed", "뺀과제"):
            send_task_cards(tg, state, now, removed=text in ("/removed", "뺀과제"))
        elif text in ("/boards", "공지"):
            log = state.get("boards", {}).get("log", [])
            rows = [f"• {esc(l['date'][5:])} {esc(l['course'])} [{esc(l['board'])}] "
                    f"<a href=\"{esc(l['url'])}\">{esc(l['title'][:30])}</a> → {esc(l['result'])}" for l in log[-25:]]
            send_long(tg, "<b>📰 최근 읽은 공지/자료실 글</b>\n" + ("\n".join(rows) or "아직 없음 (다음 확인 때 채워짐)"))
        elif text in ("/hw", "/homework", "과제"):
            if "hw" not in state.setdefault("requests", []):
                state["requests"].append("hw")
        elif text in ("/att", "/attendance", "출석"):
            if "att" not in state.setdefault("requests", []):
                state["requests"].append("att")
        elif text in ("/refresh", "새로고침"):
            state["force_refresh"] = True
            if items is None:
                tg.send("🔄 지금 이클래스 확인할게")
        elif text in ("/list", "목록") and items is not None:
            seen = state.get("fetched_at")
            note = f" · {datetime.fromtimestamp(seen, KST):%m/%d %H:%M} 기준" if seen else ""
            tg.send(list_text(items, now, days=7, include_done=False, title=f"<b>📋 미완료 항목 (7일){note}</b>",
                              undated=undated_tasks(state, now))
                    + "\n최신 상태가 필요하면 /refresh")
        elif text in ("/week", "주간") and items is not None:
            tg.send(list_text(items, now, days=7, undated=undated_tasks(state, now)))
        elif text in ("/start", "/help", "도움말", "명령어", "/commands"):
            tg.send(help_text())


def send_long(tg: Telegram, text: str, limit: int = 3800) -> None:
    chunk = ""
    for line in text.split("\n"):
        if len(chunk) + len(line) + 1 > limit:
            tg.send(chunk)
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        tg.send(chunk)


def hw_text(data: dict[str, list[dict]], now: float, state: dict | None = None) -> str:
    lines = ["<b>📝 과제 현황</b> (방금 이클래스 확인)"]
    todo_total = 0
    for course, rows in data.items():
        done = [r for r in rows if r.get("submitted")]
        todo = [r for r in rows if not r.get("submitted")]
        lines.append(f"\n<b>📚 {esc(course)}</b> · 제출 {len(done)}/{len(rows)}")
        for r in sorted(todo, key=lambda r: r.get("due") or 0):
            due = r.get("due")
            if due and due > now:
                todo_total += 1
                lines.append(f"⬜ {esc(r['name'])} · {fmt_dt(due)} · {fmt_left(due, now)} 남음")
            elif due:
                lines.append(f"❌ {esc(r['name'])} · {fmt_dt(due)} 마감 지남 (미제출)")
            else:
                lines.append(f"⬜ {esc(r['name'])} · 마감 정보 없음")
    tasks = [t for t in (state or {}).get("boards", {}).get("tasks", {}).values()
             if t.get("status") == "added" and t["deadline"] > now - 14 * 86400]
    if tasks:
        lines.append("\n<b>📌 게시판 과제</b> (질의응답 게시판 제출 확인)")
        for t in sorted(tasks, key=lambda t: t["deadline"]):
            if t.get("done"):
                lines.append(f"✅ {esc(t['course'])} · {esc(t['name'])}")
            elif t["deadline"] > now:
                todo_total += 1
                lines.append(f"⬜ {esc(t['course'])} · {esc(t['name'])} · {fmt_dt(t['deadline'])} · {fmt_left(t['deadline'], now)} 남음")
            else:
                lines.append(f"❌ {esc(t['course'])} · {esc(t['name'])} · 마감 지남 (제출 글 못 찾음)")
    und = undated_tasks(state or {}, now)
    if und:
        lines.append("\n<b>❓ 게시판 과제 (날짜 모름)</b>")
        for t in und:
            lines.append(f"⬜ {esc(t['course'])} · {esc(t['name'])} <code>{t['key']}</code>")
    lines.append(f"\n마감 전 미제출 <b>{todo_total}개</b>" + (f" + 날짜 모름 {len(und)}개" if und else ""))
    return "\n".join(lines)


def att_text(data: dict[str, list[dict]], items: list[Item] | None, now: float) -> str:
    vod_deadline = {(i.course, i.name): i for i in (items or []) if i.type == "vod"}
    lines = ["<b>🎬 동영상 출석 현황</b> (방금 이클래스 확인)", "O 출석 · ▲ 지각 · X 결석 · ⬜ 아직"]
    for course, rows in data.items():
        cnt = {k: sum(1 for r in rows if r["status"] == k) for k in ("O", "▲", "X")}
        left = [r for r in rows if r["status"] not in ("O", "▲", "X")]
        lines.append(f"\n<b>📚 {esc(course)}</b> · O {cnt['O']} · ▲ {cnt['▲']} · X {cnt['X']} · 남음 {len(left)}")
        for r in rows:
            if r["status"] in ("▲", "X"):
                lines.append(f"{r['status']} {esc(r['name'])} ({esc(r['learned'])}/{esc(r['required'])})")
        for r in left:
            it = vod_deadline.get((course, r["name"]))
            if it and it.deadline < now - 30 * 86400:
                continue
            when = ""
            if it:
                when = f" · {fmt_dt(it.deadline)}까지" if it.deadline > now else (
                    f" · 지각 {fmt_dt(it.late_deadline)}까지" if it.late_deadline and it.late_deadline > now else "")
            lines.append(f"⬜ {esc(r['name'])} ({esc(r['learned'] or '-')}/{esc(r['required'])}){when}")
    return "\n".join(lines)


def process_requests(tg: Telegram, state: dict) -> None:
    """/hw /att: 이클래스에 접속해서 바로 확인"""
    reqs = state.pop("requests", [])
    if not reqs:
        return
    if state.get("login_disabled"):
        tg.send(f"⛔ 자동 로그인이 멈춘 상태야: {esc(state['login_disabled'])}\n해결되면 /relogin")
        return
    try:
        cli = get_client(tg, state, urgent=True)
        if cli is None:
            if not state.get("login_disabled"):
                tg.send("🔐 로그인이 안 된 상태라 지금은 확인 못 해. /relogin 으로 다시 로그인할 수 있어")
            return
        items = fetch_items(cli, state, tg)
        now = time.time()
        if "hw" in reqs:
            send_long(tg, hw_text(cli.assignments(), now, state))
        if "att" in reqs:
            send_long(tg, att_text(cli.attendance(), items, now))
        save_session(state, cli)
    except Exception as e:
        log_error(state, f"request error: {type(e).__name__}: {e}")
        tg.send(f"⚠️ 이클래스 확인 실패: {esc(str(e))[:200]}")


def parse_pause(text: str, now: float) -> float:
    """'/pause' -> 무기한, '/pause 3h' / '3' -> 3시간, '/pause 2d' -> 2일"""
    m = re.search(r"(\d+)\s*([hdm시일분]?)", text)
    if not m:
        return float("inf")
    n, unit = int(m.group(1)), m.group(2)
    sec = {"d": 86400, "일": 86400, "m": 60, "분": 60}.get(unit, 3600)
    return now + n * sec


def is_paused(state: dict, now: float) -> bool:
    until = state.get("paused_until")
    if until is None:
        return False
    if now >= until:
        state.pop("paused_until", None)
        return False
    return True


# ---------------------------------------------------------------- 모드

# ---------------------------------------------------------------- 세션 (보안문자는 사람이 직접 입력)

def _fernet():
    from cryptography.fernet import Fernet
    seed = "eclass-alarm:" + os.environ["ECLASS_PW"] + ":" + os.environ["TG_BOT_TOKEN"]
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(seed.encode()).digest()))


def save_session(state: dict, cli: EclassClient) -> None:
    """세션 쿠키는 암호화해서 상태에 저장 (Secrets 없이는 못 푼다)."""
    state["session"] = _fernet().encrypt(json.dumps(cli.export_cookies()).encode()).decode()
    state.pop("session_dead", None)


def load_session(state: dict) -> dict | None:
    try:
        return json.loads(_fernet().decrypt(state["session"].encode()))
    except Exception:
        return None


def new_client(state: dict) -> EclassClient:
    cli = EclassClient(os.environ["ECLASS_ID"], os.environ["ECLASS_PW"])
    cli.load_cookies(load_session(state))
    return cli


def captcha_login(tg: Telegram, state: dict, cli: EclassClient) -> EclassClient | None:
    """보안문자 이미지를 텔레그램으로 보내고, 사람이 답장한 문자로 로그인."""
    for attempt in range(1, MAX_CAPTCHA_TRIES + 1):
        img = cli.start_login()
        if img is None:  # 보안문자가 없는 경우
            cli.finish_login(None)
            save_session(state, cli)
            return cli
        tg.send_photo(img, f"🔐 <b>이클래스 로그인이 필요해</b> ({attempt}/{MAX_CAPTCHA_TRIES})\n"
                           f"이미지 속 보안문자를 <b>답장으로</b> 보내줘 ({CAPTCHA_WAIT // 60}분 안에)")
        state["awaiting_captcha"] = True
        state.pop("captcha_answer", None)
        until = time.time() + CAPTCHA_WAIT
        while time.time() < until and "captcha_answer" not in state:
            handle_updates(tg, state, cached_items(state), {}, wait=20)
            save_state(state)
        state.pop("awaiting_captcha", None)
        answer = state.pop("captcha_answer", None)
        if answer is None:
            state["captcha_cooldown_until"] = time.time() + CAPTCHA_COOLDOWN
            tg.send("⌛ 답이 없어서 30분 뒤에 다시 물어볼게. 바로 하려면 /relogin")
            return None
        try:
            cli.finish_login(answer)
        except LoginError:
            if attempt < MAX_CAPTCHA_TRIES:
                tg.send("❌ 로그인 실패. 보안문자가 틀렸을 수 있어. 새 이미지 보낼게")
            continue
        save_session(state, cli)
        state["last_login_at"] = time.time()
        state.pop("captcha_cooldown_until", None)
        tg.send("✅ 이클래스 로그인 완료. 세션은 최대한 오래 유지할게")
        return cli
    state["login_disabled"] = f"보안문자 로그인 {MAX_CAPTCHA_TRIES}회 실패"
    tg.send(f"⛔ {MAX_CAPTCHA_TRIES}번 실패해서 계정 잠김을 막으려고 자동 로그인을 멈췄어.\n"
            "비번이 바뀌었으면 GitHub Secrets의 ECLASS_PW를 고친 뒤 /relogin")
    return None


def get_client(tg: Telegram, state: dict, urgent: bool) -> EclassClient | None:
    """저장된 세션으로 접속. 만료됐으면 (필요할 때만) 보안문자를 물어본다."""
    if state.get("login_disabled"):
        return None
    cli = new_client(state)
    if cli.is_logged_in():
        return cli
    state.setdefault("session_dead", time.time())
    since = time.time() - state.get("last_login_at", 0)
    if since < 15 * 60:  # 방금 로그인했는데 세션이 안 붙음 → 보안문자 반복 대신 기록하고 쉼
        names = sorted((load_session(state) or {}).keys())
        log_error(state, f"로그인 {int(since)}초 만에 세션 끊김 (쿠키: {names})")
        state["captcha_cooldown_until"] = time.time() + CAPTCHA_COOLDOWN
        tg.send("⚠️ 로그인은 됐는데 세션이 바로 끊겼어. 30분 쉬었다가 다시 해볼게 (/debug 로 원인 확인)")
        return None
    if time.time() < state.get("captcha_cooldown_until", 0):
        return None
    hour = datetime.now(KST).hour
    if not urgent and not (8 <= hour < 24):  # 급하지 않으면 밤에는 안 물어봄
        return None
    return captcha_login(tg, state, cli)


def collect(state: dict, tg: Telegram, urgent: bool = True) -> list[Item] | None:
    try:
        cli = get_client(tg, state, urgent)
        if cli is None:
            return None
        items = fetch_items(cli, state, tg)
        save_session(state, cli)
        state.pop("force_refresh", None)
        state.pop("fail_count", None)
        state.pop("retry_after", None)
        if state.pop("fail_since", None) and state.get("last_error_notice", 0) > time.time() - 6 * 3600:
            tg.send("✅ 이클래스 접속 다시 정상")
            state["last_error_notice"] = 0
        return items
    except LoginError as e:  # 로그인 실패는 재시도하지 않는다 (계정 잠김 방지)
        print(f"login disabled: {e}", file=sys.stderr)
        state["login_disabled"] = str(e)
        tg.send(f"⛔ {esc(str(e))}\n계정 잠김을 막으려고 <b>자동 로그인을 멈췄어.</b> "
                "로그인 문제가 해결되면 /relogin 을 보내줘.")
        return None
    except Exception as e:  # 네트워크 오류 등: 잠깐이면 조용히, 1시간 넘게 계속되면 알림
        log_error(state, f"collect error: {type(e).__name__}: {e}")
        now = time.time()
        since = state.setdefault("fail_since", now)
        n = state["fail_count"] = state.get("fail_count", 0) + 1
        state["retry_after"] = now + min(1800, 60 * 2 ** n)  # 2분, 4분, 8분 … 최대 30분 간격
        if now - since > 3600 and now - state.get("last_error_notice", 0) > 6 * 3600:
            tg.send(f"⚠️ 이클래스에 {int((now - since) // 60)}분째 접속이 안 돼 (학교 서버 문제일 가능성).\n"
                    "그동안은 마지막으로 확인한 목록 기준으로 알림을 보내. 제출 여부는 직접 확인해줘.")
            state["last_error_notice"] = now
        return None


def board_items(state: dict) -> list[Item]:
    out = []
    for key, t in state.get("boards", {}).get("tasks", {}).items():
        if t.get("status") in ("added", "pending"):  # 예전 확인 대기 항목도 자동 포함
            out.append(Item(cmid=key, course=t["course"], type="board", name=t["name"],
                            deadline=t["deadline"], done=bool(t.get("done")), url=t["url"]))
    return out


def propose_text(t: dict) -> str:
    return (f"<b>📌 게시판 과제 자동 추가</b>\n"
            f"📚 {esc(t['course'])}\n"
            f"📝 {esc(t['name'])}\n"
            f"🕐 {fmt_dt(t['deadline'])} 마감\n"
            f"💬 …{esc(t['snippet'])}\n"
            f"<a href=\"{esc(t['url'])}\">공지 보기</a>\n"
            f"{via_line(t)}\n"
            f"마감 3시간·1시간 전에 알림이 가. 과제가 아니면 [빼기].")


def via_line(t: dict) -> str:
    if t.get("via") == "email":
        to = f" (<code>{esc(t['addr'])}</code>)" if t.get("addr") else ""
        return f"📮 <b>메일 제출</b>{to} — 자동 확인이 안 되니까 보내고 나면 <b>[✅ 제출함]</b> 눌러줘"
    if t.get("via") == "qna":
        return "📮 질의응답 게시판 제출 — 네 글이 올라오면 자동으로 제출 처리"
    return "📮 제출 방법 불명확 — 내고 나면 [✅ 제출함] 눌러줘"


def mark_done(state: dict, key: str) -> dict | None:
    t = state.get("boards", {}).get("tasks", {}).get(key)
    if not t:
        return None
    t.update(done=True, manual_done=True)
    for d in state.get("items", []):
        if d.get("cmid") == key:
            d["done"] = True
    return t


def undated_text(t: dict, key: str = "") -> str:
    src = "사진 공지라 글자를 읽어봤는데" if t.get("ocr") else "본문에서"
    return (f"<b>📌 게시판 과제 추가 (날짜 모름)</b>\n"
            f"📚 {esc(t['course'])}\n📝 {esc(t['name'])}\n"
            f"({src} 마감 날짜를 못 찾아서 '날짜 모름'으로 목록에 넣어뒀어)\n<a href=\"{esc(t['url'])}\">공지 보기</a>\n"
            f"날짜를 알면 <b>[📅 날짜 정하기]</b>를 누르거나, 이 메시지에 <b>답장</b>으로 <code>12/6 18:00</code>")


def set_task_date(state: dict, key: str, ts: int) -> dict | None:
    task = state.get("boards", {}).get("tasks", {}).get(key)
    if not task:
        return None
    task.update(deadline=int(ts), status="added")
    cached = [d for d in state.get("items", []) if d.get("cmid") != key]
    cached.append(asdict(next(i for i in board_items(state) if i.cmid == key)))
    state["items"] = sorted(cached, key=lambda d: d["deadline"])
    return task


def task_buttons(key: str, t: dict) -> list[list[tuple[str, str]]]:
    if t["status"] == "ignored":
        return [[("↩ 되돌리기", f"badd:{key}")]]
    row = [("📅 날짜 " + ("변경" if t.get("deadline") else "정하기"), f"dpick:{key}")]
    if not t.get("done"):
        row.append(("✅ 제출함", f"bdone:{key}"))
    return [row, [("❌ 과제 아님 (빼기)", f"bign:{key}")]]


def send_task_cards(tg: Telegram, state: dict, now: float, removed: bool = False) -> None:
    """게시판·직접추가 과제를 하나씩 버튼 달아서 다시 보냄 (예전 메시지 버튼이 안 될 때)"""
    tasks = state.get("boards", {}).get("tasks", {})
    recent = lambda t: (t["deadline"] == 0 and t.get("posted", 0) > now - 30 * 86400) or t["deadline"] > now - 7 * 86400
    pick = [(k, t) for k, t in tasks.items() if recent(t) and (t["status"] == "ignored") == removed]
    pick.sort(key=lambda kv: kv[1]["deadline"] or 9e12)
    if not pick:
        tg.send("뺀 과제 없음" if removed else "게시판·직접추가 과제 없음 (뺀 것: /removed)")
        return
    tg.send(f"<b>{'🗑 뺀 과제' if removed else '📌 게시판·직접추가 과제'} {len(pick)}개</b>"
            + ("" if removed else "\n버튼으로 날짜 지정/변경, 과제 아니면 빼기. 뺀 건 /removed 에서 되돌릴 수 있어"))
    for k, t in pick:
        when = fmt_dt(t["deadline"]) if t["deadline"] else "❓ 날짜 모름"
        mark = "✅ 제출 확인됨" if t.get("done") else ""
        mid = tg.send(f"{'🗑' if removed else '📌'} <b>{esc(t['course'])}</b> · {esc(t['name'])}\n"
                      f"🕐 {when} {mark}\n{via_line(t) if not t.get('done') else ''}\n<a href=\"{esc(t['url'])}\">공지 보기</a>",
                      buttons=task_buttons(k, t))
        state.setdefault("date_msgs", {})[str(mid)] = k


def day_picker(key: str, now: float, days: int = 21) -> list[list[tuple[str, str]]]:
    """오늘부터 3주 날짜 버튼 (한 줄 4개)"""
    base = datetime.fromtimestamp(now, KST)
    btns = []
    for i in range(days):
        d = base + timedelta(days=i)
        label = ("오늘 " if i == 0 else "내일 " if i == 1 else "") + f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"
        btns.append((label, f"dday:{key}:{d:%y%m%d}"))
    rows = [btns[i:i + 4] for i in range(0, len(btns), 4)]
    rows.append([("✖ 취소", f"dcancel:{key}")])
    return rows


def time_picker(key: str, ymd: str) -> list[list[tuple[str, str]]]:
    times = ["2359", "2300", "2200", "1800", "1200", "0900"]
    lab = lambda t: f"{t[:2]}:{t[2:]}"
    row = [(lab(t), f"dset:{key}:{ymd}:{t}") for t in times]
    return [row[:3], row[3:], [("⬅ 날짜 다시", f"dpick:{key}")]]


def undated_tasks(state: dict, now: float | None = None) -> list[dict]:
    now = now or time.time()
    return [dict(t, key=k) for k, t in state.get("boards", {}).get("tasks", {}).items()
            if t.get("status") == "undated" and not t.get("done") and t.get("posted", 0) > now - 30 * 86400]


def parse_add(text: str, now: float) -> dict | None:
    """/add 과목 과제이름 12/6 [23:59]"""
    m = re.match(r"^/add\s+(\S+)\s+(.+?)\s+(\d{1,2})[/.](\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?\s*$", text)
    if not m:
        return None
    course, name, mo, d, h, mi = m.groups()
    year = datetime.fromtimestamp(now, KST).year
    try:
        dt = datetime(year, int(mo), int(d), int(h or 23), int(mi or 59), tzinfo=KST)
    except ValueError:
        return None
    if dt.timestamp() < now - 60 * 86400:
        dt = dt.replace(year=year + 1)
    return {"course": course, "name": name, "deadline": int(dt.timestamp())}


def fetch_items(cli: EclassClient, state: dict, tg: Telegram) -> list[Item]:
    """과제/동영상 + 게시판 과제 수집 → 캐시 저장. 새 게시판 과제 후보는 확인 버튼과 함께 전송."""
    items = cli.collect()
    bstate = state.setdefault("boards", {})
    first_scan = "seen2" not in bstate  # 새 서버 첫 실행: 기존 글은 조용히 등록하고 요약만
    try:
        new_keys = cli.scan_boards(bstate)
        if first_scan and new_keys:
            n_und = sum(1 for k in new_keys if bstate["tasks"][k]["status"] == "undated")
            tg.send(f"📌 게시판 과제 {len(new_keys)}개를 목록에 넣었어 (날짜 모름 {n_und}개).\n"
                    "/tasks 로 확인하고 날짜 지정·빼기 할 수 있어")
            new_keys = []
        for key in new_keys:
            t = bstate["tasks"][key]
            if t["status"] == "undated":
                mid = tg.send(undated_text(t, key) + "\n" + via_line(t),
                              buttons=[[("📅 날짜 정하기", f"dpick:{key}"), ("✅ 제출함", f"bdone:{key}")],
                                       [("❌ 과제 아님 (빼기)", f"bign:{key}")]])
                state.setdefault("date_msgs", {})[str(mid)] = key
            else:
                tg.send(propose_text(t), buttons=[[("✅ 제출함", f"bdone:{key}"), ("❌ 과제 아님 (빼기)", f"bign:{key}")]])
    except Exception as e:  # 게시판 쪽 오류가 기본 알림을 막지 않게
        log_error(state, f"board scan error: {type(e).__name__}: {e}")
    items = sorted(items + board_items(state), key=lambda i: i.deadline)
    state["items"] = [asdict(i) for i in items]
    state["fetched_at"] = time.time()
    return items


def cached_items(state: dict) -> list[Item] | None:
    if "items" not in state:
        return None
    return [Item(**d) for d in state["items"]]


def need_refresh(state: dict, now: float) -> str | None:
    """로그인이 필요한 이유를 반환. None이면 이번 실행은 로그인하지 않는다."""
    if state.get("login_disabled"):
        return None
    if state.get("force_refresh"):
        return "요청"
    if now < state.get("retry_after", 0):  # 접속 실패 뒤엔 점점 길게 쉬었다가 재시도
        return None
    items = cached_items(state)
    if items is None:
        return "캐시 없음"
    if now - state.get("fetched_at", 0) >= REFRESH_HOURS * 3600:
        return "정기 확인"
    if imminent(items, now) and now - state.get("fetched_at", 0) >= IMMINENT_REFRESH:
        return "마감 임박"  # 마감 3시간 안 미완료가 있을 때도 이클래스 접속은 10분에 한 번
    return None


IMMINENT_REFRESH = 600


def imminent(items: list[Item] | None, now: float) -> bool:
    return any(not it.done and 0 < it.deadline - now <= WINDOWS[-1][1] + ALERT_MARGIN for it in items or [])


def due_alerts(items: list[Item], acked: dict, now: float) -> list[tuple[Item, int, str]]:
    out = []
    for it in items:
        if it.done or it.deadline <= now:
            continue
        left = it.deadline - now
        for level, window, title in WINDOWS:  # 1시간 창을 먼저 검사
            if left <= window:
                if f"{it.cmid}:{level}" not in acked:
                    out.append((it, level, title))
                break
    return out


REMIND_BEFORE = 24 * 3600


def remind_day_before(tg: Telegram, state: dict, items: list[Item], now: float) -> None:
    """마감 하루 전 리마인드: 항목당 한 번만, 반복·확인 버튼 없음 (로그인 없이 캐시 기준)"""
    sent = state.setdefault("reminded", {})
    due = [i for i in items if not i.done and WINDOWS[-1][1] < i.deadline - now <= REMIND_BEFORE
           and sent.get(i.cmid) != i.deadline]
    if not due:
        return
    lines = ["<b>📅 내일 마감 리마인드</b>"]
    for i in sorted(due, key=lambda i: i.deadline):
        lines.append(f"⬜ {fmt_dt(i.deadline)} [{i.label}] {esc(i.course)} · {esc(i.name)} ({fmt_left(i.deadline, now)} 남음)")
        sent[i.cmid] = i.deadline  # 마감이 바뀌면 다시 리마인드
    lines.append("\n3시간 전부터는 [확인] 누를 때까지 알림이 와")
    tg.send("\n".join(lines))
    cutoff = now - 3 * 86400
    state["reminded"] = {k: v for k, v in sent.items() if v > cutoff}


QUICK_LIMIT = 5  # 한 번에 가볍게 확인할 최대 항목 수


def quick_check(tg: Telegram, state: dict, now: float) -> None:
    """마감 3시간 안 미완료 항목만 페이지 1장씩 열어 제출 여부 확인 (1분 간격, 로그인 세션 있을 때만)"""
    if state.get("login_disabled") or state.get("awaiting_captcha") or now < state.get("retry_after", 0):
        return
    items = [i for i in (cached_items(state) or []) if not i.done
             and 0 < i.deadline - now <= WINDOWS[-1][1] + ALERT_MARGIN][:QUICK_LIMIT]
    if not items:
        return
    try:
        cli = new_client(state)
        if not cli.is_logged_in():
            return  # 세션이 끊겼으면 10분 전체 확인 때 처리
        courses = {v: k for k, v in parse_courses_safe(cli).items()}
        done_now = []
        for it in items:
            if it.type == "board":
                continue  # 게시판 과제는 [제출함] 버튼 또는 10분 확인으로
            ok = cli.is_done_now(it.type, it.cmid, courses.get(it.course))
            if ok:
                done_now.append(it)
        for it in done_now:
            for d in state.get("items", []):
                if d.get("cmid") == it.cmid:
                    d["done"] = True
            tg.send(f"✅ 제출 확인! 알림 껐어: {esc(it.course)} · {esc(it.name)}")
        save_session(state, cli)
    except Exception as e:
        log_error(state, f"quick check: {type(e).__name__}: {e}")


def parse_courses_safe(cli: EclassClient) -> dict[str, str]:
    from eclass_alarm.eclass import parse_courses
    return parse_courses(cli.main_html)


def run_check(tg: Telegram, state: dict) -> None:
    pending: dict[str, dict] = {}
    handle_updates(tg, state, cached_items(state), pending)  # 명령어는 로그인 없이 캐시로 응답
    process_requests(tg, state)
    start = now = time.time()
    if is_paused(state, now) and not state.get("force_refresh"):
        print("paused")
        return
    remind_day_before(tg, state, cached_items(state) or [], now)
    reason = need_refresh(state, now)
    cached = cached_items(state)
    soon = imminent(cached, now)
    if reason is None and not soon:
        print("skip: 마감 임박 항목 없음, 로그인 안 함")
        return
    was_forced = state.get("force_refresh")
    items = None
    if reason:
        print(f"refresh: {reason}")
        items = collect(state, tg, urgent=reason in ("마감 임박", "요청", "캐시 없음"))
    if items is None and soon and not state.get("awaiting_captcha"):
        quick_check(tg, state, now)  # 10분 사이엔 임박 항목만 가볍게 확인
        items = cached_items(state)  # 이클래스를 안 열 때(10분 사이)나 장애 때도 알림은 마지막 목록 기준으로
    if items is None:
        return
    if was_forced:
        tg.send(list_text(items, now, days=7, include_done=False, title="<b>🔄 새로 확인함 · 미완료 (7일)</b>",
                          undated=undated_tasks(state, now)))
    if is_paused(state, now):
        return
    for it, level, title in due_alerts(items, state.get("acked", {}), now):
        pending[f"{it.cmid}:{level}"] = {"item": it, "title": title, "msg": None, "count": 0, "last": 0}
    print(f"items={len(items)} pending_alerts={len(pending)}")

    while pending and time.time() - start < LOOP_SECONDS:
        now = time.time()
        for key, p in list(pending.items()):
            if p["item"].deadline <= now:
                pending.pop(key)
                continue
            if now - p["last"] >= RESEND_SECONDS:
                if p["msg"]:
                    tg.delete(p["msg"])  # 이전 메시지 지우고 새로 보내서 다시 울리게
                p["count"] += 1
                btns = [[("✅ 확인 (알림 끄기)", f"ack:{key}")]]
                if p["item"].type == "board":
                    btns[0].append(("📮 제출함", f"bdone:{p['item'].cmid}"))
                p["msg"] = tg.send(alert_text(p["item"], p["title"], now, p["count"]), buttons=btns)
                p["last"] = now
        handle_updates(tg, state, items, pending, wait=10)
        process_requests(tg, state)
        save_state(state)


def run_weekly(tg: Telegram, state: dict) -> None:
    items = collect(state, tg, urgent=False) or cached_items(state)
    if items is None:
        return
    now = time.time()
    d = datetime.fromtimestamp(now, KST)
    tg.send(list_text(items, now, days=7, title=f"<b>🗓 주간 일정 ({d.month}/{d.day}~)</b>\n투두메이트에 옮겨 적기!",
                      undated=undated_tasks(state, now)))


def run_test(tg: Telegram, state: dict) -> None:
    tg.send("🔧 연결 테스트 시작")
    items = collect(state, tg)
    if items is None:
        return
    now = time.time()
    todo = [i for i in items if not i.done and i.deadline > now]
    tg.send(f"✅ 이클래스 로그인 성공\n수집 {len(items)}개 · 마감 전 미완료 {len(todo)}개")
    tg.send(list_text(items, now, days=14, title="<b>📅 앞으로 14일 일정 (테스트)</b>"))
    state["requests"] = ["hw", "att"]
    process_requests(tg, state)
    tg.send("🔔 반복 알림 테스트: 아래 버튼 누르면 끝",
            buttons=[[("✅ 확인 (알림 끄기)", "ack:test")]])
    handle_updates(tg, state, items, {}, wait=0)


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "check"
    tg = Telegram(os.environ["TG_BOT_TOKEN"], os.environ["TG_CHAT_ID"])
    state = load_state()
    try:
        {"check": run_check, "weekly": run_weekly, "test": run_test}[mode](tg, state)
    finally:
        save_state(state)


if __name__ == "__main__":
    main()
