"""`python -m naruto_fnos.scheduler`：由应用用户 crontab 每分钟调用的入口。"""

from __future__ import annotations

from naruto_fnos.scheduler.runner import main

if __name__ == "__main__":
    raise SystemExit(main())
