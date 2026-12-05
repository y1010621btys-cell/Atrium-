#!/usr/bin/env python3
"""工作台的 Codex 执行端（runner）。放在 Vultr，用普通用户 codex-runner 常驻（systemd 单元见同目录）。

做什么：每隔几秒问工作台中控「有活吗」（claim，顺便当心跳，让工作台显示 Codex 在线）；
领到用户批准过的任务，就在登记的工作目录里跑一次 `codex exec`，把最后的回复（遮掉密钥、截到 8 KiB）交回中控（complete）。

只用 Python 标准库。配置（/etc/codex-runner.env，权限 600）：
  XW_CODEX_RUNNER_BASE_URL   中控地址：测试 https://你的工作台地址 ，搬家后 https://你的工作台地址
  XW_CODEX_RUNNER_TOKEN      和 RN 上 /etc/workbench/central.env 里同一个值（用户在 Termius 复制粘贴，不进聊天/仓库）
  XW_CODEX_WORKDIR           codex 跑在哪个目录（默认 ~/work）
  XW_CODEX_BIN               codex 命令（默认 codex）
  XW_CODEX_SANDBOX           read-only（默认）或 workspace-write
  XW_CODEX_EXEC_ARGS         额外参数（按 `codex exec --help` 调整，空格分隔）
  XW_CODEX_TIMEOUT_S         单个任务最长秒数（默认 1200）

规矩（也写进发给 codex 的提示里）：删除、改 Caddy、动 systemd/防火墙、需要 root 的操作——只写出具体命令、影响和回滚方案，不执行，
回报后等用户在工作台再批准。
"""
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

BASE = os.environ.get("XW_CODEX_RUNNER_BASE_URL", "").rstrip("/")
TOKEN = os.environ.get("XW_CODEX_RUNNER_TOKEN", "")
WORKDIR = os.path.expanduser(os.environ.get("XW_CODEX_WORKDIR", "~/work"))
CODEX = os.environ.get("XW_CODEX_BIN", "codex")
SANDBOX = os.environ.get("XW_CODEX_SANDBOX", "read-only")
EXTRA = shlex.split(os.environ.get("XW_CODEX_EXEC_ARGS", ""))
TIMEOUT = int(os.environ.get("XW_CODEX_TIMEOUT_S", "1200"))
POLL_S = 5
MAX_OUT = 8 * 1024
MAX_ROOT = 12 * 1024   # root 脚本单独算，不和说明文字一起截断
ROOT_RE = re.compile(r"<root_request>.*?</root_request>", re.S)

RULES = (
    "你是工作台里的 Codex。你**就运行在 Vultr 这台服务器本机上**（普通用户 codex-runner，沙箱：{sandbox}），"
    "不需要、也不要通过 MCP/连接器去「连接」Vultr——查系统状态直接在本机用 shell 命令"
    "（例如 df -h、uptime、nproc、free -h、systemctl status、ss -tlnp、读 /var/log 下有权限的日志），只读即可。"
    "这是自动执行模式，没人能当场点批准：需要批准的工具调用都会被拒绝，所以别用它们。下面是用户在工作台批准过的任务。\n"
    "规矩：删除文件、改 Caddy、动 systemd/防火墙、任何需要 root 的操作——你自己不要执行。"
    "先用只读命令查清楚，再在回复里写：目的、影响、怎么撤回，然后把要以 root 执行的**确切 bash 命令**放进"
    " <root_request>\n命令\n</root_request>（一次一块；命令要能直接跑、先检查再动手，例如改配置前先备份、改完先 nginx -t 再 reload）。"
    "要交给 root 执行器的文件放 /home/codex-runner/ 下（你的 /tmp 是私有的，root 执行器看不到）；root 脚本要短（尽量 3000 字以内）、别把令牌/密码写进脚本（要用就在脚本里现读现用），说明文字也尽量简短——用户只看结论。"
    "用户在工作台看过原样命令、点批准后，Vultr 上的 root 执行器才会照着跑，结果会回到窗口里。"
    "回报写清楚做了什么、验证结果、还需要用户做什么；不要写出令牌、密码、Cookie 或私密地址。\n\n"
)

SECRET = re.compile(
    r"(?i)(bearer\s+[A-Za-z0-9._~+/=-]{8,}|cookie:\s*[^\n]+|set-cookie:\s*[^\n]+|sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|\d{8,10}:[A-Za-z0-9_-]{30,}|"
    r"(?:token|secret|password|passwd|api[_-]?key)\s*[=:]\s*\S+)"
)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def call(op: dict) -> dict:
    req = urllib.request.Request(
        BASE + "/api/workbench/collaboration/runner", data=json.dumps(op).encode(), method="POST",
        headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json", "User-Agent": "xw-codex-runner/1"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")


