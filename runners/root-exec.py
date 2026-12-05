#!/usr/bin/env python3
"""工作台的「root 执行器」。放在 Vultr，以 root 常驻（systemd 单元 xw-root-exec.service）。

它不是 AI：只做一件事——领用户在工作台「需要 root 执行」卡片上**批准过的原样命令**，校验 sha256 一致后用 bash 执行，
把退出码和输出（遮密钥、8 KiB）交回中控。完整命令和输出另记在 /var/log/xw-root-exec.log（root 600）。

配置（/etc/xw-root-exec.env，root 600）：
  XW_ROOT_RUNNER_BASE_URL   中控地址（测试 https://你的工作台地址，搬家后 https://你的工作台地址）
  XW_ROOT_RUNNER_TOKEN      和 RN 上 /etc/workbench/central.env 里 XW_ROOT_RUNNER_TOKEN 同一个值（和 Codex runner 的不是同一把）
  XW_ROOT_TIMEOUT_S         单条最长秒数（默认 300）
只用 Python 标准库。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("XW_ROOT_RUNNER_BASE_URL", "").rstrip("/")
TOKEN = os.environ.get("XW_ROOT_RUNNER_TOKEN", "")
TIMEOUT = int(os.environ.get("XW_ROOT_TIMEOUT_S", "300"))
WORK = "/var/lib/xw-root-exec"
LOG = "/var/log/xw-root-exec.log"
CWD = "/root"
MAX_OUT = 8 * 1024
SECRET = re.compile(r"(?i)(bearer\s+[A-Za-z0-9._~+/=-]{8,}|sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|"
                    r"\d{8,10}:[A-Za-z0-9_-]{30,}|(?:token|secret|password|passwd|api[_-]?key)\s*[=:]\s*\S+)")


def call(op: dict) -> dict:
    req = urllib.request.Request(BASE + "/api/workbench/collaboration/root-runner", data=json.dumps(op).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json",
                                          "User-Agent": "xw-root-exec/1"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")


def audit(text: str) -> None:
    fd = os.open(LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(text)


def run(job: dict) -> tuple[bool, int, str]:
    script = str(job.get("script") or "")
    if not script.strip() or hashlib.sha256(script.encode()).hexdigest() != job.get("sha256"):
        return False, -1, "（命令校验不一致，没执行）"
    os.makedirs(WORK, mode=0o700, exist_ok=True)
    path = os.path.join(WORK, re.sub(r"[^A-Za-z0-9_-]", "", str(job["id"])) + ".sh")
    with open(path, "w", encoding="utf-8") as f:
        f.write("set -uo pipefail\n" + script + "\n")
    os.chmod(path, 0o700)
    stamp = time.strftime("%F %T")
    audit(f"\n===== {stamp} {job['id']} sha256={job['sha256']}\n{script}\n----- 输出\n")
    try:
        p = subprocess.run(["/bin/bash", path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=TIMEOUT,
                           cwd=CWD, env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root",
                                             "LANG": "C.UTF-8"})
        out, rc = p.stdout, p.returncode
    except subprocess.TimeoutExpired as e:
        out, rc = (e.stdout or "") if isinstance(e.stdout, str) else "", 124
        out += f"\n（超过 {TIMEOUT} 秒，已停下）"
    audit(out + f"\n----- 退出码 {rc}\n")
    shown = SECRET.sub("[已遮]", out)
    if len(shown.encode()) > MAX_OUT:
        shown = "…（前面省略，完整输出在 Vultr 的 /var/log/xw-root-exec.log）\n" + shown.encode()[-MAX_OUT:].decode("utf-8", "ignore")
    return rc == 0, rc, shown


def main():
    if os.geteuid() != 0:
        sys.exit("root 执行器要用 root 跑")
    if not BASE or len(TOKEN) < 32:
        sys.exit("缺 XW_ROOT_RUNNER_BASE_URL 或 XW_ROOT_RUNNER_TOKEN（看 /etc/xw-root-exec.env）")
    if "--check" in sys.argv:
        r = call({"operation": "ping"})
        print(f"中控连得上、令牌对；排队中的 root 任务：{r.get('queued', 0)} 个（--check 不会领走任务）")
        return
    print(time.strftime("%H:%M:%S"), "root 执行器启动：", BASE, flush=True)
    backoff = 5
    while True:
        try:
            job = call({"operation": "claim"}).get("job")
            backoff = 5
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            print("连不上中控：", type(e).__name__, flush=True); time.sleep(backoff); backoff = min(backoff * 2, 120); continue
        if not job:
            time.sleep(5); continue
        print(time.strftime("%H:%M:%S"), "执行", job.get("id"), flush=True)
        ok, rc, out = run(job)
        for _ in range(5):
            try:
                call({"operation": "complete", "id": job["id"], "ok": ok, "exit_code": rc, "output": out}); break
            except Exception as e:
                print("交回失败，重试：", type(e).__name__, flush=True); time.sleep(5)


if __name__ == "__main__":
    main()
