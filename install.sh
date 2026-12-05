#!/usr/bin/env bash
# 工作台 · 一台机器装好：中控 + 每个号一个 bridge + root 执行器 + 部署服务。
#
#   sudo bash install.sh                       第一次安装（顺便建一个号 main）
#   sudo bash install.sh add-account <id> <名字>   再加一个号（同一台机器，各用各的 Linux 用户和登录）
#   sudo bash install.sh status                看看都在不在
#
# 只有这一次需要人跑 root；装好以后要 root 的事都走工作台里的「root 卡片」，人点批准才执行。
# 适用：Debian / Ubuntu（systemd），内核要支持 Landlock（5.13+，大多数新发行版默认开着）。
set -euo pipefail

APP=${WB_APP:-/opt/workbench}          # 代码放这里（一个 git 仓库，「工作台有更新」就是从这里拉）
STATE=${WB_STATE:-/var/lib/workbench}  # 数据：中控状态、每个号的家目录和项目
ETC=/etc/workbench                     # 配置和令牌（root 600）
PORT=${WB_PORT:-8800}                  # 中控只听 127.0.0.1:这个端口；对外请自己套反代（见 docs/进阶.md）
SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

say()  { printf '\033[1m%s\033[0m\n' "$*"; }
die()  { printf '\033[31m%s\033[0m\n' "$*" >&2; exit 1; }
rand() { python3 -c 'import secrets; print(secrets.token_hex(24))'; }

[ "$(id -u)" = 0 ] || die "请用 root 跑：sudo bash install.sh"
command -v systemctl >/dev/null || die "需要 systemd"

