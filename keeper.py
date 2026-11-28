"""keeper 워크플로용: 1분 간격으로 main.run_check 반복.
- 세션 유지: 10분마다 세션 연장(core_session_touch)
- 주간 정리: 월요일 08시 이후 한 번
"""
import os
import time
import traceback
from datetime import datetime

import main

until = time.time() + int(os.environ.get("LOOP_UNTIL_MIN", "325")) * 60
tg = main.Telegram(os.environ["TG_BOT_TOKEN"], os.environ["TG_CHAT_ID"])
last_touch = 0.0


def step(fn):
    state = main.load_state()
    try:
        fn(state)
    except Exception:
        traceback.print_exc()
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
