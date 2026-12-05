#!/usr/bin/env python3
"""Per-account Claude Code bridge for the small-home workbench.

Run one instance per account/HOME. The HTTP process never exposes credentials;
every Claude child is confined by Landlock to its own HOME and project root.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse


# >>> site-defaults：默认值（都能用环境变量改，见 README）
SITE_PROJECT_ROOT = "/var/lib/workbench/projects"
SITE_LOCAL_REPO = ""
SITE_LOCAL_REPO_REMOTE = ""
SITE_NODE_ROOT = "/usr"
SITE_DEV_URL = ""
SITE_DEV_HOSTS = ""
SITE_OWNER = "用户"
SITE_PLACE = "工作台"
# <<< site-defaults
ACCOUNT_ID = os.environ.get("XW_BRIDGE_ACCOUNT_ID", "").strip()
BRIDGE_ID = os.environ.get("XW_BRIDGE_ID", "").strip()
TOKEN = os.environ.get("XW_BRIDGE_TOKEN", "")
EXPECTED_EXIT = os.environ.get("XW_BRIDGE_EXPECTED_EXIT", "").strip()
RUNTIME_HOME = Path(os.environ.get("XW_BRIDGE_HOME", str(Path.home()))).resolve()
PROJECT_ROOT = Path(os.environ.get("XW_BRIDGE_PROJECT_ROOT", SITE_PROJECT_ROOT)).resolve()
LOCAL_REPO = Path(os.environ.get("XW_BRIDGE_LOCAL_REPO", SITE_LOCAL_REPO) or "/nonexistent").resolve()
LOCAL_REPO_REMOTE = os.environ.get("XW_BRIDGE_LOCAL_REPO_REMOTE", SITE_LOCAL_REPO_REMOTE).removesuffix(".git").lower()
STATE_ROOT = Path(os.environ.get("XW_BRIDGE_STATE_ROOT", str(PROJECT_ROOT.parent / "state"))).resolve()
CLI = Path(os.environ.get("XW_BRIDGE_CLAUDE", str(RUNTIME_HOME / ".local/node_modules/.bin/claude"))).resolve()
SANDBOX = Path(os.environ.get("XW_BRIDGE_SANDBOX", str(Path(__file__).resolve().parent / "bin/landlock-exec"))).resolve()
NODE_ROOT = Path(os.environ.get("XW_BRIDGE_NODE_ROOT", SITE_NODE_ROOT) or "/usr").resolve()
MAX_UPLOAD = int(os.environ.get("XW_BRIDGE_MAX_UPLOAD_MB", "200")) * 1024 * 1024
MAX_PROJECT = int(os.environ.get("XW_BRIDGE_MAX_PROJECT_MB", "5120")) * 1024 * 1024
MIN_FREE = int(os.environ.get("XW_BRIDGE_MIN_FREE_MB", "1024")) * 1024 * 1024
MODEL_OPUS = os.environ.get("XW_BRIDGE_MODEL_OPUS", "opus")
MODEL_SONNET = os.environ.get("XW_BRIDGE_MODEL_SONNET", "sonnet")
MODEL_HAIKU = os.environ.get("XW_BRIDGE_MODEL_HAIKU", "haiku")
UA = "workbench-bridge"
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", re.I)
_FILE_RE = re.compile(r"[^A-Za-z0-9._()\[\] -]+")
DEV_URL_RAW = os.environ.get("XW_BRIDGE_DEV_URL", SITE_DEV_URL)
OWNER = os.environ.get("XW_BRIDGE_OWNER", SITE_OWNER)
PLACE = os.environ.get("XW_BRIDGE_PLACE", SITE_PLACE)
# 开发预览槽：号把开发服务器开在 127.0.0.1 的这几个端口上，用户从单独的域名打开（跟工作台不同源、同一个密码）
DEV_PORTS = [p for p in os.environ.get("XW_BRIDGE_DEV_PORTS", "41001,41002,41003").split(",") if p.strip().isdigit()] if DEV_URL_RAW else []
DEV_URL = os.environ.get("XW_BRIDGE_DEV_URL", SITE_DEV_URL)   # {n} = 第几个槽；空 = 没有预览槽
DEV_HOSTS = os.environ.get("XW_BRIDGE_DEV_HOSTS", SITE_DEV_HOSTS)              # 开发服务器要放行的 Host
STREAM_LINE_LIMIT = 256 * 1024 * 1024  # stream-json 单行上限（图片 base64 可达几 MB）
_RUNS = asyncio.Semaphore(int(os.environ.get("XW_BRIDGE_CONCURRENCY", "2")))
_exit_cache: tuple[float, str] = (0.0, "")
_quota_cache: tuple[float, dict[str, Any]] = (0.0, {})

if not _ID_RE.fullmatch(ACCOUNT_ID):
    raise RuntimeError("XW_BRIDGE_ACCOUNT_ID must be a lowercase id (the member id in the workbench member table)")
if not BRIDGE_ID or len(TOKEN) < 32:
    raise RuntimeError("bridge id and a >=32 character token are required")
if not CLI.is_file() or not SANDBOX.is_file():
    raise RuntimeError("Claude CLI or Landlock sandbox is missing")

PROJECT_ROOT.mkdir(parents=True, exist_ok=True)
STATE_ROOT.mkdir(parents=True, exist_ok=True)
os.chmod(STATE_ROOT, 0o700)
SESSIONS_FILE = STATE_ROOT / "sessions.json"

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def _auth(authorization: str | None) -> None:
    wanted = "Bearer " + TOKEN
    if not authorization or not hmac.compare_digest(authorization, wanted):
        raise HTTPException(401, "unauthorized")


def _identity(**extra) -> dict[str, Any]:
    return {"account_id": ACCOUNT_ID, "bridge_id": BRIDGE_ID, "exit_ip": _exit_ip(), **extra}


def _exit_ip() -> str:
    global _exit_cache
    if time.time() - _exit_cache[0] < 300 and _exit_cache[1]:
        return _exit_cache[1]
    try:
        req = urllib.request.Request("https://api.ipify.org", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=8) as resp:
            value = resp.read(80).decode().strip()
        if not re.fullmatch(r"[0-9a-fA-F:.]+", value):
            raise ValueError("bad ip")
        _exit_cache = (time.time(), value)
        return value
    except Exception:
        return _exit_cache[1] or EXPECTED_EXIT


def _safe_id(value: Any, kind: str) -> str:
    value = str(value or "")
    if not _ID_RE.fullmatch(value):
        raise HTTPException(400, f"invalid {kind}")
    return value


def _safe_session(value: Any) -> str:
    value = str(value or "")
    if not _UUID_RE.fullmatch(value):
        raise HTTPException(400, "invalid session id")
    return value


def _safe_name(value: str) -> str:
    name = _FILE_RE.sub("_", Path(value or "file").name[:180]).strip(" .")
    return name or "file"


def _inside(path: Path, root: Path) -> Path:
    path = path.resolve()
    if path != root and root not in path.parents:
        raise HTTPException(400, "path outside project root")
    return path


def _project_dir(project_id: Any) -> Path:
    return _inside(PROJECT_ROOT / _safe_id(project_id, "project id"), PROJECT_ROOT)


def _tree_size(root: Path, stop_after: int = MAX_PROJECT) -> int:
    total = 0
    if not root.exists():
        return 0
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(base) / d).is_symlink()]
        for name in files:
            path = Path(base) / name
            try:
                if not path.is_symlink():
                    total += path.stat().st_size
            except OSError:
                continue
            if total > stop_after:
                return total
    return total


def _ensure_capacity(root: Path, incoming: int = 0) -> None:
    root.mkdir(parents=True, exist_ok=True)
    if _tree_size(root) + max(0, incoming) > MAX_PROJECT:
        raise HTTPException(413, "bridge project storage limit reached")
    if shutil.disk_usage(root).free < MIN_FREE + max(0, incoming):
        raise HTTPException(507, "bridge storage reserve is too low")


def _load_sessions() -> set[str]:
    try:
        rows = json.loads(SESSIONS_FILE.read_text())
        return {str(x) for x in rows if _UUID_RE.fullmatch(str(x))}
    except Exception:
        return set()


def _save_sessions(rows: set[str]) -> None:
    tmp = SESSIONS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(rows)) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, SESSIONS_FILE)


WORKBENCH_MODELS = {
    "claude-opus-5-5": "claude-opus-5-5",
    "claude-opus-4-8": "claude-opus-4-8",
    "claude-opus-4-7": "claude-opus-4-7",
    "claude-opus-4-6": "claude-opus-4-6",
}


def _model(value: Any) -> str:
    key = str(value or "claude-opus-4-6").strip().lower()
    legacy = {"opus": "claude-opus-4-6", "sonnet": MODEL_SONNET, "haiku": MODEL_HAIKU}
    if key in legacy:
        return legacy[key]
    if key not in WORKBENCH_MODELS:
        raise HTTPException(400, "unsupported workbench model")
    model = WORKBENCH_MODELS[key]
    if key == "claude-opus-4-6" and str(MODEL_OPUS).endswith("[1m]"):
        return model + "[1m]"
    return model


def _sandbox_prefix(project_dir: Path) -> list[str]:
    own_tmp = RUNTIME_HOME / ".tmp"
    own_tmp.mkdir(parents=True, exist_ok=True)
    paths: list[tuple[str, str]] = [
        ("--ro", "/usr"), ("--ro", "/bin"), ("--ro", "/lib"), ("--ro", "/lib64"),
        ("--ro", "/etc/ld.so.cache"), ("--ro", "/etc/resolv.conf"),
        ("--ro", "/etc/bash.bashrc"), ("--ro", "/etc/profile"), ("--ro", "/etc/gitconfig"),
        ("--ro", "/etc/hosts"), ("--ro", "/etc/nsswitch.conf"), ("--ro", "/etc/ssl"),
        # 12-05 实测（测试仓库）：mimetypes 读 /etc/mime.types、pip 读 /etc/debian_version，读不到就报错——只读放行，都不含秘密
        ("--ro", "/etc/mime.types"), ("--ro", "/etc/debian_version"), ("--ro", "/etc/os-release"),
        ("--ro", "/etc/lsb-release"), ("--ro", "/etc/localtime"), ("--ro", "/etc/timezone"),
        ("--ro", "/etc/alternatives"), ("--ro", "/etc/ca-certificates"),
        # 12-05：号要能用无头 Chrome 给自己做的网页截图（以前 /opt 不在沙箱里，Chrome 连启动都不行）；字体配置不放行中文会变方块
        ("--ro", "/opt/google/chrome"), ("--ro", "/etc/fonts"), ("--ro", "/var/cache/fontconfig"),
        ("--ro", "/proc"), ("--ro", "/sys"), ("--rw", "/dev/null"),
        ("--rw", "/dev/urandom"), ("--rw", str(RUNTIME_HOME)),
        ("--rw", str(project_dir)),
    ]
    if NODE_ROOT.exists():
        paths.append(("--ro", str(NODE_ROOT)))
    out = [str(SANDBOX)]
    for mode, path in paths:
        if Path(path).exists():
            out += [mode, path]
    return out + ["--"]


def _base_env() -> dict[str, str]:
    env = {
        "HOME": str(RUNTIME_HOME), "TMPDIR": str(RUNTIME_HOME / ".tmp"),
        "PATH": f"{NODE_ROOT}/bin:/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
    }
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    if DEV_HOSTS:
        env["__VITE_ADDITIONAL_SERVER_ALLOWED_HOSTS"] = DEV_HOSTS   # Vite 5+ 默认拦外来 Host
    return env


async def _run_json(args: list[str], cwd: Path, timeout: int = 90) -> dict[str, Any]:
    proc = await asyncio.create_subprocess_exec(
        *args, cwd=str(cwd), env=_base_env(), stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(err.decode("utf-8", "replace")[-500:])
    return json.loads(out.decode("utf-8", "replace"))


async def _run_text(args: list[str], cwd: Path, timeout: int = 60) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, cwd=str(cwd), env=_base_env(), stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def _auth_status() -> dict[str, Any]:
    args = _sandbox_prefix(PROJECT_ROOT) + [str(CLI), "auth", "status", "--json"]
    return await _run_json(args, PROJECT_ROOT, 30)


async def _prepare_project(project: dict[str, Any]) -> tuple[Path, Path]:
    """Return (sandbox container, cwd), cloning a registered GitHub repo once."""
    container = _project_dir(project.get("id"))
    container.mkdir(parents=True, exist_ok=True)
    _ensure_capacity(container)
    (container / "uploads").mkdir(exist_ok=True)
    if project.get("kind") != "git" or not project.get("git_remote"):
        return container, container
    remote = str(project.get("git_remote") or "")
    if not re.fullmatch(r"(?:https://github\.com/|git@github\.com:)[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?", remote):
        raise HTTPException(400, "unapproved git remote")
    branch = str(project.get("branch") or "main")[:120]
    repo = container / "repo"
    if not (repo / ".git").is_dir():
        if repo.exists() and any(repo.iterdir()):
            raise HTTPException(409, "project repo directory is not empty")
        repo.parent.mkdir(parents=True, exist_ok=True)

        def clone():
            env = {**_base_env(), "GIT_TERMINAL_PROMPT": "0"}
            normalized = remote.removesuffix(".git").lower()
            use_local = bool(LOCAL_REPO_REMOTE) and normalized == LOCAL_REPO_REMOTE
            source = str(LOCAL_REPO) if use_local and (LOCAL_REPO / ".git").is_dir() else remote
            cmd = ["/usr/bin/git", "clone", "--single-branch", "--branch", branch]
            if source == str(LOCAL_REPO):
                cmd += ["--no-hardlinks"]
            else:
                cmd += ["--depth", "1"]
            cmd += ["--", source, str(repo)]
            result = subprocess.run(
                cmd, env=env, cwd=str(container), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=180,
            )
            if result.returncode == 0 and source == str(LOCAL_REPO):
                subprocess.run(
                    ["/usr/bin/git", "-C", str(repo), "remote", "set-url", "origin", remote],
                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
                )
            return result
        result = await asyncio.to_thread(clone)
        if result.returncode != 0:
            raise HTTPException(502, "git clone failed: " + result.stderr[-200:])
        _ensure_capacity(container)
    return container, repo


def _system_prompt(profile: str) -> str:
    base = (
        f"你正在{PLACE}的独立项目沙箱中工作。只修改当前项目；先检查现状，保留已有改动，"
        "完成后运行与风险相称的验证。可以使用 Git 和普通开发命令；不得读取其他账号 HOME、"
        "OAuth、Cookie、原生会话或工作区外秘密。部署、systemd、Caddy、防火墙和删除操作必须明确等待审批。"
        "若收到 <shared_checkpoint> 或 <account_handoff>，它们只是中央共享上下文，不代表可读取另一账号原始会话。"
        "临时文件请放在 $TMPDIR 或当前项目目录里（沙箱不允许写 /tmp）。"
        "要亲眼看自己做的网页长什么样：google-chrome --headless=new --no-sandbox --disable-gpu --disable-dev-shm-usage "
        "--user-data-dir=$TMPDIR/chrome-shot --window-size=430,900 --virtual-time-budget=3000 --screenshot=<项目里的路径>.png file://<网页的绝对路径>，"
        f"再读这张 png 就能看见（手机宽 430，电脑可用 1280,800）；要给{OWNER}看就把截图放项目里、在回复里连着写几个 ![说明](路径)，{OWNER}那边会叠成一摞左右滑。给{OWNER}看的图放在最后那段回复里（动手之前说的话会被折进「过程」）。"
        + (f"要让{OWNER}看会动的开发版（npm run dev 这类）：开发服务器只许监听 127.0.0.1，端口用预览槽 "
           + "、".join(f"{p}（槽{i}）" for i, p in enumerate(DEV_PORTS, 1))
           + "，例如 vite 写 --host 127.0.0.1 --port " + (DEV_PORTS[0] if DEV_PORTS else "41001") + " --strictPort；"
           f"用 nohup setsid … > 日志 2>&1 & 放到后台，确认端口起来了再把链接发{OWNER}："
           + "、".join(DEV_URL.format(n=i) for i in range(1, len(DEV_PORTS) + 1))
           + f"（{OWNER}在工作台里点链接会自动登录，不用密码；改代码会自动刷新）。用完或换项目时把占着的槽关掉。" if DEV_PORTS else "")
    )
    return base + (("\n\n工作 Profile：\n" + profile) if profile else "")


def _prompt(body: dict[str, Any], remote_files: list[dict[str, str]]) -> str:
    parts = []
    if body.get("handoff"):
        parts.append(str(body["handoff"]))
    if remote_files:
        rows = [f"- {x['name']}: {x['path']}" for x in remote_files]
        parts.append("<project_files>\n" + "\n".join(rows) + "\n</project_files>")
    parts.append(str(body.get("text") or ""))
    return "\n\n".join(parts)


def _clip(value: Any, limit: int) -> str:
    """工具参数/结果转成给人看的短文本：字符串原样，列表里的 text 块拼起来，其余转 JSON；超长截断。"""
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            elif isinstance(item, dict) and item.get("type") == "image":
                parts.append("[图片]")
            else:
                parts.append(json.dumps(item, ensure_ascii=False) if not isinstance(item, str) else item)
        text = "\n".join(parts)
    elif isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, indent=1)
        except Exception:
            text = str(value)
    return text if len(text) <= limit else text[:limit] + f"\n…（截断，共 {len(text)} 字）"


def _ctx_tokens(u: dict[str, Any]) -> int:
    return int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)


def _usage(raw: dict[str, Any], last_ctx: int = 0) -> dict[str, Any]:
    """result 里的 usage 是这一轮所有 API 调用的累计（干活步骤多就特别大），不能当上下文长度。
    真实上下文 = 最后一次调用读进去的量（last_ctx，由 assistant 事件里的 usage 算出）。"""
    u = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
    return {**u, "turn_total_tokens": _ctx_tokens(u), "context_tokens": last_ctx or _ctx_tokens(u)}


@app.get("/v1/health")
async def health(authorization: str | None = Header(default=None)):
    _auth(authorization)
    try:
        status = await _auth_status()
    except Exception:
        status = {}
    return _identity(
        ok=True, logged_in=bool(status.get("loggedIn")), auth_method=status.get("authMethod"),
        subscription_type=status.get("subscriptionType"), sandbox="landlock",
    )


@app.post("/v1/files")
async def stage_file(project_id: str = Form(...), file_id: str = Form(...), file: UploadFile = File(...),
                     authorization: str | None = Header(default=None)):
    _auth(authorization)
    root = _project_dir(project_id)
    root.mkdir(parents=True, exist_ok=True)
    dest_dir = root / "uploads"
    dest_dir.mkdir(exist_ok=True)
    advertised = int(file.size or 0) if getattr(file, "size", None) else 0
    _ensure_capacity(root, min(advertised, MAX_UPLOAD))
    file_id = _safe_id(file_id, "file id")
    name = _safe_name(file.filename or "file")
    dest = _inside(dest_dir / f"{file_id}--{name}", root)
    total = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD:
                    raise HTTPException(413, "upload too large")
                if _tree_size(root) + len(chunk) > MAX_PROJECT:
                    raise HTTPException(413, "bridge project storage limit reached")
                out.write(chunk)
        os.chmod(dest, 0o600)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    return _identity(ok=True, file={"id": file_id, "name": name, "path": str(dest), "size": total})


@app.post("/v1/messages")
async def messages(body: dict[str, Any], authorization: str | None = Header(default=None)):
    _auth(authorization)
    if body.get("account_id") != ACCOUNT_ID or body.get("bridge_id") != BRIDGE_ID:
        raise HTTPException(409, "bridge identity mismatch")
    session_id = _safe_session(body.get("session_id"))
    project = body.get("project") if isinstance(body.get("project"), dict) else {}
    container, root = await _prepare_project(project)
    # 项目须知做成真实文件（号最习惯直接改文件）：放在项目容器里（Git 项目在 repo 外面，不会出现在 git status）
    notes_path = container / "项目须知.md"
    notes_before = str(project.get("notes") or "")
    try:
        notes_path.write_text(notes_before, encoding="utf-8")
    except OSError:
        notes_path = None
    remote_files = []
    for row in body.get("files") or []:
        if not isinstance(row, dict):
            continue
        path = _inside(Path(str(row.get("path") or "")), container)
        if path.is_file():
            remote_files.append({"id": str(row.get("id") or ""), "name": _safe_name(str(row.get("name") or "file")), "path": str(path)})
    known = _load_sessions()
    resume = session_id in known or any((RUNTIME_HOME / ".claude" / "projects").glob(f"**/{session_id}.jsonl"))
    args = _sandbox_prefix(container) + [
        str(CLI), "--print", "--verbose", "--output-format", "stream-json",
        "--include-partial-messages", "--model", _model(body.get("model")),
        "--effort", str(body.get("effort") or "high"), "--permission-mode", "bypassPermissions",
        "--allowedTools", "Read", "Glob", "Grep", "Edit", "Write", "NotebookEdit", "Bash", "mcp__*",
        "--append-system-prompt", _system_prompt(str(body.get("profile") or "")) + (
            f"\n\n【项目须知文件】{notes_path}（{OWNER}和两个号共用）。要新增/修改雷点、偏好、约定，直接编辑这个文件即可，"
            f"做完这一轮工作台会自动保存，另一个号下次也会看到。" if notes_path else ""),
    ]
    args += (["--resume", session_id] if resume else ["--session-id", session_id])
    args.append(_prompt(body, remote_files))

    async def stream():
        text_seen = False
        last_ctx = 0
        proc = None
        async with _RUNS:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *args, cwd=str(root), env=_base_env(), stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    limit=STREAM_LINE_LIMIT,  # 默认一行 64KB，读图片/长文件时会超，导致误报中断
                )
                assert proc.stdout is not None
                async for raw in proc.stdout:
                    try:
                        ev = json.loads(raw.decode("utf-8", "replace"))
                    except Exception:
                        continue
                    if ev.get("type") == "stream_event":
                        inner = ev.get("event") or {}
                        delta = inner.get("delta") or {}
                        dtype = delta.get("type")
                        if dtype == "text_delta" and delta.get("text"):
                            text_seen = True
                            yield json.dumps(_identity(type="text", text=delta["text"]), ensure_ascii=False) + "\n"
                        elif dtype == "thinking_delta" and delta.get("thinking"):
                            yield json.dumps(_identity(type="thinking", text=delta["thinking"]), ensure_ascii=False) + "\n"
                        elif inner.get("type") == "content_block_start":
                            block = inner.get("content_block") or {}
                            if block.get("type") == "tool_use":
                                yield json.dumps(_identity(type="tool_use", id=block.get("id", ""), tool=block.get("name", "")), ensure_ascii=False) + "\n"
                    elif ev.get("type") == "assistant":
                        # 完整的一轮：补发工具的具体参数（给页面展开看）；没收到逐字流时补发正文
                        mu = (ev.get("message") or {}).get("usage")
                        if isinstance(mu, dict) and _ctx_tokens(mu):
                            last_ctx = _ctx_tokens(mu)
                        for block in ((ev.get("message") or {}).get("content") or []):
                            if block.get("type") == "tool_use":
                                yield json.dumps(_identity(type="tool_input", id=block.get("id", ""), tool=block.get("name", ""),
                                                           input=_clip(block.get("input"), 2000)), ensure_ascii=False) + "\n"
                            elif block.get("type") == "text" and block.get("text") and not text_seen:
                                yield json.dumps(_identity(type="text", text=block["text"]), ensure_ascii=False) + "\n"
                    elif ev.get("type") == "user":
                        # 工具结果（截短，只给页面看）
                        for block in ((ev.get("message") or {}).get("content") or []):
                            if isinstance(block, dict) and block.get("type") == "tool_result":
                                yield json.dumps(_identity(type="tool_result", id=block.get("tool_use_id", ""),
                                                           output=_clip(block.get("content"), 3000),
                                                           is_error=bool(block.get("is_error"))), ensure_ascii=False) + "\n"
                    elif ev.get("type") == "result":
                        yield json.dumps(_identity(type="usage", usage=_usage(ev, last_ctx)), ensure_ascii=False) + "\n"
                rc = await proc.wait()
                if rc != 0:
                    err = (await proc.stderr.read()).decode("utf-8", "replace")[-500:] if proc.stderr else ""
                    print(f"[bridge] claude exit {rc}: {err[-300:]}", flush=True)
                    yield json.dumps(_identity(type="error", text="Claude Code 执行失败", detail=err[-180:]), ensure_ascii=False) + "\n"
                else:
                    known.add(session_id)
                # 号改了须知文件 → 交给中控保存
                if notes_path is not None:
                    try:
                        after = notes_path.read_text(encoding="utf-8")
                    except OSError:
                        after = notes_before
                    if after.strip() != notes_before.strip():
                        yield json.dumps(_identity(type="notes_file", notes=after[:20000]), ensure_ascii=False) + "\n"
                    _save_sessions(known)
            except asyncio.CancelledError:
                if proc and proc.returncode is None:
                    proc.terminate()
                raise
            except Exception as exc:
                if proc and proc.returncode is None:
                    proc.terminate()
                print(f"[bridge] stream error: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
                yield json.dumps(_identity(type="error", text="bridge 执行中断",
                                           detail=f"{type(exc).__name__}: {str(exc)[:160]}"), ensure_ascii=False) + "\n"
            finally:
                # 中控断开（用户点了暂停 / 页面关了）时生成器可能是被直接关掉的（GeneratorExit），也要把 claude 停掉
                if proc and proc.returncode is None:
                    try:
                        proc.terminate()
                    except ProcessLookupError:
                        pass

    return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@app.post("/v1/project-status")
async def project_status(body: dict[str, Any], authorization: str | None = Header(default=None)):
    _auth(authorization)
    if body.get("account_id") != ACCOUNT_ID or body.get("bridge_id") != BRIDGE_ID:
        raise HTTPException(409, "bridge identity mismatch")
    project = body.get("project") if isinstance(body.get("project"), dict) else {}
    container, root = await _prepare_project(project)
    git_text = ""
    if (root / ".git").is_dir():
        args = _sandbox_prefix(container) + ["/usr/bin/git", "status", "--short", "--branch"]
        rc, out, err = await _run_text(args, root)
        git_text = out[:30000] if rc == 0 else ("git status failed: " + err[-300:])
    files = []
    for path in root.rglob("*"):
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        if not path.is_file() or ".git" in rel.parts or "node_modules" in rel.parts or "__pycache__" in rel.parts:
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        files.append({"path": str(rel), "name": path.name, "size": st.st_size, "mtime": int(st.st_mtime * 1000)})
    files.sort(key=lambda x: x["mtime"], reverse=True)
    return _identity(ok=True, git=git_text, files=files[:300])


@app.get("/v1/artifacts/{project_id}")
async def artifact(project_id: str, path: str, authorization: str | None = Header(default=None)):
    _auth(authorization)
    container = _project_dir(project_id)
    root = container / "repo" if (container / "repo" / ".git").is_dir() else container
    rel = Path(path)
    if rel.is_absolute() or ".." in rel.parts or any(x in rel.parts for x in (".git", ".claude", "node_modules")):
        raise HTTPException(400, "invalid artifact path")
    if rel.name in {".env", ".credentials.json", "config.private.json"} or rel.suffix.lower() in {".key", ".pem", ".p12"}:
        raise HTTPException(403, "private file is not downloadable")
    target = _inside(root / rel, root)
    if not target.is_file() and root != container:
        # 仓库里没有：再看项目文件夹（仓库外的 preview/、uploads/ 这类，号故意不放进别人的仓库）
        alt = _inside(container / rel, container)
        if alt.is_file():
            target = alt
    if not target.is_file():
        raise HTTPException(404, "artifact not found")
    headers = {"X-XW-Account": ACCOUNT_ID, "X-XW-Bridge": BRIDGE_ID, "X-XW-Exit": _exit_ip(), "Cache-Control": "no-store"}
    return FileResponse(target, filename=_safe_name(target.name), headers=headers)


@app.post("/v1/artifacts/{project_id}/delete")
async def delete_artifact(project_id: str, body: dict[str, Any], authorization: str | None = Header(default=None)):
    """用户在工作台「项目状态」里点 ×：删掉施工空间里的一个文件（和下载用同一套路径检查）。"""
    _auth(authorization)
    if body.get("account_id") != ACCOUNT_ID or body.get("bridge_id") != BRIDGE_ID:
        raise HTTPException(409, "bridge identity mismatch")
    container = _project_dir(project_id)
    root = container / "repo" if (container / "repo" / ".git").is_dir() else container
    rel = Path(str(body.get("path") or ""))
    if not str(rel) or rel.is_absolute() or ".." in rel.parts or any(x in rel.parts for x in (".git", ".claude", "node_modules")):
        raise HTTPException(400, "invalid artifact path")
    target = _inside(root / rel, root)
    if not target.is_file():
        raise HTTPException(404, "artifact not found")
    target.unlink()
    return _identity(ok=True, path=str(rel))


@app.post("/v1/summarize")
async def summarize(body: dict[str, Any], authorization: str | None = Header(default=None)):
    _auth(authorization)
    project = body.get("project") if isinstance(body.get("project"), dict) else {}
    container, root = await _prepare_project(project)
    material = json.dumps({
        "existing_summary": body.get("existing_summary") or "",
        "messages": body.get("messages") or [], "reason": body.get("reason") or "high",
    }, ensure_ascii=False)
    prompt = (
        "把下面工作窗口压成可交给另一个独立 Claude 会话的中文检查点。保留目标、已完成修改、"
        "文件路径、关键决定、验证结果、未完成事项和风险；不要写寒暄，不要推测，不超过1800字。\n\n" + material
    )
    args = _sandbox_prefix(container) + [
        str(CLI), "--print", "--tools", "", "--output-format", "json",
        "--model", MODEL_SONNET, prompt,
    ]
    async with _RUNS:
        try:
            out = await _run_json(args, root, 150)
            summary = str(out.get("result") or "").strip()
        except Exception as exc:
            raise HTTPException(502, f"summary failed: {type(exc).__name__}")
    return _identity(ok=True, summary=summary)


@app.get("/v1/quota")
async def quota(authorization: str | None = Header(default=None)):
    """开源版不带额度查询（它要用官方客户端的身份刷新登录、查内部接口）。"""
    _auth(authorization)
    return _identity(ok=False, bars=[], error="这个版本不查额度", stale=False)