need_tools() {
  local miss=()
  command -v git >/dev/null || miss+=(git)
  command -v cc >/dev/null || miss+=(gcc)
  python3 -c 'import venv, ensurepip' 2>/dev/null || miss+=(python3-venv)
  if [ ${#miss[@]} -gt 0 ]; then
    command -v apt-get >/dev/null || die "缺 ${miss[*]}，请先装上"
    say "装依赖：${miss[*]}"; apt-get update -qq && apt-get install -y -qq "${miss[@]}"
  fi
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "需要 Python 3.10 以上"
  command -v node >/dev/null && node -e 'process.exit(+process.versions.node.split(".")[0] < 18)' \
    || die "需要 Node.js 18 以上（Claude Code 要用）。装法见 https://nodejs.org/ 或 NodeSource，装好再跑一次"
}

claude_bin() {
  if ! command -v claude >/dev/null; then
    say "装 Claude Code（npm 全局）"; npm install -g @anthropic-ai/claude-code >/dev/null
  fi
  readlink -f "$(command -v claude)"
}

node_root() { dirname "$(dirname "$(readlink -f "$(command -v node)")")"; }

json_edit() {  # json_edit 文件 python代码（d 是读进来的 JSON，改完自动写回，权限不变）
  python3 -I - "$1" "$2" "${@:3}" <<'PY'
import json, os, sys
path, code, *args = sys.argv[1:]
try:
    d = json.load(open(path, encoding="utf-8"))
except FileNotFoundError:
    d = {}
exec(code, {"d": d, "args": args})
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(d, f, ensure_ascii=False, indent=2)
if os.path.exists(path):
    st = os.stat(path); os.chown(tmp, st.st_uid, st.st_gid); os.chmod(tmp, st.st_mode & 0o777)
os.replace(tmp, path)
PY
}

write_units() {
  cat > /etc/systemd/system/workbench-central.service <<EOF
[Unit]
Description=工作台 中控
After=network-online.target
[Service]
User=workbench
Group=workbench
EnvironmentFile=$ETC/central.env
WorkingDirectory=$APP/server
ExecStart=$APP/.venv/bin/uvicorn app:app --host 127.0.0.1 --port $PORT
Restart=always
RestartSec=3
NoNewPrivileges=no
[Install]
WantedBy=multi-user.target
EOF
  cat > /etc/systemd/system/workbench-bridge@.service <<EOF
[Unit]
Description=工作台 bridge（号 %i）
After=network-online.target workbench-central.service
[Service]
User=wb-%i
Group=wb-%i
EnvironmentFile=$ETC/bridge-%i.env
WorkingDirectory=$APP/server
ExecStart=$APP/.venv/bin/uvicorn bridge:app --host 127.0.0.1 --port \${PORT}
Restart=always
RestartSec=5
NoNewPrivileges=yes
[Install]
WantedBy=multi-user.target
EOF
  cat > /etc/systemd/system/workbench-root-exec.service <<EOF
[Unit]
Description=工作台 root 执行器（只执行人在页面上批准过的原样命令）
After=network-online.target workbench-central.service
[Service]
User=root
EnvironmentFile=$ETC/root-exec.env
ExecStart=/usr/bin/python3 -I $APP/runners/root-exec.py
Restart=always
RestartSec=10
[Install]
WantedBy=multi-user.target
EOF
  cat > /etc/systemd/system/workbench-deploy.service <<EOF
[Unit]
Description=工作台 部署（页面上点「部署」时由中控启动）
[Service]
Type=oneshot
ExecStart=/bin/bash -c 'bash $APP/deploy.sh >> $STATE/central/deploy.log 2>&1; echo "EXIT=\$?" >> $STATE/central/deploy.log'
EOF
  # 中控只被允许做一件 root 的事：启动上面那个固定的部署服务
  echo "workbench ALL=(root) NOPASSWD: /usr/bin/systemctl start --no-block workbench-deploy.service" > /etc/sudoers.d/workbench
  chmod 440 /etc/sudoers.d/workbench
  visudo -cf /etc/sudoers.d/workbench >/dev/null || { rm -f /etc/sudoers.d/workbench; die "sudoers 写坏了"; }
  systemctl daemon-reload
}

add_account() {
  local id=$1 name=${2:-$1}
  [[ "$id" =~ ^[a-z][a-z0-9_-]{1,30}$ ]] || die "号的 id 只能是小写字母开头的字母/数字/-/_（2~31 位）：$id"
  [ "$id" = root ] || [ "$id" = her ] && die "这个 id 留给系统用了，换一个"
  local user="wb-$id" home="$STATE/accounts/$id" envf="$ETC/bridge-$id.env"
  id -u "$user" >/dev/null 2>&1 || useradd --system --home-dir "$home" --shell /bin/bash "$user"
  install -d -o "$user" -g "$user" -m 700 "$home" "$home/projects" "$home/state" "$home/.tmp"
  if [ ! -f "$envf" ]; then
    local port=$((PORT + 1)); while ss -tln | grep -q ":$port " || grep -qs "^PORT=$port$" "$ETC"/bridge-*.env; do port=$((port + 1)); done
    local token; token=$(rand)
    umask 077
    cat > "$envf" <<EOF
PORT=$port
XW_BRIDGE_ACCOUNT_ID=$id
XW_BRIDGE_ID=$id-$(hostname -s)
XW_BRIDGE_TOKEN=$token
XW_BRIDGE_HOME=$home
XW_BRIDGE_PROJECT_ROOT=$home/projects
XW_BRIDGE_STATE_ROOT=$home/state
XW_BRIDGE_CLAUDE=$(claude_bin)
XW_BRIDGE_SANDBOX=$APP/server/bin/landlock-exec
XW_BRIDGE_NODE_ROOT=$(node_root)
EOF
    umask 022
    json_edit "$STATE/central/bridges.private.json" \
      'd.setdefault("bridges", {})[args[0]] = {"url": "http://127.0.0.1:" + args[1], "token": args[2], "bridge_id": args[3]}' \
      "$id" "$port" "$token" "$id-$(hostname -s)"
    chown workbench:workbench "$STATE/central/bridges.private.json"; chmod 600 "$STATE/central/bridges.private.json"
  fi
  json_edit "$ETC/members.json" '
ms = d.setdefault("members", []); d.setdefault("hosts", {"local": "本机"})
if not any(m.get("id") == args[0] for m in ms):
    ms.insert(sum(1 for m in ms if m.get("kind") == "claude"), {"id": args[0], "kind": "claude", "name": args[1], "host": "local", "context_limit": 200000})
' "$id" "$name"
  systemctl enable --now "workbench-bridge@$id" >/dev/null
  systemctl restart workbench-central
  say "号「$name」($id) 的 bridge 起来了。还差一步：用这个号登录 Claude ——"
  echo "    sudo -u $user -H $(claude_bin)"
  echo "    （进去以后输入 /login 按提示在浏览器里授权，完成后 /exit 退出）"
}

install_all() {
  need_tools
  say "1/6 系统用户和目录"
  id -u workbench >/dev/null 2>&1 || useradd --system --home-dir "$STATE/central" --shell /usr/sbin/nologin workbench
  install -d -m 755 "$STATE" "$STATE/accounts"
  install -d -o workbench -g workbench -m 700 "$STATE/central"
  install -d -m 755 "$ETC"

  say "2/6 代码放到 $APP"
  if [ ! -d "$APP/.git" ]; then
    local origin; origin=$(git -C "$SRC" remote get-url origin 2>/dev/null || true)
    git clone -q "${origin:-$SRC}" "$APP"
  fi
  chown -R workbench:workbench "$APP"; chmod 755 "$APP"

  say "3/6 Python 环境"
  [ -x "$APP/.venv/bin/uvicorn" ] || { python3 -m venv "$APP/.venv"; "$APP/.venv/bin/pip" install -q fastapi uvicorn httpx python-multipart; }
  chown -R workbench:workbench "$APP/.venv"

  say "4/6 沙箱（Landlock）"
  cc -O2 -Wall -o "$APP/server/bin/landlock-exec" "$APP/server/bin/landlock-exec.c"
  "$APP/server/bin/landlock-exec" --ro /usr --ro /bin --ro /lib -- /bin/true \
    || die "这台机器的内核不支持 Landlock（要 5.13+ 并开启），号的沙箱起不来"

  say "5/6 配置"
  if [ ! -f "$ETC/central.env" ]; then
    local pw root_tok codex_tok; pw=$(python3 -c 'import secrets; print(secrets.token_urlsafe(12))'); root_tok=$(rand); codex_tok=$(rand)
    umask 077
    cat > "$ETC/central.env" <<EOF
XW_WORKBENCH_STATE_DIR=$STATE/central
XW_WORKBENCH_MEMBERS=$ETC/members.json
XW_WORKBENCH_PASSWORD=$pw
XW_WORKBENCH_REPO=$APP
XW_ROOT_RUNNER_TOKEN_LOCAL=$root_tok
XW_CODEX_RUNNER_TOKEN=$codex_tok
EOF
    cat > "$ETC/root-exec.env" <<EOF
XW_ROOT_RUNNER_BASE_URL=http://127.0.0.1:$PORT
XW_ROOT_RUNNER_TOKEN=$root_tok
EOF
    umask 022
    echo '{"hosts": {"local": "本机"}, "members": []}' > "$ETC/members.json"; chmod 644 "$ETC/members.json"
    FIRST_PASSWORD=$pw
  fi

  say "6/6 服务"
  write_units
  systemctl enable --now workbench-central workbench-root-exec >/dev/null
  add_account main 主号

  echo
  say "装好了 ✓"
  echo "  中控：http://127.0.0.1:$PORT/workbench/   （只听本机；对外访问请套 HTTPS 反代，例子见 docs/进阶.md）"
  echo "  在自己电脑上先试：ssh -L $PORT:127.0.0.1:$PORT 你的服务器   然后浏览器打开 http://127.0.0.1:$PORT/workbench/"
  [ -n "${FIRST_PASSWORD:-}" ] && echo "  登录密码（用户名随便填）：$FIRST_PASSWORD   —— 只显示这一次，之后在 $ETC/central.env 里"
  echo "  再加一个号：sudo bash $APP/install.sh add-account spare 副号"
}

status() {
  for u in workbench-central workbench-root-exec $(systemctl list-units --all --plain --no-legend 'workbench-bridge@*' | awk '{print $1}'); do
    printf '  %-34s %s\n' "$u" "$(systemctl is-active "$u")"
  done
  curl -s -o /dev/null -w '  中控 http://127.0.0.1:%{url.port}/workbench/ → %{http_code}\n' "http://127.0.0.1:$PORT/workbench/" || true
}

case "${1:-install}" in
  install) install_all ;;
  add-account) [ -n "${2:-}" ] || die "用法：sudo bash install.sh add-account <id> <名字>"; add_account "$2" "${3:-$2}" ;;
  status) status ;;
  *) die "用法：sudo bash install.sh [install | add-account <id> <名字> | status]" ;;
esac
