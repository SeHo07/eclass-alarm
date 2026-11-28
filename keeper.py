"""keeper 워크플로용: 1분 간격으로 main.run_check 반복.
- 세션 유지: 10분마다 세션 연장(core_session_touch)
- 주간 정리: 월요일 08시 이후 한 번
"""
import os
import time
import traceback
from datetime import datetime

import main

FOREVER = os.environ.get("RUN_FOREVER") == "1"  # 오라클 서버(systemd)에서는 끝없이 실행
until = float("inf") if FOREVER else time.time() + int(os.environ.get("LOOP_UNTIL_MIN", "325")) * 60
tg = main.Telegram(os.environ["TG_BOT_TOKEN"], os.environ["TG_CHAT_ID"])
last_touch = 0.0
tg.set_commands(main.COMMANDS)  # 텔레그램 '/' 메뉴 등록
if FOREVER:
    _st = main.load_state()
    if not _st.get("server_started"):
        _st["server_started"] = time.time()
        main.save_state(_st)
        tg.send("🟢 <b>서버에서 봇 시작</b> (오라클)\n처음이라 로그인이 필요하면 보안문자 사진이 갈 거야. /help 로 명령어 확인")
last_ver_check = time.time()


def code_updated() -> bool:
    """main 브랜치에 새 커밋이 올라오면 루프를 끝내고 새 코드로 재시작 (always 단계가 다음 실행을 띄움)."""
    import requests
    repo, sha, tok = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_SHA"), os.environ.get("GH_TOKEN")
    if not (repo and sha and tok):
        return False
    try:
        r = requests.get(f"https://api.github.com/repos/{repo}/commits/main",
                         headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github.sha"}, timeout=10)
        return r.status_code == 200 and r.text.strip() != sha
    except Exception:
        return False


def step(fn):
    state = main.load_state()
    try:
        fn(state)
    except Exception as e:
        traceback.print_exc()
        main.log_error(state, f"{type(e).__name__}: {e}")
    finally:
        main.save_state(state)
    return state


def keepalive(state):
    if not state.get("session") or state.get("login_disabled"):
        return
    cli = main.new_client(state)
    if cli.touch():
        main.save_session(state, cli)
    else:
        state.setdefault("session_dead", time.time())


def weekly(state):
    d = datetime.now(main.KST)
    week = d.strftime("%G-W%V")
    if d.weekday() == 0 and d.hour >= 8 and state.get("weekly_sent") != week:
        state["weekly_sent"] = week
        main.run_weekly(tg, state)


while time.time() < until:
    t0 = time.time()
    if not FOREVER and time.time() - last_ver_check > 300:
        last_ver_check = time.time()
        if code_updated():
            print("main 업데이트 감지 → 재시작")
            break
    step(lambda st: main.run_check(tg, st))
    step(weekly)
    if time.time() - last_touch > 600:
        step(keepalive)
        last_touch = time.time()
    # 남은 시간은 텔레그램 long-polling으로 대기 → 명령어/버튼에 바로 반응
    while time.time() - t0 < 60 and time.time() < until:
        st = step(lambda st: (main.handle_updates(tg, st, main.cached_items(st), {}, wait=20),
                              main.process_requests(tg, st)))
        if st.get("force_refresh") or st.get("requests"):
            break