def redact(text: str) -> str:
    """说明文字：遮密钥、超 8 KiB 截断。<root_request> 块单独处理：不套密钥正则（会把 token=$(…) 这类代码改坏、
    改了用户批准的就不是能跑的命令），只遮 runner 自己的令牌；也不跟说明一起截断（以前长脚本被截掉结尾标记，卡片出不来）。"""
    text = text or ""
    m = ROOT_RE.search(text)
    root = m.group(0) if m else ""
    prose = ROOT_RE.sub("\x00ROOT\x00", text, count=1) if m else text
    prose = SECRET.sub("[已遮]", prose)
    if TOKEN:
        prose = prose.replace(TOKEN, "[已遮]")
        root = root.replace(TOKEN, "[已遮]")
    if len(prose.encode()) > MAX_OUT:
        prose = prose.encode()[:MAX_OUT].decode("utf-8", "ignore") + "\n…（超过 8 KiB，已截断；完整输出在 Vultr 的 runner 日志里）"
    if root and len(root.encode()) > MAX_ROOT:
        root = "（root 脚本超过 12 KiB，没有生成卡片——请让 Codex 拆短再交）"
    if "\x00ROOT\x00" in prose:
        return prose.replace("\x00ROOT\x00", root)
    return prose + ("\n\n" + root if root else "")


def run_job(job: dict) -> tuple[bool, str]:
    os.makedirs(WORKDIR, exist_ok=True)
    with tempfile.NamedTemporaryFile("r", suffix=".txt", delete=False) as f:
        last_file = f.name
    prompt = RULES.format(sandbox=SANDBOX) + str(job.get("objective") or "")
    cmd = [CODEX, "exec", "--sandbox", SANDBOX, "--skip-git-repo-check", "--cd", WORKDIR,
           "--output-last-message", last_file, *EXTRA, prompt]
    try:
        # 子进程不继承中控令牌等 runner 自己的配置（Codex 安装时提出的改进）
        child_env = {k: v for k, v in os.environ.items() if not k.startswith("XW_CODEX_RUNNER_")}
        p = subprocess.run(cmd, cwd=WORKDIR, env=child_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=TIMEOUT)
        try:
            last = open(last_file, encoding="utf-8", errors="replace").read().strip()
        except OSError:
            last = ""
        out = last or p.stdout[-MAX_OUT:]
        ok = p.returncode == 0
        if not ok:
            out = (out + f"\n\n（codex 退出码 {p.returncode}）").strip()
        return ok, out
    except subprocess.TimeoutExpired:
        return False, f"（超过 {TIMEOUT} 秒没做完，已停下）"
    except FileNotFoundError:
        return False, f"（找不到 codex 命令：{CODEX}。请先装好 Codex CLI 并登录）"
    finally:
        try:
            os.unlink(last_file)
        except OSError:
            pass


def main():
    if not BASE or len(TOKEN) < 16:
        sys.exit("缺 XW_CODEX_RUNNER_BASE_URL 或 XW_CODEX_RUNNER_TOKEN（看 /etc/codex-runner.env）")
    if "--check" in sys.argv:
        r = call({"operation": "ping"})
        print(f"中控连得上、令牌对；排队中的任务：{r.get('queued', 0)} 个（--check 不会领走任务）")
        return
    log(f"runner 启动：中控 {BASE}，工作目录 {WORKDIR}，沙箱 {SANDBOX}")
    backoff = POLL_S
    while True:
        try:
            job = call({"operation": "claim"}).get("job")
            backoff = POLL_S
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            log("连不上中控：", type(e).__name__, str(e)[:120]); time.sleep(backoff); backoff = min(backoff * 2, 120); continue
        if not job:
            time.sleep(POLL_S); continue
        log("领到任务", job.get("id"))
        ok, out = run_job(job)
        log("做完", job.get("id"), "ok" if ok else "失败")
        for _ in range(5):
            try:
                call({"operation": "complete", "id": job["id"], "ok": ok, "status": "completed" if ok else "failed", "output": redact(out)})
                break
            except Exception as e:
                log("交回失败，重试：", type(e).__name__); time.sleep(5)


if __name__ == "__main__":
    main()
