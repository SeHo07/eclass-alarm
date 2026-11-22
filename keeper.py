"""keeper 워크플로용: 1분 간격으로 main.run_check 반복 (상태는 메모리→파일)."""
import os
import time
import traceback

import main

until = time.time() + int(os.environ.get("LOOP_UNTIL_MIN", "325")) * 60
tg = main.Telegram(os.environ["TG_BOT_TOKEN"], os.environ["TG_CHAT_ID"])
while time.time() < until:
    t0 = time.time()
    state = main.load_state()
    try:
        main.run_check(tg, state)
    except Exception:
        traceback.print_exc()
    finally:
        main.save_state(state)
    # 남은 시간은 텔레그램 long-polling으로 대기 → 명령어/버튼에 바로 반응
    while time.time() - t0 < 60 and time.time() < until:
        state = main.load_state()
        try:
            main.handle_updates(tg, state, main.cached_items(state), {}, wait=20)
            main.process_requests(tg, state)
        except Exception:
            traceback.print_exc()
        finally:
            main.save_state(state)
        if state.get("force_refresh") or state.get("requests"):
            break
