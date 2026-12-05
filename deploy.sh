#!/usr/bin/env bash
# 工作台页面上点「部署」时跑这个（root，由 workbench-deploy.service 调起）。
# 中控在这之前已经把仓库快进到最新（git fetch + merge --ff-only），这里只负责检查、重建沙箱程序、重启服务。
set -euo pipefail
APP=$(cd "$(dirname "$0")" && pwd)
echo "== 检查代码能不能编译"
"$APP/.venv/bin/python" -I -c 'import sys; [compile(open(f, encoding="utf-8").read(), f, "exec") for f in sys.argv[1:]]' \
  "$APP/server/workbenchmod.py" "$APP/server/bridge.py" "$APP/server/app.py"
if [ ! -x "$APP/server/bin/landlock-exec" ] || [ "$APP/server/bin/landlock-exec.c" -nt "$APP/server/bin/landlock-exec" ]; then
  echo "== 重新编译沙箱 landlock-exec"
  cc -O2 -Wall -o "$APP/server/bin/landlock-exec" "$APP/server/bin/landlock-exec.c"
fi
echo "== 重启 bridge"
for u in $(systemctl list-units --all --plain --no-legend 'workbench-bridge@*' | awk '{print $1}'); do
  systemctl restart "$u" && echo "  $u"
done
echo "== 重启中控（页面会断几秒，自己会接上）"
systemctl restart --no-block workbench-central.service
