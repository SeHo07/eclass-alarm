"""네트워크 없이 파서/알림 로직 검증. 실행: python -m pytest -q"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import main  # noqa: E402
from eclass_alarm.eclass import (_parse_kst, merge, parse_action_events,  # noqa: E402
                                 parse_course_page, parse_courses)

VOD_DONE = """<li class="activity vod modtype_vod " id="module-141477"><div class="activityinstance">
<a href="https://eclass.dongguk.edu/mod/vod/view.php?id=141477"><span class="instancename">1주차 1차시 강의1<span class="accesshide "> 동영상</span></span></a>
<span class="displayoptions"><span class="text-ubstrap">&nbsp;2026-09-01 00:00:00 ~ 2026-09-07 23:59:59 <span class="text-late">(지각 : 2026-09-14 23:59:59)</span></span></span></div>
<span class="actions"><span class="completionstr mr-2">이수완료</span><span class="autocompletion"><img class="icon" src="https://eclass.dongguk.edu/theme/image.php/coursemosv2/core/1/i/completion-auto-y"></span></span></li>"""

VOD_TODO = """<li class="activity vod modtype_vod " id="module-141500"><div class="activityinstance">
<a href="https://eclass.dongguk.edu/mod/vod/view.php?id=141500"><span class="instancename">13주차 1차시 강의1<span class="accesshide "> 동영상</span></span></a>
<span class="displayoptions"><span class="text-ubstrap">&nbsp;2026-11-24 00:00:00 ~ 2026-11-30 23:59:59 <span class="text-late">(지각 : 2026-12-07 23:59:59)</span></span></span></div>
<span class="actions"><span class="completionstr mr-2"></span><span class="autocompletion"><img class="icon" src="https://eclass.dongguk.edu/theme/image.php/coursemosv2/core/1/i/completion-auto-n"></span></span></li>"""

ASSIGN_DONE = """<li class="activity assign modtype_assign " id="module-176179"><a href="https://eclass.dongguk.edu/mod/assign/view.php?id=176179"><span class="instancename">11주차 과제</span></a>
<span class="actions"><span class="completionstr mr-2">이수완료</span><span class="autocompletion"><img src="x/i/completion-auto-y"></span></span></li>"""

MAIN = """<a href="https://eclass.dongguk.edu/course/view.php?id=59725">교과
기업가정신과 리더십 - 2분반 [창업교육센터] (2학기)
이창영</a><a href="https://eclass.dongguk.edu/course/view.php?id=55780">자율강좌
[학생]2026_인권존중교육(한국어)
자율강좌관리자</a>"""


def ev(eid, cmid, name, ts, mod="assign", etype="due", actionable=True):
    return {"id": eid, "name": name, "modulename": mod, "eventtype": etype, "timesort": ts,
            "url": f"https://eclass.dongguk.edu/mod/{mod}/view.php?id={cmid}",
            "course": {"fullname": "공학선형대수학"},
            "action": {"actionable": actionable}}


def test_parse_courses():
    c = parse_courses(MAIN)
    assert c == {"59725": "기업가정신과 리더십", "55780": "[학생]2026_인권존중교육(한국어)"}


def test_parse_course_page():
    items, comp = parse_course_page(f"<ul>{VOD_DONE}{VOD_TODO}{ASSIGN_DONE}</ul>", "기업가정신")
    assert [i.cmid for i in items] == ["141477", "141500"]
    assert items[0].done and not items[1].done
    assert items[1].name == "13주차 1차시 강의1"
    assert items[1].deadline == _parse_kst("2026-11-30 23:59:59")
    assert items[1].late_deadline == _parse_kst("2026-12-07 23:59:59")
    assert comp == {"141477": True, "141500": False, "176179": True}


def test_action_events_and_merge():
    ts = _parse_kst("2026-11-25 23:59")
    api = parse_action_events([
        ev(1, 177322, "12주차 과제 is due", ts),
        ev(2, 176179, "11주차 과제 is due", ts),                      # 페이지에선 완료 → done
        ev(3, 141500, "13주차 : Progress stop", ts, "vod", "stop"),  # 페이지 항목과 중복
        ev(4, 999, "퀴즈 열림", ts, "quiz", "open"),                  # 시작 이벤트 제외
        ev(5, 998, "제출 불가", ts, actionable=False),               # actionable 아님 제외
    ])
    assert [i.cmid for i in api] == ["177322", "176179", "141500"]
    assert api[0].name == "12주차 과제"
    page, comp = parse_course_page(f"<ul>{VOD_TODO}{ASSIGN_DONE}</ul>", "x")
    merged = {i.cmid: i for i in merge(page, api, comp)}
    assert set(merged) == {"177322", "176179", "141500"}
    assert merged["176179"].done and not merged["177322"].done
    assert merged["141500"].course == "x"  # 페이지 정보 우선


def _item(cmid, left_sec, done=False, now=1_800_000_000):
    from eclass_alarm.eclass import Item
    return Item(cmid=cmid, course="c", type="assign", name=f"n{cmid}", deadline=now + left_sec, done=done, url="u")


def test_due_alerts_levels_and_ack():
    now = 1_800_000_000
    items = [_item("a", 2 * 3600, now=now), _item("b", 30 * 60, now=now), _item("c", 5 * 3600, now=now),
             _item("d", 20 * 60, done=True, now=now), _item("e", -60, now=now)]
    got = {(i.cmid, lvl) for i, lvl, _ in main.due_alerts(items, {}, now)}
    assert got == {("a", 1), ("b", 2)}
    # 3시간 알림을 확인해도 1시간 알림은 다시 울려야 함
    got = {(i.cmid, lvl) for i, lvl, _ in main.due_alerts(items, {"a:1": 1, "b:1": 1}, now)}
    assert got == {("a", 1), ("b", 2)} - {("a", 1)}
    got = {(i.cmid, lvl) for i, lvl, _ in main.due_alerts(items, {"b:2": 1}, now)}
    assert got == {("a", 1)}


class FakeTG:
    chat_id = "1"

    def __init__(self, ups):
        self.ups, self.sent, self.edited = ups, [], []

    def updates(self, offset, wait=0):
        u, self.ups = self.ups, []
        return u

    def send(self, text, buttons=None):
        self.sent.append(text)
        return len(self.sent)

    def edit(self, mid, text, buttons=None):
        self.edited.append((mid, text, buttons))

    def answer_callback(self, cid, text=""):
        pass

    def delete(self, mid):
        pass


def test_handle_ack_button_and_word():
    now = 1_800_000_000
    it = _item("a", 1800, now=now)
    pending = {"a:2": {"item": it, "msg": 7}, "b:1": {"item": _item("b", 9000, now=now), "msg": 8}}
    state = {}
    tg = FakeTG([{"update_id": 10, "callback_query": {"id": "x", "data": "ack:a:2",
                                                      "message": {"message_id": 7, "chat": {"id": 1}}}}])
    main.handle_updates(tg, state, [it], pending)
    assert "a:2" in state["acked"] and "a:2" not in pending and state["tg_offset"] == 11
    tg.ups = [{"update_id": 11, "message": {"chat": {"id": 1}, "text": "확인"}}]
    main.handle_updates(tg, state, [it], pending)
    assert not pending and "b:1" in state["acked"]
    # 다른 사람이 보낸 메시지는 무시
    tg.ups = [{"update_id": 12, "message": {"chat": {"id": 999}, "text": "/list"}}]
    n = len(tg.sent)
    main.handle_updates(tg, state, [it], {})
    assert len(tg.sent) == n


def test_list_text():
    now = 1_800_000_000
    txt = main.list_text([_item("a", 3600, now=now), _item("b", 7200, done=True, now=now)], now)
    assert "⬜" in txt and "✅" in txt and "미완료 1개 / 전체 2개" in txt


def test_pause_and_resume():
    now = 1_800_000_000
    assert main.parse_pause("/pause", now) == float("inf")
    assert main.parse_pause("/pause 3h", now) == now + 3 * 3600
    assert main.parse_pause("/pause 2d", now) == now + 2 * 86400
    assert main.parse_pause("일시정지 5", now) == now + 5 * 3600
    state = {}
    tg = FakeTG([{"update_id": 1, "message": {"chat": {"id": 1}, "text": "/pause 2h"}}])
    main.handle_updates(tg, state, [], {})
    assert state["paused_until"] > 0
    assert main.is_paused({"paused_until": now + 10}, now)
    st = {"paused_until": now - 1}
    assert not main.is_paused(st, now) and "paused_until" not in st
    tg.ups = [{"update_id": 2, "message": {"chat": {"id": 1}, "text": "/resume"}}]
    main.handle_updates(tg, state, [], {})
    assert "paused_until" not in state
    # 무기한 정지도 JSON 저장/복원 가능
    import json
    assert json.loads(json.dumps({"p": float("inf")}))["p"] == float("inf")


def test_need_refresh():
    from dataclasses import asdict
    now = 1_800_000_000
    base = {"fetched_at": now - 600}
    assert main.need_refresh({}, now) == "캐시 없음"
    # 마감 먼 미완료 + 완료된 임박 항목 → 로그인 안 함
    st = dict(base, items=[asdict(_item("a", 10 * 3600, now=now)), asdict(_item("b", 3600, done=True, now=now))])
    assert main.need_refresh(st, now) is None
    # 미완료가 3시간 안 → 로그인
    st["items"].append(asdict(_item("c", 2 * 3600, now=now)))
    assert main.need_refresh(st, now) == "마감 임박"
    # 오래된 캐시 → 정기 확인
    assert main.need_refresh({"fetched_at": now - 4 * 3600, "items": []}, now) == "정기 확인"
    assert main.need_refresh({"fetched_at": now, "items": [], "force_refresh": True}, now) == "요청"


def test_run_check_skips_login(monkeypatch):
    from dataclasses import asdict
    called = []
    monkeypatch.setattr(main, "collect", lambda st, tg, **k: called.append(1) or [])
    monkeypatch.setattr(main, "LOOP_SECONDS", 0)
    now = main.time.time()
    st = {"fetched_at": now, "items": [asdict(_item("a", 10 * 3600, now=int(now)))]}
    main.run_check(FakeTG([]), st)
    assert not called
    st["items"].append(asdict(_item("b", 3600, now=int(now))))
    st["fetched_at"] = now - 700  # 마감 임박 + 10분 지남 → 이클래스 확인
    main.run_check(FakeTG([]), st)
    assert called

ATT = """<table class="table table-bordered user_progress_table"><thead><tr><th></th><th>강의 자료</th><th>출석인정 요구시간</th><th>총 학습시간</th><th>출석</th><th>주차 출석</th></tr></thead><tbody>
<tr><td class="text-center" rowspan="2">9주차</td><td class="text-center">1차시</td><td class="text-left">9주차 1차시 강의1</td><td class="text-center hidden-xs">50:00</td><td class="text-center">55:38<br>1회 열람</td><td class="text-center">▲</td><td class="text-center" rowspan="2">▲</td></tr>
<tr><td class="text-center">2차시</td><td class="text-left">9주차 2차시 강의1</td><td class="text-center hidden-xs">01:00:00</td><td class="text-center">01:06:591회 열람</td><td class="text-center">O</td></tr>
<tr><td class="text-center">13주차</td><td class="text-center">1차시</td><td class="text-left">13주차 1차시 강의1</td><td class="text-center hidden-xs">45:00</td><td class="text-center">-</td><td class="text-center"></td><td class="text-center"></td></tr>
</tbody></table>"""

ASSIGN_VIEW = """<table class="generaltable submissionstatustable"><tbody>
<tr><td class="cell c0">제출 여부</td><td class="submissionstatussubmitted cell c1 lastcol">제출 완료</td></tr>
<tr><td class="cell c0">종료 일시</td><td class="cell c1 lastcol">2026-11-18 23:59</td></tr>
<tr><td class="cell c0">마감까지 남은 기한</td><td class="latesubmission cell c1 lastcol">과제 제출이 42 분 47 초 늦었습니다.</td></tr></tbody></table>"""

ASSIGN_VIEW_TODO = ASSIGN_VIEW.replace("제출 완료", "제출 안 함").replace("2026-11-18", "2026-11-25").replace(
    "과제 제출이 42 분 47 초 늦었습니다.", "6 일 22 시간")


def test_parse_attendance():
    from eclass_alarm.eclass import parse_attendance
    rows = parse_attendance(ATT)
    assert [(r["week"], r["name"], r["learned"], r["status"]) for r in rows] == [
        ("9주차", "9주차 1차시 강의1", "55:38", "▲"),
        ("9주차", "9주차 2차시 강의1", "01:06:59", "O"),
        ("13주차", "13주차 1차시 강의1", "-", ""),
    ]


def test_parse_assign_view_and_list():
    from eclass_alarm.eclass import parse_assign_view, parse_course_assigns
    a = parse_assign_view(ASSIGN_VIEW)
    assert a == {"submitted": True, "due": _parse_kst("2026-11-18 23:59"), "late": True}
    b = parse_assign_view(ASSIGN_VIEW_TODO)
    assert b["submitted"] is False and not b["late"]
    lst = parse_course_assigns(f"<ul>{ASSIGN_DONE}</ul>")
    assert lst == [{"cmid": "176179", "name": "11주차 과제", "done": True}]


def test_reports_render_and_request_flow(monkeypatch):
    now = _parse_kst("2026-11-20 18:00")
    hw = main.hw_text({"공선대": [
        {"name": "11주차 과제", "submitted": True, "due": None},
        {"name": "12주차 과제", "submitted": False, "due": _parse_kst("2026-11-25 23:59")},
        {"name": "9주차 과제", "submitted": False, "due": _parse_kst("2026-11-01 23:59")},
    ]}, now)
    assert "제출 1/3" in hw and "⬜ 12주차 과제" in hw and "❌ 9주차 과제" in hw and "미제출 <b>1개</b>" in hw
    from eclass_alarm.eclass import parse_attendance, Item
    vod = Item(cmid="1", course="기업가", type="vod", name="13주차 1차시 강의1",
               deadline=_parse_kst("2026-11-30 23:59:59"), done=False, url="u")
    att = main.att_text({"기업가": parse_attendance(ATT)}, [vod], now)
    assert "O 1 · ▲ 1 · X 0 · 남음 1" in att and "11/30(월) 23:59까지" in att
    # 명령어 → requests 큐
    st = {}
    tg = FakeTG([{"update_id": 1, "message": {"chat": {"id": 1}, "text": "/hw"}},
                 {"update_id": 2, "message": {"chat": {"id": 1}, "text": "출석"}}])
    main.handle_updates(tg, st, None, {})
    assert st["requests"] == ["hw", "att"]


def test_send_long_splits():
    tg = FakeTG([])
    main.send_long(tg, "\n".join("x" * 100 for _ in range(100)), limit=1000)
    assert len(tg.sent) > 1 and all(len(m) <= 1100 for m in tg.sent)


def test_board_task_flow():
    now = main.time.time()

    class FakeCli:
        def collect(self):
            return []

        def scan_boards(self, bstate):
            bstate.setdefault("tasks", {})["b1-0"] = {
                "course": "불교와인간", "cid": "59515", "name": "중간보고서 관련 공지", "deadline": int(now + 2 * 3600),
                "snippet": "4. 기한: 11월 22일(일) 24:00까지", "posted": int(now - 86400), "keywords": ["중간보고"],
                "status": "added", "done": False, "url": "https://eclass.dongguk.edu/x"}
            return ["b1-0"]

    st = {"boards": {"seen2": []}}  # 첫 스캔 아님
    tg = FakeTG([])
    items = main.fetch_items(FakeCli(), st, tg)
    assert "자동 추가" in tg.sent[0] and [i.cmid for i in items] == ["b1-0"]  # 바로 일정에 들어감
    assert [d["cmid"] for d in st["items"]] == ["b1-0"]
    its = main.board_items(st)
    assert [(i.cmid, lvl) for i, lvl, _ in main.due_alerts(its, {}, now)] == [("b1-0", 1)]
    # 제출 확인되면 알림 없음
    st["boards"]["tasks"]["b1-0"]["done"] = True
    assert main.due_alerts(main.board_items(st), {}, now) == []
    # 빼기 버튼 → 일정에서 제거
    tg.ups = [{"update_id": 6, "callback_query": {"id": "c", "data": "bign:b1-0",
                                                 "message": {"message_id": 1, "chat": {"id": 1}}}}]
    main.handle_updates(tg, st, [], {})
    assert st["boards"]["tasks"]["b1-0"]["status"] == "ignored" and st["items"] == []


class FakeCli:
    """보안문자 로그인 흐름 테스트용 가짜 클라이언트"""
    alive = False
    answers = []

    def __init__(self, *a):
        self.cookies = {}

    def load_cookies(self, c):
        self.cookies = c or {}

    def export_cookies(self):
        return {"MoodleSession": "abc"}

    def is_logged_in(self):
        return FakeCli.alive

    def start_login(self):
        return b"PNG"

    def finish_login(self, cap):
        FakeCli.answers.append(cap)
        if cap != "A1B2C":
            raise main.LoginError("틀림")
        FakeCli.alive = True


class PhotoTG(FakeTG):
    def __init__(self, replies):
        super().__init__([])
        self.replies, self.photos = list(replies), 0

    def send_photo(self, img, caption, buttons=None):
        self.photos += 1
        if self.replies:  # 사진을 받은 뒤 사람이 답장
            self.ups = [{"update_id": 100 + self.photos, "message": {"chat": {"id": 1}, "text": self.replies.pop(0)}}]
        return 1


def _env(monkeypatch):
    monkeypatch.setattr(main, "EclassClient", FakeCli)
    monkeypatch.setenv("ECLASS_ID", "x")
    monkeypatch.setenv("ECLASS_PW", "y")
    monkeypatch.setenv("TG_BOT_TOKEN", "t")
    FakeCli.alive, FakeCli.answers = False, []


def test_captcha_relay_login(monkeypatch):
    _env(monkeypatch)
    st, tg = {}, PhotoTG(["wrong", "A1B2C"])
    cli = main.get_client(tg, st, urgent=True)
    assert cli is not None and FakeCli.answers == ["wrong", "A1B2C"] and tg.photos == 2
    assert main.load_session(st) == {"MoodleSession": "abc"} and "abc" not in st["session"]  # 암호화 저장
    # 세션 살아 있으면 다시 안 물어봄
    tg2 = PhotoTG([])
    assert main.get_client(tg2, st, urgent=True) is not None and tg2.photos == 0


def test_captcha_three_failures_disable(monkeypatch):
    _env(monkeypatch)
    st, tg = {}, PhotoTG(["xx1", "xx2", "xx3"])
    assert main.get_client(tg, st, urgent=True) is None
    assert "3회 실패" in st["login_disabled"] and len(FakeCli.answers) == 3
    assert main.need_refresh({**st, "force_refresh": True}, 0) is None
    st["requests"] = ["hw"]
    main.process_requests(tg, st)
    assert "멈춘 상태" in tg.sent[-1]
    tg.ups = [{"update_id": 9, "message": {"chat": {"id": 1}, "text": "/relogin"}}]
    main.handle_updates(tg, st, None, {})
    assert "login_disabled" not in st and st["force_refresh"]


def test_captcha_timeout_cooldown(monkeypatch):
    _env(monkeypatch)
    monkeypatch.setattr(main, "CAPTCHA_WAIT", 0)
    st, tg = {}, PhotoTG([])
    assert main.get_client(tg, st, urgent=True) is None
    assert st["captcha_cooldown_until"] > main.time.time() and "30분 뒤" in tg.sent[-1]
    tg3 = PhotoTG([])
    assert main.get_client(tg3, st, urgent=True) is None and tg3.photos == 0  # 쿨다운 중엔 안 물어봄


def test_captcha_detected_before_post():
    from eclass_alarm.eclass import EclassClient, CaptchaRequired

    class R:
        text = '<input type="text" name="captcha">'

    cli = EclassClient("a", "b")
    posted = []
    cli.s.get = lambda *a, **k: R()
    cli.s.post = lambda *a, **k: posted.append(1)
    import pytest
    with pytest.raises(CaptchaRequired):
        cli.login()
    assert not posted  # 비번을 보내지도 않음


def test_manual_add_and_undated():
    now = main._parse_kst("2026-11-28 15:00") if hasattr(main, "_parse_kst") else None
    from eclass_alarm.eclass import _parse_kst
    now = _parse_kst("2026-11-28 15:00")
    assert main.parse_add("/add 불교와인간 기말레포트 12/7 23:00", now) == {
        "course": "불교와인간", "name": "기말레포트", "deadline": _parse_kst("2026-12-07 23:00")}
    assert main.parse_add("/add 생물 실험 보고서 작성 1/5", now)["deadline"] == _parse_kst("2027-01-05 23:59")
    assert main.parse_add("/add 이상한형식", now) is None
    st, tg = {}, FakeTG([{"update_id": 1, "message": {"chat": {"id": 1}, "text": "/add 생물 레포트 12/2 18:00"}}])
    main.handle_updates(tg, st, None, {})
    key = next(iter(st["boards"]["tasks"]))
    assert key.startswith("m") and st["items"][0]["name"] == "레포트" and "추가" in tg.sent[-1]
    tg.ups = [{"update_id": 2, "message": {"chat": {"id": 1}, "text": f"/del {key}"}}]
    main.handle_updates(tg, st, None, {})
    assert st["items"] == [] and st["boards"]["tasks"][key]["status"] == "ignored"
    txt = main.undated_text({"course": "생물학개론", "name": "사진 과제", "url": "u", "ocr": True})
    assert "사진 공지" in txt and "날짜 모름" in txt


def test_undated_listed_and_date_command():
    now = main.time.time()
    st = {"boards": {"tasks": {"b9-u": {
        "course": "생물학개론", "cid": "1", "name": "사진 과제 공지", "posted": int(now - 86400), "keywords": [],
        "done": False, "url": "https://e/x", "deadline": 0, "snippet": "", "status": "undated"}}}, "items": []}
    txt = main.list_text([], now, undated=main.undated_tasks(st, now))
    assert "❓ 날짜 모름" in txt and "사진 과제 공지" in txt and "b9-u" in txt
    assert "날짜 모름 1개" in main.hw_text({}, now, st)
    tg = FakeTG([{"update_id": 1, "message": {"chat": {"id": 1}, "text": "/date b9-u 12/30 18:00"}}])
    main.handle_updates(tg, st, None, {})
    t = st["boards"]["tasks"]["b9-u"]
    assert t["status"] == "added" and t["deadline"] > now and st["items"][0]["cmid"] == "b9-u"
    assert main.undated_tasks(st, now) == []


def _undated_state(now):
    return {"boards": {"tasks": {"b7-u": {
        "course": "생물학개론", "cid": "1", "name": "사진 과제", "posted": int(now - 3600), "keywords": [],
        "done": False, "url": "u", "deadline": 0, "snippet": "", "status": "undated"}}}, "items": []}


def _cb(uid, data, mid=50):
    return {"update_id": uid, "callback_query": {"id": "q", "data": data, "message": {"message_id": mid, "chat": {"id": 1}}}}


def test_date_picker_buttons():
    now = main.time.time()
    st = _undated_state(now)
    tg = FakeTG([_cb(1, "dpick:b7-u")])
    main.handle_updates(tg, st, None, {})
    rows = tg.edited[-1][2]
    assert rows[0][0][0].startswith("오늘") and rows[0][1][0].startswith("내일")
    assert all(len(d) <= 64 for r in rows for _, d in r)  # 텔레그램 callback_data 제한
    day = rows[1][0][1]  # 3일 뒤
    tg.ups = [_cb(2, day)]
    main.handle_updates(tg, st, None, {})
    tset = tg.edited[-1][2][1][0][1]  # 18:00
    assert tset.endswith(":1800")
    tg.ups = [_cb(3, tset)]
    main.handle_updates(tg, st, None, {})
    t = st["boards"]["tasks"]["b7-u"]
    d = main.datetime.fromtimestamp(t["deadline"], main.KST)
    assert t["status"] == "added" and (d.hour, d.minute) == (18, 0) and "지정" in tg.edited[-1][1]
    assert st["items"][0]["cmid"] == "b7-u"


def test_date_by_reply_and_help():
    now = main.time.time()
    st = _undated_state(now)
    st["date_msgs"] = {"77": "b7-u"}
    tg = FakeTG([{"update_id": 1, "message": {"chat": {"id": 1}, "text": "12/30 18:00", "reply_to_message": {"message_id": 77}}}])
    main.handle_updates(tg, st, None, {})
    assert st["boards"]["tasks"]["b7-u"]["status"] == "added" and "지정" in tg.sent[-1]
    tg.ups = [{"update_id": 2, "message": {"chat": {"id": 1}, "text": "엉뚱한 답", "reply_to_message": {"message_id": 77}}}]
    main.handle_updates(tg, st, None, {})
    assert "못 알아들었어" in tg.sent[-1]
    tg.ups = [{"update_id": 3, "message": {"chat": {"id": 1}, "text": "/help"}}]
    main.handle_updates(tg, st, None, {})
    assert "/tasks" in tg.sent[-1] and "/relogin" in tg.sent[-1]
    assert all(c.islower() and len(c) <= 32 for c, _ in main.COMMANDS)


def test_task_cards_and_restore():
    now = main.time.time()
    st = _undated_state(now)
    st["boards"]["tasks"]["b8-0"] = {"course": "불교와인간", "cid": "2", "name": "기말", "posted": int(now - 3600),
                                     "keywords": [], "done": False, "url": "u", "deadline": int(now + 86400),
                                     "snippet": "", "status": "added"}
    tg = FakeTG([{"update_id": 1, "message": {"chat": {"id": 1}, "text": "/tasks"}}])
    main.handle_updates(tg, st, None, {})
    assert "2개" in tg.sent[0] and len(tg.sent) == 3  # 헤더 + 카드 2장 (날짜 있는 것, 날짜 모름)
    assert set(st["date_msgs"].values()) == {"b7-u", "b8-0"}  # 카드에 답장으로도 날짜 지정 가능
    # 빼기 → /removed 에서 되돌리기 (날짜 없던 건 다시 '날짜 모름')
    tg.ups = [_cb(2, "bign:b7-u")]
    main.handle_updates(tg, st, None, {})
    assert st["boards"]["tasks"]["b7-u"]["status"] == "ignored"
    tg.ups = [{"update_id": 3, "message": {"chat": {"id": 1}, "text": "/removed"}}]
    main.handle_updates(tg, st, None, {})
    assert "뺀 과제 1개" in tg.sent[-2]
    tg.ups = [_cb(4, "badd:b7-u")]
    main.handle_updates(tg, st, None, {})
    assert st["boards"]["tasks"]["b7-u"]["status"] == "undated"


def test_remind_day_before_once():
    now = 1_800_000_000
    items = [_item("a", 20 * 3600, now=now), _item("b", 2 * 3600, now=now),  # b는 3시간 안 → 알림 담당
             _item("c", 30 * 3600, now=now), _item("d", 10 * 3600, done=True, now=now)]
    st, tg = {}, FakeTG([])
    main.remind_day_before(tg, st, items, now)
    assert len(tg.sent) == 1 and "na" in tg.sent[0] and "nb" not in tg.sent[0] and "nc" not in tg.sent[0] and "nd" not in tg.sent[0]
    main.remind_day_before(tg, st, items, now + 60)  # 1분 뒤 다시 안 보냄
    assert len(tg.sent) == 1
    items[0].deadline += 3600  # 마감이 바뀌면 다시
    main.remind_day_before(tg, st, items, now + 120)
    assert len(tg.sent) == 2


def test_first_board_scan_is_quiet():
    now = main.time.time()

    class Cli:
        def collect(self):
            return []

        def scan_boards(self, bstate):
            bstate["seen2"] = ["1"]
            bstate.setdefault("tasks", {}).update({
                f"b{i}-0": {"course": "c", "cid": "1", "name": f"n{i}", "deadline": int(now + 86400 * (i + 2)),
                            "snippet": "", "posted": int(now), "keywords": [], "status": "added", "done": False, "url": "u"}
                for i in range(5)})
            return [f"b{i}-0" for i in range(5)]

    st, tg = {}, FakeTG([])
    main.fetch_items(Cli(), st, tg)
    assert len(tg.sent) == 1 and "5개" in tg.sent[0]  # 카드 5장 대신 요약 1개
    tg2 = FakeTG([])
    main.fetch_items(Cli(), st, tg2)  # 두 번째부터는 새 과제마다 알림
    assert len(tg2.sent) == 5


def test_no_captcha_loop_right_after_login(monkeypatch):
    _env(monkeypatch)
    st, tg = {}, PhotoTG(["A1B2C"])
    assert main.get_client(tg, st, urgent=True) is not None and tg.photos == 1
    FakeCli.alive = False  # 세션이 바로 끊긴 상황
    tg2 = PhotoTG(["A1B2C"])
    assert main.get_client(tg2, st, urgent=True) is None and tg2.photos == 0  # 보안문자 다시 안 보냄
    assert "세션 끊김" in st["errlog"][-1] and "MoodleSession" in st["errlog"][-1]
    tg2.ups = [{"update_id": 1, "message": {"chat": {"id": 1}, "text": "/debug"}}]
    main.handle_updates(tg2, st, None, {})
    assert "최근 오류" in tg2.sent[-1] and "세션 끊김" in tg2.sent[-1]


def test_transient_errors_quiet_then_alert(monkeypatch):
    calls = {"n": 0}

    def boom(tg, state, urgent):
        raise TimeoutError("x")
    class Cli:
        pass
    monkeypatch.setattr(main, "get_client", lambda tg, st, urgent: (_ for _ in ()).throw(TimeoutError("Read timed out. url=/bot123:ABC-def/getUpdates")))
    st, tg = {}, FakeTG([])
    assert main.collect(st, tg) is None and tg.sent == []  # 첫 실패는 조용히
    assert "bot***" in st["errlog"][-1] and "ABC" not in st["errlog"][-1]  # 토큰 가림
    st["fail_since"] -= 2 * 3600  # 2시간째 실패
    main.collect(st, tg)
    assert len(tg.sent) == 1 and "접속이 안 돼" in tg.sent[0]
    main.collect(st, tg)
    assert len(tg.sent) == 1  # 6시간 안엔 다시 안 보냄


def test_imminent_alert_uses_cache_when_eclass_down(monkeypatch):
    from dataclasses import asdict
    now = main.time.time()
    it = _item("x", 3000, now=int(now))
    st = {"items": [asdict(it)], "fetched_at": now - 4000}
    monkeypatch.setattr(main, "collect", lambda st, tg, **k: None)
    monkeypatch.setattr(main, "LOOP_SECONDS", 0)
    tg = FakeTG([])
    got = []
    monkeypatch.setattr(main, "due_alerts", lambda items, acked, now: got.append([i.cmid for i in items]) or [])
    main.run_check(tg, st)
    assert got == [["x"]]  # 이클래스가 안 돼도 캐시로 알림 판단


def test_mark_done_button_stops_alerts():
    now = main.time.time()
    st = _undated_state(now)
    t = st["boards"]["tasks"]["b7-u"]
    t.update(deadline=int(now + 1800), status="added", via="email", addr="p@d.edu")
    main.set_task_date(st, "b7-u", t["deadline"])
    items = main.board_items(st)
    assert [(i.cmid, l) for i, l, _ in main.due_alerts(items, {}, now)] == [("b7-u", 2)]
    pending = {"b7-u:2": {"item": items[0], "msg": 5}}
    tg = FakeTG([_cb(1, "bdone:b7-u")])
    main.handle_updates(tg, st, None, pending)
    assert not pending and t["done"] and t["manual_done"] and st["items"][0]["done"]
    assert main.due_alerts(main.board_items(st), {}, now) == []
    assert "메일 제출" in main.via_line({"via": "email", "addr": "p@d.edu"})


def test_eclass_hit_at_most_every_10min_and_backoff(monkeypatch):
    from dataclasses import asdict
    now = main.time.time()
    it = _item("x", 3000, now=int(now))
    st = {"items": [asdict(it)], "fetched_at": now - 120}
    assert main.need_refresh(st, now) is None  # 2분 전에 확인했으면 이클래스 안 엶
    st["fetched_at"] = now - 700
    assert main.need_refresh(st, now) == "마감 임박"
    # 그래도 알림 판단은 매분 캐시로 계속
    calls = []
    monkeypatch.setattr(main, "collect", lambda st, tg, **k: calls.append(1))
    monkeypatch.setattr(main, "LOOP_SECONDS", 0)
    got = []
    monkeypatch.setattr(main, "due_alerts", lambda items, acked, now: got.append(len(items)) or [])
    st["fetched_at"] = now - 60
    main.run_check(FakeTG([]), st)
    assert calls == [] and got == [1]
    # 실패하면 점점 길게 쉼
    monkeypatch.setattr(main, "get_client", lambda tg, st, urgent: (_ for _ in ()).throw(TimeoutError("t")))
    monkeypatch.undo()
    st2 = {}
    monkeypatch.setattr(main, "get_client", lambda tg, st, urgent: (_ for _ in ()).throw(TimeoutError("t")))
    main.collect(st2, FakeTG([]))
    first = st2["retry_after"] - now
    main.collect(st2, FakeTG([]))
    assert st2["retry_after"] - now > first and main.need_refresh({**st2, "items": [], "fetched_at": 0}, now) is None


def test_quick_check_marks_submitted(monkeypatch):
    from dataclasses import asdict
    now = main.time.time()
    a = _item("111", 3000, now=int(now))
    a.course = "공선대"
    st = {"items": [asdict(a)], "fetched_at": now - 60}
    hits = []

    class Q:
        main_html = '<a href="https://eclass.dongguk.edu/course/view.php?id=59348">교과\n공선대 - 7분반</a>'

        def is_logged_in(self):
            return True

        def is_done_now(self, t, cmid, cid):
            hits.append((t, cmid, cid))
            return True

        def export_cookies(self):
            return {}

    monkeypatch.setattr(main, "new_client", lambda st: Q())
    monkeypatch.setattr(main, "save_session", lambda st, cli: None)
    tg = FakeTG([])
    main.quick_check(tg, st, now)
    assert hits == [("assign", "111", "59348")] and st["items"][0]["done"] and "제출 확인" in tg.sent[0]
    main.quick_check(tg, st, now)  # 이미 완료면 다시 안 엶
    assert len(hits) == 1
