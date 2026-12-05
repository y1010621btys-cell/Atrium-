#!/bin/bash
# RN 上给 Codex runner 那把 SSH 钥匙用的「门卫」：authorized_keys 里 command="/usr/local/bin/git-only.sh" 强制走这里。
# 只放行对工作台项目仓库的 git 拉/推（git-upload-pack / git-receive-pack），别的命令、别的路径一律拒绝；不给 shell。
set -u
cmd=${SSH_ORIGINAL_COMMAND:-}
re="^(git-upload-pack|git-receive-pack|git upload-pack|git receive-pack) '?(/var/lib/workbench/workbench(-test)?/projects/[A-Za-z0-9._-]+/repo)'?$"
if [[ "$cmd" =~ $re ]]; then
  verb=${BASH_REMATCH[1]/ /-}; path=${BASH_REMATCH[2]}
  real=$(readlink -f -- "$path") || { echo "git-only.sh: 没有这个仓库" >&2; exit 1; }
  [[ "$real" == "$path" && -d "$real/.git" ]] || { echo "git-only.sh: 只能是工作台项目里的 repo" >&2; exit 1; }
  logger -t git-only.sh "codex-runner $verb $real" 2>/dev/null || true
  exec git-shell -c "$verb '$real'"
fi
echo "git-only.sh: 这把钥匙只能对工作台项目仓库 git 拉/推（收到：${cmd:-交互登录}）" >&2
exit 1
