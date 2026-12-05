"""工作台：中央项目层、双账号分发和摘要交接。

安全边界：
- 本模块从不读取 Claude OAuth、HOME 或原生 JSONL；凭据只存在各自 bridge。
- 浏览器提供的 account_id 只能选择已登记且健康的 bridge，不能指定 URL。
- bridge 身份、账号、出口任一不符即失败，不自动回落另一个账号。
- 中央层只保存项目资料、公开消息时间线和明确生成的交接摘要。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import base64
import json
import mimetypes
import posixpath
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse


router = APIRouter()
BASE = Path(__file__).resolve().parent
STATE_DIR = Path(os.environ.get("XW_WORKBENCH_STATE_DIR", BASE / "workbench-state"))
BRIDGE_CONFIG_PATH = Path(os.environ.get(
    "XW_WORKBENCH_BRIDGE_CONFIG", STATE_DIR / "bridges.private.json"
))
MAX_UPLOAD_BYTES = int(os.environ.get("XW_WORKBENCH_MAX_UPLOAD_MB", "200")) * 1024 * 1024
MAX_PROJECT_BYTES = int(os.environ.get("XW_WORKBENCH_MAX_PROJECT_MB", "2048")) * 1024 * 1024
MIN_FREE_BYTES = int(os.environ.get("XW_WORKBENCH_MIN_FREE_MB", "1024")) * 1024 * 1024
MAX_TEXT_CHARS = int(os.environ.get("XW_WORKBENCH_MAX_TEXT_CHARS", "120000"))
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_GIT_RE = re.compile(r"^(?:https://github\.com/|git@github\.com:)[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?$")
_SAFE_FILE_RE = re.compile(r"[^A-Za-z0-9._()\[\] -]+")

# ---- 成员表（开源用）：谁在这个工作台里干活、住在哪台机器 ----
# 默认就是主站这一套（号A Max@RN + 号B Pro@Vultr + Codex@Vultr）。别人用时写一个 JSON（XW_WORKBENCH_MEMBERS 指向它）：
#   {"hosts": {"local": "本机"},
#    "members": [{"id": "main", "kind": "claude", "name": "主号", "host": "local", "home": "Max", "context_limit": 1000000},
#                {"id": "codex", "kind": "codex", "name": "Codex", "host": "local"}]}
# kind=claude 的成员要在 bridges.private.json 里有连接信息才会接上；kind=codex 由 Codex runner 领活。
# 交接目标、@ 列表、「你在哪台机器」、root 卡片默认发给哪台机器，全从这张表推出来。
_DEFAULT_WATERLINE_SMALL = {"auto": False, "high": 130_000, "urgent": 150_000, "flood": 158_000}
_DEFAULT_WATERLINE_BIG = {"auto": False, "high": 250_000, "urgent": 270_000, "flood": 280_000}
# >>> site-defaults：默认值（都能用环境变量改，见 README）
SITE_MEMBERS = {
    "hosts": {"local": "本机"},
    "members": [
        {"id": "main", "kind": "claude", "name": "主号", "host": "local", "home": "", "aliases": [],
         "context_limit": 200_000, "waterline": _DEFAULT_WATERLINE_SMALL},
    ],
}
SITE_OWNER = "用户"
SITE_DEV_URL = ""
SITE_DEPLOY_REPO = "/opt/workbench"
SITE_DEPLOY_SCRIPT = "deploy.sh"
SITE_DEPLOY_PATHS = ["server", "deploy.sh", "runners"]
SITE_GIT_CREDENTIALS = ""
SITE_DEPLOY_CMD = "sudo -n systemctl start --no-block workbench-deploy.service"
SITE_WARM_PROFILE = ("warm", "温和 · 保留语气")
# <<< site-defaults
DEFAULT_MEMBERS = SITE_MEMBERS


def _load_members() -> dict[str, Any]:
    path = os.environ.get("XW_WORKBENCH_MEMBERS", "")
    if not path:
        return DEFAULT_MEMBERS
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        hosts = {str(k): str(v) for k, v in (raw.get("hosts") or {}).items() if _ID_RE.fullmatch(str(k))}
        members = []
        for m in raw.get("members") or []:
            mid, kind = str(m.get("id") or ""), str(m.get("kind") or "")
            if not _ID_RE.fullmatch(mid) or kind not in ("claude", "codex") or mid in ("root", "her"):
                continue
            host = str(m.get("host") or next(iter(hosts), "local"))
            hosts.setdefault(host, host)
            def _txt(v: Any, fb: str, lim: int) -> str:
                return (" ".join(str(v or "").split()) or fb)[:lim]
            row = {"id": mid, "kind": kind, "name": _txt(m.get("name"), mid, 20), "host": host,
                   "home": _txt(m.get("home"), "", 40), "aliases": [str(a) for a in (m.get("aliases") or [])][:8]}
            if kind == "claude":
                limit = int(m.get("context_limit") or 200_000)
                row.update(context_limit=limit, waterline=m.get("waterline") or (_DEFAULT_WATERLINE_BIG if limit > 300_000 else _DEFAULT_WATERLINE_SMALL))
            members.append(row)
        if not any(m["kind"] == "claude" for m in members):
            raise ValueError("成员表里至少要有一个 claude 号")
        return {"hosts": hosts or {"local": "本机"}, "members": members}
    except Exception as exc:  # 配置写坏了不至于整个中控起不来：退回默认，并在日志里说清楚
        print(f"[workbench] 成员表 {path} 读不了（{exc}），用默认成员", flush=True)
        return DEFAULT_MEMBERS


MEMBERS = _load_members()
HOSTS: dict[str, str] = MEMBERS["hosts"]
MEMBER_BY_ID: dict[str, dict[str, Any]] = {m["id"]: m for m in MEMBERS["members"]}
# Code-level allowlist: bridges.private.json 只能给成员表里的 claude 号提供连接信息，不能凭空多出一个可路由的号
ROUTABLE_ACCOUNT_IDS = frozenset(m["id"] for m in MEMBERS["members"] if m["kind"] == "claude")
ACCOUNT_ORDER = [m["id"] for m in MEMBERS["members"] if m["kind"] == "claude"]
CODEX_IDS = frozenset(m["id"] for m in MEMBERS["members"] if m["kind"] == "codex")
ACCOUNT_DEFAULTS = {m["id"]: m for m in MEMBERS["members"] if m["kind"] == "claude"}


def _member_name(mid: str, default: str = "号") -> str:
    return (MEMBER_BY_ID.get(str(mid)) or {}).get("name") or {"root": "root 执行器", "her": "用户"}.get(str(mid), default)


def _handoff_targets() -> dict[str, str]:
    out: dict[str, str] = {}
    for m in MEMBERS["members"]:
        for key in [m["id"], m["name"], *m.get("aliases", [])]:
            out[str(key)] = m["id"]
            out[str(key).lower()] = m["id"]
    return out
# 控制面板里的自定义链接（开源版用：比如回到自己的聊天前端、额度页）。XW_WORKBENCH_LINKS='[{"label":"回聊天","href":"/chat/"}]'
def _load_links() -> list[dict[str, str]]:
    try:
        rows = json.loads(os.environ.get("XW_WORKBENCH_LINKS", "") or "[]")
        return [{"label": str(x["label"])[:20], "href": str(x["href"])[:300]} for x in rows
                if isinstance(x, dict) and x.get("label") and re.match(r"^(https?://|/)", str(x.get("href") or ""))][:6]
    except Exception:
        return []


LINKS = _load_links()

DEFAULT_PROFILES = [
    {"id": "work", "name": "工作 · 清爽", "prompt": "专注完成工作，说明关键判断，保留可验证结果；不要带入闲聊时的人设。", "builtin": True},
    {"id": SITE_WARM_PROFILE[0], "name": SITE_WARM_PROFILE[1], "prompt": "保留熟悉、温柔、直接的说话气质，但工作判断以准确、可验证和不破坏现有工程为先。", "builtin": True},
    {"id": "none", "name": "无额外人设", "prompt": "", "builtin": True},
]


def _plain(text: str) -> str:
    """搜索用：把 Markdown 记号去掉，图片写成 [图]、链接只留文字（用户看到的是排好版的字，搜的也该是）。"""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "[图]", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<(root_request|handoff)[^>]*>.*?</\1>", "", text, flags=re.S)
    return re.sub(r"\*\*|__|`+|^#+\s*", "", text, flags=re.M)


def _profile_public(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if k != "prompt"}
    text = re.sub(r"\s+", " ", str(row.get("prompt") or "")).strip()
    out["preview"] = text[:80] + ("…" if len(text) > 80 else "")
    return out


def _now_ms() -> int:
    return int(time.time() * 1000)


def _slug(value: str, prefix: str) -> str:
    raw = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")[:40]
    if not raw:  # 纯中文名（「测试项目」）挑不出英文：不能退回光秃秃的 prefix，否则所有中文名都撞成同一个 id
        return f"{prefix}-{uuid.uuid4().hex[:8]}"
    if not raw[0].isalpha():
        raw = prefix + "-" + raw
    return raw if _ID_RE.fullmatch(raw) else f"{prefix}-{uuid.uuid4().hex[:10]}"


def _clean_name(value: Any, fallback: str = "未命名", limit: int = 80) -> str:
    value = " ".join(str(value or "").split()).strip()
    return (value or fallback)[:limit]


def _safe_download_name(value: str) -> str:
    name = Path(value or "file").name[:180]
    name = _SAFE_FILE_RE.sub("_", name).strip(" .")
    return name or "file"


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    ascii_n = sum(1 for c in text if ord(c) < 128)
    return max(1, (len(text) - ascii_n) + (ascii_n + 3) // 4)


CODEX_RUNNER_TOKEN = os.environ.get("XW_CODEX_RUNNER_TOKEN", "")
ROOT_RUNNER_TOKEN = os.environ.get("XW_ROOT_RUNNER_TOKEN", "")  # Vultr 上 root 执行器专用，和 Codex runner 的不是同一把
ROOT_RUNNER_TOKEN_RN = os.environ.get("XW_ROOT_RUNNER_TOKEN_RN", "")  # RN 本机 root 执行器专用（又一把，只领 RN 的活）
# 每台机器一把 root 执行器令牌：XW_ROOT_RUNNER_TOKEN_<机器名大写>；老的 XW_ROOT_RUNNER_TOKEN 算 vultr 的
ROOT_HOSTS = HOSTS


def _root_tokens() -> dict[str, str]:
    toks = {h: os.environ.get(f"XW_ROOT_RUNNER_TOKEN_{h.upper()}", "") for h in HOSTS}
    if "vultr" in HOSTS:
        toks["vultr"] = ROOT_RUNNER_TOKEN or toks.get("vultr", "")
    if "rn" in HOSTS:
        toks["rn"] = ROOT_RUNNER_TOKEN_RN or toks.get("rn", "")
    return toks
_codex_runner_seen = 0.0


def _codex_ready() -> bool:
    return bool(CODEX_RUNNER_TOKEN) and time.monotonic() - _codex_runner_seen < 20


class WorkbenchStore:
    def __init__(self, root: Path = STATE_DIR):
        self.root = Path(root)
        self.db_path = self.root / "state.json"
        self.upload_root = self.root / "uploads"
        self.artifact_root = self.root / "artifacts"
        self.audit_path = self.root / "audit.jsonl"
        self._lock = threading.RLock()

    def _empty(self) -> dict[str, Any]:
        return {
            "version": 2, "projects": [], "sessions": [], "messages": {},
            "files": {}, "profiles": [dict(x) for x in DEFAULT_PROFILES], "jobs": [],
        }

    def _migrate(self, data: dict[str, Any]) -> dict[str, Any]:
        out = self._empty()
        if not isinstance(data, dict):
            return out
        for key in ("projects", "sessions", "jobs"):
            if isinstance(data.get(key), list):
                out[key] = data[key]
        for key in ("messages", "files"):
            if isinstance(data.get(key), dict):
                out[key] = data[key]
        if isinstance(data.get("profiles"), list):
            out["profiles"] = data["profiles"]
        known_profiles = {str(x.get("id")) for x in out["profiles"] if isinstance(x, dict)}
        for row in DEFAULT_PROFILES:
            if row["id"] not in known_profiles:
                out["profiles"].append(dict(row))
        for row in out["sessions"]:
            if not isinstance(row, dict):
                continue
            row.setdefault("profile_id", row.pop("profile", "work"))
            row.setdefault("selected_account", row.get("account_id", ACCOUNT_ORDER[0]))
            row.setdefault("native_sessions", {})
            row.setdefault("sync_cursors", {})
            row.setdefault("watermarks", {})
            row.setdefault("summary", "")
            row.setdefault("summary_seq", 0)
            row.setdefault("status", "ready")
        out["version"] = 2
        return out

    def _read(self) -> dict[str, Any]:
        try:
            return self._migrate(json.loads(self.db_path.read_text(encoding="utf-8")))
        except (FileNotFoundError, json.JSONDecodeError, TypeError, ValueError):
            return self._empty()

    def _write(self, data: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.db_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.db_path)

    def bootstrap(self) -> dict[str, Any]:
        with self._lock:
            d = self._read()
            return {
                "ok": True, "projects": d["projects"], "sessions": d["sessions"],
                "profiles": [_profile_public(x) for x in d["profiles"] if not x.get("hidden")],
                "files": d["files"],
                "limits": {"file_bytes": MAX_UPLOAD_BYTES, "project_bytes": MAX_PROJECT_BYTES},
                "members": [{k: m.get(k) for k in ("id", "kind", "name", "host", "home", "aliases")} for m in MEMBERS["members"]],
                "hosts": HOSTS,
                "links": LINKS,
                "collaboration": {"codex_adapter": _codex_ready(), "approval_required": True},
            }

    def create_project(self, body: dict[str, Any]) -> dict[str, Any]:
        name = _clean_name(body.get("name"), "新项目")
        remote = str(body.get("git_remote") or "").strip()
        if remote and not _GIT_RE.fullmatch(remote):
            raise ValueError("git_remote 目前只接受 GitHub HTTPS/SSH 仓库地址")
        auto_id = not body.get("id")
        pid = str(body.get("id") or _slug(name, "project"))
        if not _ID_RE.fullmatch(pid):
            raise ValueError("invalid project id")
        now = _now_ms()
        row = {
            "id": pid, "name": name, "kind": "git" if remote else "files",
            "git_remote": remote, "branch": _clean_name(body.get("branch"), "main"),
            "created_ms": now, "updated_ms": now,
        }
        with self._lock:
            d = self._read()
            if auto_id:
                while any(p.get("id") == pid for p in d["projects"]):
                    row["id"] = pid = f"{pid[:50]}-{uuid.uuid4().hex[:6]}"
            if any(p.get("id") == pid for p in d["projects"]):
                raise FileExistsError(pid)
            d["projects"].append(row)
            d["files"].setdefault(pid, [])
            self._write(d)
        return row

    def update_project(self, project_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """改项目名、仓库地址、分支。项目 id 不变（文件夹跟着 id 走，改了会找不到已有文件）。"""
        with self._lock:
            d = self._read()
            row = next((p for p in d["projects"] if p.get("id") == project_id), None)
            if row is None:
                raise KeyError("project")
            if "name" in body:
                row["name"] = _clean_name(body.get("name"), row.get("name") or "新项目")
            if "git_remote" in body:
                remote = str(body.get("git_remote") or "").strip()
                if remote and not _GIT_RE.fullmatch(remote):
                    raise ValueError("git_remote 目前只接受 GitHub HTTPS/SSH 仓库地址")
                row["git_remote"] = remote
                row["kind"] = "git" if remote else "files"
            if "branch" in body:
                row["branch"] = _clean_name(body.get("branch"), "main")
            row["updated_ms"] = _now_ms()
            self._write(d)
            return row

    def update_session(self, session_id: str, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            d = self._read()
            row = next((x for x in d["sessions"] if x.get("id") == session_id), None)
            if row is None:
                raise KeyError("session")
            if "title" in body:
                row["title"] = _clean_name(body.get("title"), row.get("title") or "新的工作窗口")
            self._write(d)
            return row

    def project(self, project_id: str) -> dict[str, Any] | None:
        with self._lock:
            return next((p for p in self._read()["projects"] if p.get("id") == project_id), None)

    def create_profile(self, body: dict[str, Any]) -> dict[str, Any]:
        name = _clean_name(body.get("name"), "我的 Profile", 40)
        prompt = str(body.get("prompt") or "").strip()[:12000]
        auto_id = not body.get("id")
        pid = str(body.get("id") or _slug(name, "profile"))
        if not _ID_RE.fullmatch(pid):
            raise ValueError("invalid profile id")
        row = {"id": pid, "name": name, "prompt": prompt, "builtin": False, "updated_ms": _now_ms()}
        with self._lock:
            d = self._read()
            if auto_id:
                while any(x.get("id") == pid for x in d["profiles"]):
                    row["id"] = pid = f"{pid[:50]}-{uuid.uuid4().hex[:6]}"
            if any(x.get("id") == pid for x in d["profiles"]):
                raise FileExistsError(pid)
            d["profiles"].append(row)
            self._write(d)
        return _profile_public(row)

    def get_profile(self, profile_id: str) -> dict[str, Any]:
        with self._lock:
            row = next((x for x in self._read()["profiles"] if x.get("id") == profile_id and not x.get("hidden")), None)
        if not row:
            raise KeyError(profile_id)
        return dict(row, preview=_profile_public(row)["preview"])

    def update_profile(self, profile_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """改名字/提示词；内置的也能改，reset=true 恢复内置默认。改完下一轮就用新的（这个 Profile 的窗口那一轮会重读缓存）。"""
        with self._lock:
            d = self._read()
            row = next((x for x in d["profiles"] if x.get("id") == profile_id and not x.get("hidden")), None)
            if not row:
                raise KeyError(profile_id)
            if body.get("reset"):
                base = next((x for x in DEFAULT_PROFILES if x["id"] == profile_id), None)
                if not base:
                    raise ValueError("只有内置的能恢复默认")
                row["name"], row["prompt"] = base["name"], base["prompt"]
            else:
                if "name" in body:
                    row["name"] = _clean_name(body.get("name"), row.get("name") or "Profile", 40)
                if "prompt" in body:
                    row["prompt"] = str(body.get("prompt") or "").strip()[:12000]
            row["updated_ms"] = _now_ms()
            self._write(d)
            return dict(row, preview=_profile_public(row)["preview"])

    def delete_profile(self, profile_id: str) -> str:
        """删 Profile：自己写的直接删，用它的窗口改用「工作」那个；内置的只是藏起来（不然下次启动又会补回来）。返回窗口改用的 id。"""
        with self._lock:
            d = self._read()
            live = [x for x in d["profiles"] if not x.get("hidden")]
            row = next((x for x in live if x.get("id") == profile_id), None)
            if not row:
                raise KeyError(profile_id)
            if len(live) <= 1:
                raise ValueError("至少要留一个 Profile")
            fallback = next((x["id"] for x in live if x["id"] != profile_id), "work")
            if row.get("builtin"):
                row["hidden"] = True
            else:
                d["profiles"] = [x for x in d["profiles"] if x is not row]
                for se in d["sessions"]:
                    if se.get("profile_id") == profile_id:
                        se["profile_id"] = fallback
            self._write(d)
            return fallback

    def profile_prompt(self, profile_id: str) -> str:
        with self._lock:
            row = next((x for x in self._read()["profiles"] if x.get("id") == profile_id), None)
            return str((row or {}).get("prompt") or "")

    def create_session(self, body: dict[str, Any], connected: set[str] | None = None) -> dict[str, Any]:
        project_id = str(body.get("project_id") or "")
        account_id = str(body.get("account_id") or "")
        if account_id not in (connected or set()):
            raise PermissionError("account_not_connected")
        now = _now_ms()
        with self._lock:
            d = self._read()
            if not any(p.get("id") == project_id for p in d["projects"]):
                raise KeyError("project")
            sid = "work-" + uuid.uuid4().hex[:12]
            effort = str(body.get("effort") or "high")
            if effort not in {"low", "medium", "high", "xhigh", "max"}:
                effort = "high"
            row = {
                "id": sid, "project_id": project_id, "selected_account": account_id,
                "title": _clean_name(body.get("title"), "新的工作窗口"),
                "model": _clean_name(body.get("model"), "Opus", 40), "effort": effort,
                "profile_id": _clean_name(body.get("profile_id") or body.get("profile"), "work", 40),
                "status": "ready", "native_sessions": {}, "sync_cursors": {}, "watermarks": {},
                "summary": "", "summary_seq": 0, "created_ms": now, "updated_ms": now,
            }
            d["sessions"].insert(0, row)
            d["messages"][sid] = []
            self._write(d)
        return row

    def session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            return next((x for x in self._read()["sessions"] if x.get("id") == session_id), None)

    def _search_scope(self, d: dict[str, Any], scope: str, project_id: str, session_id: str) -> list[dict[str, Any]]:
        sess = d["sessions"]
        if scope == "session":
            return [x for x in sess if x.get("id") == session_id]
        if scope == "project":
            return [x for x in sess if x.get("project_id") == project_id]
        return list(sess)

    def search(self, q: str, *, scope: str = "all", project_id: str = "", session_id: str = "", limit: int = 400) -> dict[str, Any]:
        """查找聊天记录（照聊天的做法）：只搜看得见的字（用户说的、号说的、过程里的小结），新→旧。"""
        q = (q or "").strip()[:100]
        if not q:
            return {"ok": True, "hits": [], "total": 0}
        rx = re.compile(re.escape(q), re.I)
        with self._lock:
            d = self._read()
            projects = {x.get("id"): x.get("name") or "" for x in d["projects"]}
            hits: list[dict[str, Any]] = []
            for se in self._search_scope(d, scope, project_id, session_id):
                for m in d["messages"].get(se.get("id"), []):
                    texts = [("", str(m.get("text") or ""))]
                    if m.get("role") != "user":
                        texts += [("过程", str(st.get("text") or "")) for st in (m.get("steps") or []) if st.get("kind") == "note"]
                    for where, t in texts:
                        t = _plain(t)
                        r = rx.search(t)
                        if not r:
                            continue
                        flat = lambda x: re.sub(r"\s+", " ", x)
                        hits.append({
                            "sid": se.get("id"), "title": se.get("title") or "窗口", "project": projects.get(se.get("project_id"), ""),
                            "pid": se.get("project_id"), "mid": m.get("id"), "role": m.get("role"), "account_id": m.get("account_id"),
                            "ms": int(m.get("created_ms") or se.get("created_ms") or 0), "where": where,
                            "before": flat(t[max(0, r.start() - 16):r.start()]), "match": r.group(0),
                            "after": flat(t[r.end():r.end() + 70]), "cut": r.start() > 16, "_n": len(hits),
                        })
                        break
        hits.sort(key=lambda h: (h["ms"], h.pop("_n")), reverse=True)   # 同一毫秒的按先后
        return {"ok": True, "hits": hits[:limit], "total": len(hits)}

    def search_days(self, *, scope: str = "all", project_id: str = "", session_id: str = "", tz: int = 0) -> dict[str, Any]:
        """日历：每天有哪些窗口说过话。tz = 浏览器的 getTimezoneOffset()（分钟），按用户那边的日子分。"""
        days: dict[str, dict[str, Any]] = {}
        with self._lock:
            d = self._read()
            for se in self._search_scope(d, scope, project_id, session_id):
                for m in d["messages"].get(se.get("id"), []):
                    ms = int(m.get("created_ms") or 0)
                    if not ms:
                        continue
                    k = time.strftime("%Y-%m-%d", time.gmtime(ms / 1000 - tz * 60))
                    day = days.setdefault(k, {"n": 0, "per": {}})
                    day["n"] += 1
                    per = day["per"].get(se["id"])
                    if per:
                        per["n"] += 1
                    else:
                        day["per"][se["id"]] = {"sid": se["id"], "pid": se.get("project_id"), "title": se.get("title") or "窗口",
                                                "n": 1, "mid": m.get("id"), "ms": ms}
        for day in days.values():
            day["per"] = sorted(day["per"].values(), key=lambda x: x["ms"])
        return {"ok": True, "days": days}

    def messages(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._read()["messages"].get(session_id, []))

    def append_message(self, session_id: str, role: str, text: str, *, account_id: str,
                       files: list[str] | None = None, usage: dict[str, Any] | None = None,
                       steps: list[dict[str, Any]] | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        row = {
            "id": "msg-" + uuid.uuid4().hex[:12], "role": role, "text": str(text or ""),
            "account_id": account_id, "files": list(files or []), "usage": usage or {},
            "created_ms": _now_ms(),
        }
        if steps:
            row["steps"] = steps[-200:]
        if extra:
            row.update(extra)
        with self._lock:
            d = self._read()
            if not any(x.get("id") == session_id for x in d["sessions"]):
                raise KeyError("session")
            d["messages"].setdefault(session_id, []).append(row)
            for s in d["sessions"]:
                if s.get("id") == session_id:
                    s["updated_ms"] = row["created_ms"]
                    s["selected_account"] = account_id
                    if usage:
                        wm = int(usage.get("context_tokens") or usage.get("input_tokens") or 0)
                        if wm:
                            s.setdefault("watermarks", {})[account_id] = wm
                    break
            self._write(d)
        return row

    def update_handoff(self, session_id: str, message_id: str, status: str, expect: str = "pending") -> dict[str, Any]:
        with self._lock:
            d = self._read()
            for m in d["messages"].get(session_id, []):
                if m.get("id") == message_id and isinstance(m.get("handoff"), dict):
                    if m["handoff"].get("status") != expect:
                        raise ValueError("handoff already " + str(m["handoff"].get("status")))
                    m["handoff"]["status"] = status
                    m["handoff"]["decided_ms"] = _now_ms()
                    self._write(d)
                    return m
        raise KeyError("handoff")

    def set_project_notes(self, project_id: str, notes: str, by: str) -> dict[str, Any]:
        """项目须知：用户和两个号共用，存中控，不属于任何一个号。"""
        with self._lock:
            d = self._read()
            for row in d["projects"]:
                if row.get("id") == project_id:
                    row["notes"] = str(notes or "").strip()[:20000]
                    row["notes_by"] = by
                    row["notes_ms"] = _now_ms()
                    self._write(d)
                    return row
        raise KeyError("project")

    def set_archived(self, kind: str, item_id: str, archived: bool) -> dict[str, Any]:
        """归档 = 从列表里收起来，数据不删，随时能找回。"""
        key = {"session": "sessions", "project": "projects"}[kind]
        with self._lock:
            d = self._read()
            for row in d[key]:
                if row.get("id") == item_id:
                    row["archived"] = bool(archived)
                    row["updated_ms"] = _now_ms()
                    self._write(d)
                    return row
        raise KeyError(kind)

    def set_native_session(self, session_id: str, account_id: str, native_id: str, cursor: int) -> None:
        with self._lock:
            d = self._read()
            for s in d["sessions"]:
                if s.get("id") == session_id:
                    s.setdefault("native_sessions", {})[account_id] = native_id
                    s.setdefault("sync_cursors", {})[account_id] = cursor
                    self._write(d)
                    return
            raise KeyError("session")

    def set_sync_cursor(self, session_id: str, account_id: str, cursor: int) -> None:
        with self._lock:
            d = self._read()
            for s in d["sessions"]:
                if s.get("id") == session_id:
                    s.setdefault("sync_cursors", {})[account_id] = cursor
                    self._write(d)
                    return
            raise KeyError("session")

    def checkpoint(self, session_id: str, account_id: str, summary: str, native_id: str) -> None:
        with self._lock:
            d = self._read()
            count = len(d["messages"].get(session_id, []))
            for s in d["sessions"]:
                if s.get("id") == session_id:
                    s["summary"] = summary[:50000]
                    s["summary_seq"] = count
                    s.setdefault("native_sessions", {})[account_id] = native_id
                    s.setdefault("sync_cursors", {})[account_id] = count
                    s.setdefault("watermarks", {})[account_id] = _estimate_tokens(summary)
                    s["updated_ms"] = _now_ms()
                    self._write(d)
                    return
            raise KeyError("session")

    def record_upload(self, project_id: str, original_name: str, stored_name: str, size: int) -> dict[str, Any]:
        row = {
            "id": "file-" + stored_name.split(".", 1)[0], "project_id": project_id,
            "name": original_name, "stored_name": stored_name, "size": size, "created_ms": _now_ms(),
        }
        with self._lock:
            d = self._read()
            d["files"].setdefault(project_id, []).append(row)
            self._write(d)
        return row

    def project_bytes(self, project_id: str) -> int:
        with self._lock:
            rows = self._read()["files"].get(project_id, [])
            return sum(max(0, int(x.get("size") or 0)) for x in rows if isinstance(x, dict))

    def audit(self, event: str, **fields: Any) -> None:
        """Append metadata-only evidence; prompt and response bodies are not accepted."""
        allowed = {"task_id", "session_id", "project_id", "account_id", "bridge_id",
                   "status", "duration_ms", "action", "error_code"}
        row = {"at_ms": _now_ms(), "event": str(event)[:64]}
        row.update({k: fields[k] for k in allowed if k in fields and fields[k] is not None})
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            with self.audit_path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            os.chmod(self.audit_path, 0o600)

    def create_collaboration_draft(self, body: dict[str, Any]) -> dict[str, Any]:
        session_id = str(body.get("session_id") or "")
        objective = str(body.get("objective") or "").strip()
        objective = re.sub(r"(?im)^(\s*(?:\w*(?:token|secret|password|api[_-]?key)|authorization)\s*[:=])[^\r\n]+", r"\1 [已脱敏]", objective)
        objective = re.sub(r"(?i)\b(?:https?://[^\s<>\"']+|sk-(?:ant-)?[A-Za-z0-9_-]{12,}|[0-9]{6,}:[A-Za-z0-9_-]{20,}|Bearer\s+[A-Za-z0-9_.=-]+)", "[已脱敏]", objective)[:4000]
        if not objective:
            raise ValueError("objective required")
        with self._lock:
            d = self._read()
            session = next((x for x in d["sessions"] if x.get("id") == session_id), None)
            if not session:
                raise KeyError("session")
            project_id = str(session.get("project_id") or "")
            known = {str(x.get("id")) for x in d["files"].get(project_id, []) if isinstance(x, dict)}
            file_ids = [str(x) for x in body.get("file_ids", []) if str(x) in known][:20]
            row = {
                "id": "job-" + uuid.uuid4().hex[:12], "kind": "codex", "status": "draft",
                "session_id": session_id, "project_id": project_id, "objective": objective,
                "file_ids": file_ids, "permission_level": "L1", "approved": False,
                "created_ms": _now_ms(), "updated_ms": _now_ms(),
            }
            d["jobs"].insert(0, row)
            self._write(d)
        self.audit("collaboration_draft", task_id=row["id"], session_id=session_id,
                   project_id=project_id, status="draft", action="codex")
        return row

    def approve_collaboration_draft(self, draft_id: str) -> dict[str, Any]:
        with self._lock:
            data = self._read()
            row = next((j for j in data["jobs"] if j.get("id") == draft_id
                        and j.get("kind") == "codex"), None)
            if row is None:
                raise KeyError(draft_id)
            if row["status"] == "approved":
                return dict(row)
            if row["status"] != "draft":
                raise ValueError("draft is not awaiting approval")
            row.update(status="approved", approved=True, updated_ms=_now_ms())
            self._write(data)
        self.audit("collaboration_approval", task_id=draft_id, session_id=row["session_id"],
                   project_id=row["project_id"], status="approved", action="codex")
        return dict(row)

    @staticmethod
    def _set_handoff_status(data: dict[str, Any], job: dict[str, Any], status: str) -> None:
        for m in data["messages"].get(str(job.get("session_id")), []):
            if m.get("id") == job.get("handoff_msg_id") and isinstance(m.get("handoff"), dict):
                m["handoff"]["status"] = status

    def queue_codex_handoff(self, session_id: str, message_id: str, objective: str) -> dict[str, Any]:
        """用户批准了「交给 Codex」的卡片：直接建一个已批准、已排队的 Codex 任务（Codex 不在线也先排着，上线就领）。"""
        with self._lock:
            d = self._read()
            session = next((x for x in d["sessions"] if x.get("id") == session_id), None)
            if not session:
                raise KeyError("session")
            row = {
                "id": "job-" + uuid.uuid4().hex[:12], "kind": "codex", "status": "approved", "approved": True,
                "dispatch_status": "queued", "session_id": session_id, "project_id": str(session.get("project_id") or ""),
                "objective": objective[:12000], "file_ids": [], "permission_level": "L1",
                "handoff_msg_id": message_id, "created_ms": _now_ms(), "updated_ms": _now_ms(),
            }
            d["jobs"].insert(0, row)
            for m in d["messages"].get(session_id, []):
                if m.get("id") == message_id and isinstance(m.get("handoff"), dict):
                    m["handoff"]["status"] = "codex_queued"
                    m["handoff"]["job_id"] = row["id"]
                    m["handoff"]["decided_ms"] = _now_ms()
            self._write(d)
        self.audit("collaboration_approval", task_id=row["id"], session_id=session_id,
                   project_id=row["project_id"], status="queued", action="codex")
        return row

    def root_decide(self, session_id: str, message_id: str, decision: str, sha: str) -> dict[str, Any]:
        with self._lock:
            d = self._read()
            m = next((x for x in d["messages"].get(session_id, []) if x.get("id") == message_id), None)
            rr = (m or {}).get("root_request")
            if not isinstance(rr, dict):
                raise KeyError("root_request")
            if rr.get("status") != "pending":
                raise ValueError("这张卡片已经处理过了")
            if decision == "reject":
                rr["status"] = "rejected"; rr["decided_ms"] = _now_ms(); self._write(d); return {"status": "rejected"}
            if sha != rr.get("sha256") or hashlib.sha256(rr["script"].encode()).hexdigest() != sha:
                raise PermissionError("你看到的命令和要执行的不是同一份，没执行。请刷新后重看")
            job = {"id": "rootjob-" + uuid.uuid4().hex[:12], "kind": "root", "approved": True, "dispatch_status": "queued",
                   "host": rr.get("host") or "vultr",
                   "session_id": session_id, "msg_id": message_id, "script": rr["script"], "sha256": sha,
                   "created_ms": _now_ms(), "updated_ms": _now_ms()}
            d["jobs"].insert(0, job)
            rr.update(status="queued", job_id=job["id"], decided_ms=_now_ms())
            self._write(d)
        self.audit("root_approved", task_id=job["id"], session_id=session_id, action="root", status="queued")
        return {"status": "queued", "job_id": job["id"]}

    def root_dispatch(self, operation: str, job_id: str = "", result: dict | None = None, host: str = "vultr"):
        with self._lock:
            d = self._read()
            jobs = [j for j in d["jobs"] if j.get("kind") == "root" and (j.get("host") or "vultr") == host]
            if operation == "ping":
                return {"queued": sum(1 for j in jobs if j.get("dispatch_status") == "queued")}
            if operation == "claim":
                job = next((j for j in reversed(jobs) if j.get("dispatch_status") == "queued" and j.get("approved") is True), None)
                if not job:
                    return None
                job.update(dispatch_status="running", updated_ms=_now_ms())
                self._set_root_status(d, job, "running")
                self._write(d)
                return {"id": job["id"], "script": job["script"], "sha256": job["sha256"]}
            job = next((j for j in jobs if j["id"] == job_id), None)
            if job is None:
                raise KeyError(job_id)
            if operation != "complete":
                raise ValueError("unknown operation")
            if job.get("dispatch_status") != "running":
                raise ValueError("任务不在执行中")
            ok = result.get("ok") is True
            out = re.sub(r"(?i)(bearer\s+[A-Za-z0-9._~+/=-]{8,}|sk-[A-Za-z0-9_-]{12,}|(?:token|secret|password|passwd)\s*[=:]\s*\S+)",
                         "[已遮]", str(result.get("output") or ""))[:8192]
            job.update(dispatch_status="completed" if ok else "failed", exit_code=result.get("exit_code"), updated_ms=_now_ms())
            self._set_root_status(d, job, "done" if ok else "failed")
            msg = {"id": "msg-" + uuid.uuid4().hex[:12], "role": "assistant", "account_id": "root",
                   "text": f"**{ROOT_HOSTS.get(host, host)} root 执行{'完成' if ok else '失败'}**（退出码 {result.get('exit_code')}）\n```\n{out or '（没有输出）'}\n```",
                   "files": [], "usage": {}, "created_ms": _now_ms(), "root_job": job["id"]}
            d["messages"].setdefault(job["session_id"], []).append(msg)
            for s in d["sessions"]:
                if s.get("id") == job["session_id"]:
                    s["updated_ms"] = msg["created_ms"]
            self._write(d)
        self.audit("root_finished", task_id=job_id, session_id=job["session_id"], action="root", status="ok" if ok else "error")
        return {"ok": True}

    @staticmethod
    def _set_root_status(d: dict[str, Any], job: dict[str, Any], status: str) -> None:
        for m in d["messages"].get(str(job.get("session_id")), []):
            if m.get("id") == job.get("msg_id") and isinstance(m.get("root_request"), dict):
                m["root_request"]["status"] = status

    def codex_queued_count(self) -> int:
        with self._lock:
            return sum(1 for j in self._read()["jobs"] if j.get("kind") == "codex" and j.get("dispatch_status") == "queued")

    def codex_dispatch(self, operation: str, job_id: str = "", result: dict | None = None):
        with self._lock:
            data = self._read()
            jobs = [row for row in data["jobs"] if row.get("kind") == "codex"]
            row = next((row for row in jobs if row["id"] == job_id), None)
            if operation == "claim":
                row = next((row for row in reversed(jobs) if row.get("dispatch_status") == "queued"
                            and row.get("approved") is True), None)
                if row is None:
                    return None
                row.update(dispatch_status="running", updated_ms=_now_ms())
                self._set_handoff_status(data, row, "codex_running")
            elif row is None:
                raise KeyError(job_id)
            elif operation == "status":
                return dict(row)
            elif operation == "queue":
                if row.get("approved") is not True:
                    raise ValueError("请先确认草稿")
                if not _codex_ready():
                    raise ValueError("Codex 执行端离线")
                if row.get("dispatch_status"):
                    return dict(row)
                row.update(dispatch_status="queued", updated_ms=_now_ms())
            elif operation == "complete":
                if row.get("dispatch_status") != "running":
                    raise ValueError("任务不在执行中")
                raw_out = str(result.get("output") or "")[:32000]
                rr = _ROOT_RE.search(raw_out)
                codex_host = next((MEMBER_BY_ID[c]["host"] for c in CODEX_IDS), next(iter(HOSTS)))
                root_card = _root_card(rr, codex_host) if rr else None
                output = _ROOT_RE.sub("（命令见下方「需要 root 执行」卡片）", raw_out)[:8192]
                if not rr and "<root_request" in raw_out:
                    output += "\n\n（Codex 交的 root 命令不完整——结尾被截掉了，没有生成卡片。请让他把命令拆短再交一次。）"
                output = re.sub(r"(?i)\b(?:https?://[^\s<>]+|sk-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9_.=-]+)", "[已脱敏]", output)
                ok = result.get("ok") is True or result.get("status") == "completed"
                row.update(dispatch_status="completed" if ok else "failed",
                           dispatch_output=output, updated_ms=_now_ms())
                if row.get("handoff_msg_id"):
                    self._set_handoff_status(data, row, "codex_done" if ok else "codex_failed")
                    msg = {"id": "msg-" + uuid.uuid4().hex[:12], "role": "assistant", "account_id": next(iter(sorted(CODEX_IDS)), "codex"),
                           "text": (output or "（Codex 没有输出）") + ("" if ok else "\n\n（Codex 报告失败）"),
                           "files": [], "usage": {}, "created_ms": _now_ms(), "codex_job": row["id"]}
                    if root_card:
                        msg["root_request"] = root_card
                    data["messages"].setdefault(row["session_id"], []).append(msg)
                    for s in data["sessions"]:
                        if s.get("id") == row["session_id"]:
                            s["updated_ms"] = msg["created_ms"]
            else:
                raise ValueError("unknown operation")
            self._write(data)
            return dict(row)

    def delete_file(self, file_id: str) -> dict[str, Any]:
        """用户在工作台点「删」：从项目文件列表移除，并删掉中控存的那份文件（已发给某个账号沙箱的副本不动）。"""
        with self._lock:
            d = self._read()
            for pid, rows in d["files"].items():
                for i, row in enumerate(rows):
                    if row.get("id") == file_id:
                        rows.pop(i)
                        self._write(d)
                        path = self.upload_root / pid / str(row.get("stored_name"))
                        try:
                            if path.is_file() and path.resolve().is_relative_to(self.upload_root.resolve()):
                                path.unlink()
                        except OSError:
                            pass
                        return row
        raise KeyError("file")

    def file(self, file_id: str) -> tuple[dict[str, Any], Path] | None:
        with self._lock:
            d = self._read()
            for pid, rows in d["files"].items():
                for row in rows:
                    if row.get("id") == file_id:
                        path = self.upload_root / pid / str(row.get("stored_name"))
                        return row, path
        return None


class BridgeRegistry:
    """Private bridge config loader and fail-closed identity verifier."""

    def __init__(self, config_path: Path = BRIDGE_CONFIG_PATH):
        self.config_path = Path(config_path)
        self._health_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def _configs(self) -> dict[str, dict[str, Any]]:
        try:
            if self.config_path.stat().st_mode & 0o077:
                return {}
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        rows = raw.get("bridges", raw) if isinstance(raw, dict) else {}
        out = {}
        for aid, cfg in rows.items() if isinstance(rows, dict) else []:
            if aid not in ROUTABLE_ACCOUNT_IDS or not isinstance(cfg, dict):
                continue
            if not cfg.get("url") or not cfg.get("token") or not cfg.get("bridge_id"):
                continue
            out[aid] = cfg
        return out

    def config(self, account_id: str) -> dict[str, Any]:
        cfg = self._configs().get(account_id)
        if not cfg:
            raise PermissionError("account_not_connected")
        return cfg

    async def _request(self, account_id: str, method: str, path: str, **kwargs):
        cfg = self.config(account_id)
        headers = dict(kwargs.pop("headers", {}) or {})
        headers["Authorization"] = "Bearer " + str(cfg["token"])
        verify: Any = cfg.get("ca_file", True)
        timeout = kwargs.pop("timeout", httpx.Timeout(650.0, connect=12.0))
        async with httpx.AsyncClient(base_url=str(cfg["url"]).rstrip("/"), verify=verify, timeout=timeout) as client:
            return await client.request(method, path, headers=headers, **kwargs)

    def _verify_identity(self, account_id: str, payload: dict[str, Any]) -> None:
        cfg = self.config(account_id)
        if payload.get("account_id") != account_id:
            raise PermissionError("bridge_account_mismatch")
        if payload.get("bridge_id") != cfg.get("bridge_id"):
            raise PermissionError("bridge_id_mismatch")
        expected_exit = str(cfg.get("expected_exit") or "")
        if expected_exit and payload.get("exit_ip") != expected_exit:
            raise PermissionError("bridge_exit_mismatch")

    async def health(self, account_id: str, *, fresh: bool = False) -> dict[str, Any]:
        now = time.time()
        cached = self._health_cache.get(account_id)
        if cached and not fresh and now - cached[0] < 30:
            return cached[1]
        resp = await self._request(account_id, "GET", "/v1/health", timeout=15.0)
        resp.raise_for_status()
        data = resp.json()
        self._verify_identity(account_id, data)
        if not data.get("logged_in"):
            raise PermissionError("bridge_not_logged_in")
        self._health_cache[account_id] = (now, data)
        return data

    async def public_accounts(self) -> list[dict[str, Any]]:
        cfgs = self._configs()

        async def one(aid: str) -> dict[str, Any]:
            base = ACCOUNT_DEFAULTS[aid]
            status, detail = "pending", "等待 bridge"
            if aid in cfgs:
                try:
                    h = await self.health(aid)
                    status, detail = "connected", str(h.get("subscription_type") or "已连接")
                except Exception:
                    status, detail = "offline", "bridge 不可用"
            return {"id": aid, "name": base["name"], "home": base.get("home", ""), "host": base.get("host"),
                    "status": status, "detail": detail, "context_limit": base["context_limit"]}
        return list(await asyncio.gather(*(one(aid) for aid in ACCOUNT_ORDER)))

    async def quota(self, account_id: str) -> dict[str, Any]:
        await self.health(account_id)
        resp = await self._request(account_id, "GET", "/v1/quota", timeout=25.0)
        resp.raise_for_status()
        data = resp.json()
        self._verify_identity(account_id, data)
        return {k: v for k, v in data.items() if k in {"ok", "bars", "stale", "error", "fetched_at"}}

    async def stream_message(self, account_id: str, payload: dict[str, Any]) -> AsyncIterator[str]:
        cfg = self.config(account_id)
        headers = {"Authorization": "Bearer " + str(cfg["token"])}
        verify: Any = cfg.get("ca_file", True)
        async with httpx.AsyncClient(base_url=str(cfg["url"]).rstrip("/"), verify=verify,
                                     timeout=httpx.Timeout(650.0, connect=12.0)) as client:
            async with client.stream("POST", "/v1/messages", headers=headers, json=payload) as resp:
                if resp.status_code != 200:
                    body = (await resp.aread()).decode("utf-8", "replace")[:300]
                    raise RuntimeError(f"bridge HTTP {resp.status_code}: {body}")
                async for line in resp.aiter_lines():
                    if line:
                        yield line

    async def stage_files(self, account_id: str, project_id: str,
                          files: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Copy central project files to the selected bridge; never share paths."""
        staged = []
        for row in files:
            path = Path(str(row.get("path") or ""))
            if not path.is_file():
                continue
            with path.open("rb") as source:
                resp = await self._request(
                    account_id, "POST", "/v1/files",
                    data={"project_id": project_id, "file_id": str(row["id"])},
                    files={"file": (str(row.get("name") or "file"), source, "application/octet-stream")},
                )
            resp.raise_for_status()
            data = resp.json()
            self._verify_identity(account_id, data)
            remote = data.get("file")
            if isinstance(remote, dict):
                staged.append(remote)
        return staged

    async def summarize(self, account_id: str, payload: dict[str, Any]) -> str:
        await self.health(account_id)
        resp = await self._request(account_id, "POST", "/v1/summarize", json=payload)
        resp.raise_for_status()
        data = resp.json()
        self._verify_identity(account_id, data)
        return str(data.get("summary") or "")

    async def project_status(self, account_id: str, project: dict[str, Any]) -> dict[str, Any]:
        health = await self.health(account_id)
        resp = await self._request(account_id, "POST", "/v1/project-status", json={
            "account_id": account_id, "bridge_id": health["bridge_id"], "project": project,
        })
        resp.raise_for_status()
        data = resp.json()
        self._verify_identity(account_id, data)
        return {"ok": True, "git": str(data.get("git") or ""), "files": data.get("files") or []}

    async def delete_artifact(self, account_id: str, project_id: str, path: str) -> None:
        health = await self.health(account_id)
        resp = await self._request(account_id, "POST", f"/v1/artifacts/{project_id}/delete", json={
            "account_id": account_id, "bridge_id": health["bridge_id"], "path": path,
        })
        if resp.status_code == 404:
            raise FileNotFoundError(path)
        resp.raise_for_status()
        self._verify_identity(account_id, resp.json())

    async def open_artifact(self, account_id: str, project_id: str, path: str):
        cfg = self.config(account_id)
        client = httpx.AsyncClient(base_url=str(cfg["url"]).rstrip("/"), verify=cfg.get("ca_file", True), timeout=120.0)
        request = client.build_request(
            "GET", f"/v1/artifacts/{project_id}", params={"path": path},
            headers={"Authorization": "Bearer " + str(cfg["token"])},
        )
        response = await client.send(request, stream=True)
        if response.status_code != 200:
            await response.aclose(); await client.aclose()
            raise RuntimeError(f"artifact HTTP {response.status_code}")
        if response.headers.get("X-XW-Account") != account_id or response.headers.get("X-XW-Bridge") != cfg.get("bridge_id"):
            await response.aclose(); await client.aclose()
            raise PermissionError("artifact bridge mismatch")
        expected = str(cfg.get("expected_exit") or "")
        if expected and response.headers.get("X-XW-Exit") != expected:
            await response.aclose(); await client.aclose()
            raise PermissionError("artifact exit mismatch")
        return client, response


store = WorkbenchStore()
bridges = BridgeRegistry()


_NOTES_RE = re.compile(r"<project_notes_update>(.*?)</project_notes_update>", re.S)
_IMG_MD_RE = re.compile(r"!\[[^\]\n]*\]\([^)\s]+\)")
_ROOT_RE = re.compile(r"<root_request(?:\s+host=[\"']?(rn|vultr)[\"']?)?\s*>(.*?)</root_request>", re.S | re.I)


def _root_card(m: "re.Match[str]", default_host: str) -> dict[str, Any] | None:
    script = (m.group(2) or "").strip("\n")[:12288]
    if not script.strip():
        return None
    host = (m.group(1) or default_host).lower()
    return {"script": script, "sha256": hashlib.sha256(script.encode()).hexdigest(), "status": "pending",
            "danger": _root_danger(script), "host": host if host in ROOT_HOSTS else default_host}
_DANGER = [(r"\brm\s+-[a-z]*[rf]", "删除文件"), (r"\bmkfs|\bdd\s+if=|\bwipefs", "格式化/抹盘"), (r"\b(reboot|shutdown|poweroff|halt)\b", "重启/关机"),
           (r"\b(iptables|nft|ufw)\b", "防火墙"), (r"\b(userdel|passwd|usermod|visudo|chpasswd)\b", "账号/权限"),
           (r"\bcaddy\b|/etc/caddy", "Caddy"), (r"chmod\s+-?R?\s*777", "放开全部权限"), (r"\bsystemctl\s+(stop|disable|mask)\b", "停服务"),
           (r"\bcurl\b[^|\n]*\|\s*(sudo\s+)?(ba)?sh", "下载后直接执行"), (r"\bDROP\s+(TABLE|DATABASE)\b|\bTRUNCATE\b", "删数据库数据")]


def _root_danger(script: str) -> list[str]:
    return [name for rx, name in _DANGER if re.search(rx, script, re.I)]
_HANDOFF_RE = re.compile(r"<handoff\s+to=[\"']?([^\"'>\s]+)[\"']?\s*>(.*?)</handoff>", re.S)
HANDOFF_TARGETS = _handoff_targets()


OWNER = os.environ.get("XW_WORKBENCH_OWNER", SITE_OWNER)


def _agent_profile(account_id: str, base: str, project: dict[str, Any]) -> str:
    """号的工作规矩（进系统说明，逐字稳定才吃得到缓存）：全部从成员表推出来，不写死谁是谁。"""
    m = ACCOUNT_DEFAULTS[account_id]
    me, host = m["name"], str(m.get("host") or "")
    host_name = HOSTS.get(host, host)
    others = [x for x in MEMBERS["members"] if x["id"] != account_id]
    notes = str(project.get("notes") or "").strip()[:20000]
    if others:
        who = ("同一个窗口里还有" + "、".join(f"「{x['name']}」（在 {HOSTS.get(x['host'], x['host'])}）" for x in others)
               + f"，大家共用一条时间线，{OWNER}在中间把关。\n")
        handoff = (f"【交接】需要别人接手时（例如别的机器上的事，交给住在那台机器上的成员），"
                   f"在回复最后附一段：<handoff to=\"{'|'.join(x['name'] for x in others)}\">写清楚目标、具体步骤/命令、做完要回报什么</handoff>。"
                   f"一次只交一件；用户批准后对方才会收到。别人交给你的任务做完后，同样用 <handoff> 把结果交回去。\n")
    else:
        who, handoff = f"这个工作台只有你一个号，{OWNER}在旁边把关。\n", ""
    rules = (
        f"\n\n【你是谁】你是工作台里的「{me}」，住在 {host_name}。" + who + handoff +
        f"【要 root】你所在机器（{host_name}）上需要 root 的操作，不要让用户去终端复制粘贴："
        f"先用只读命令查清楚，再在回复最后附 <root_request host=\"{host}\">要以 root 原样执行的命令</root_request>"
        f"（一次一块，3000 字以内；先检查再动手，改配置前先备份、改完先校验再重载；别把密码令牌写进命令，要用就现读）。"
        f"用户在红卡片上看过点批准，那台机器的 root 执行器才原样执行，结果自动回到窗口。删除、动防火墙/SSH、重启机器这类先只出方案等用户拍板。\n"
        f"【给用户看成果】要给用户看图片、网页、文档时，直接在回复里写 ![说明](项目里的相对路径) 显示图片，"
        f"或 [文件名](项目里的相对路径) 给可点开的链接（网页点开能看效果）。不用让用户自己去找文件。\n"
        f"【项目须知】用户和几个号共同维护的项目须知在项目文件夹里的「项目须知.md」（系统会给出完整路径）：每轮开工前先读一遍并遵守；"
        f"用户给了新的雷点/偏好/约定、或须知需要改时，直接改那个文件。"
        f"（须知正文故意不放在这段说明里：说明逐字不变才吃得到缓存，须知一改就会让这个项目所有窗口整段重读。）"
        + ("" if notes else "目前须知是空的。")
    )
    return (base or "") + rules



class TaskHub:
    """发出去的活在后台跑，不跟着页面连接走。

    页面断开（手机切后台、网络抖）只是不再收事件；任务照跑、照存。
    页面回来用 /api/workbench/tasks/{id}/events?after=序号 从断点续看。
    只存在 chat-api 进程内存里：chat-api 重启时正在跑的任务会丢（已存下的消息不丢）。
    """

    KEEP_MS = 30 * 60 * 1000  # 结束的任务事件留 30 分钟，够页面回来补看

    def __init__(self):
        self.tasks: dict[str, dict[str, Any]] = {}

    def create(self, session_id: str) -> dict[str, Any]:
        self._gc()
        task = {"id": "task-" + uuid.uuid4().hex[:12], "session_id": session_id, "events": [],
                "done": False, "status": "running", "created_ms": _now_ms(), "cond": asyncio.Condition()}
        self.tasks[task["id"]] = task
        return task

    def running_for(self, session_id: str) -> dict[str, Any] | None:
        return next((x for x in self.tasks.values() if x["session_id"] == session_id and not x["done"]), None)

    async def push(self, task: dict[str, Any], ev: dict[str, Any]) -> None:
        async with task["cond"]:
            ev = dict(ev)
            ev["seq"] = len(task["events"]) + 1
            task["events"].append(ev)
            task["cond"].notify_all()

    async def finish(self, task: dict[str, Any], status: str) -> None:
        async with task["cond"]:
            task["done"] = True
            task["status"] = status
            task["finished_ms"] = _now_ms()
            task["cond"].notify_all()

    def _gc(self) -> None:
        now = _now_ms()
        for tid in [k for k, v in self.tasks.items() if v["done"] and now - v.get("finished_ms", now) > self.KEEP_MS]:
            self.tasks.pop(tid, None)


tasks = TaskHub()
_BG: set[asyncio.Task] = set()  # 防止后台任务被垃圾回收


# 换号接手时带过去的：这个号没参与的那段对话里，最近多少条、每条最多多少字（只带对话正文，不带工具过程和思考）
HANDOFF_MESSAGES = int(os.environ.get("XW_WORKBENCH_HANDOFF_MESSAGES", "40") or 40)
HANDOFF_CHARS = int(os.environ.get("XW_WORKBENCH_HANDOFF_CHARS", "6000") or 6000)


def _handoff_text(session: dict[str, Any], messages: list[dict[str, Any]], cursor: int) -> str:
    missing = messages[max(0, cursor):]
    parts = []
    if session.get("summary"):
        parts.append("<shared_checkpoint>\n" + str(session["summary"]) + "\n</shared_checkpoint>")
    if missing:
        rows = []
        for m in missing[-HANDOFF_MESSAGES:]:
            role = "用户" if m.get("role") == "user" else "助手"
            rows.append(f"{role}: {str(m.get('text') or '')[:HANDOFF_CHARS]}")
        parts.append("<account_handoff>\n" + "\n\n".join(rows) + "\n</account_handoff>")
    return "\n\n".join(parts)


async def _connected_ids() -> set[str]:
    rows = await bridges.public_accounts()
    return {x["id"] for x in rows if x["status"] == "connected"}


@router.get("/api/workbench/bootstrap")
async def bootstrap():
    data = store.bootstrap()
    data["accounts"] = await bridges.public_accounts()
    data["dev_slots"] = _dev_urls()
    data["wallpaper"] = os.environ.get("XW_WORKBENCH_WALLPAPER", "")   # 背景图地址（开源版用；主站的壁纸走「装扮」）
    return data


@router.get("/api/workbench/search")
async def search_history(q: str = "", scope: str = "all", project_id: str = "", session_id: str = ""):
    return await asyncio.to_thread(store.search, q, scope=scope, project_id=project_id, session_id=session_id)


@router.get("/api/workbench/search/days")
async def search_days(scope: str = "all", project_id: str = "", session_id: str = "", tz: int = 0):
    return await asyncio.to_thread(store.search_days, scope=scope, project_id=project_id, session_id=session_id, tz=max(-900, min(900, tz)))


# ---------- 开发预览槽（dev1~N）：不用另记密码 ----------
# 用户在工作台里点 devN 链接 → 前端先要一张 90 秒的票 → 带票打开 devN/__xw_dev_login
# → 反代（Caddy forward_auth）每个请求都来 /api/workbench/dev-auth 问一句：票对就种 30 天 cookie，cookie 对就放行。
# 票和 cookie 都是用本机钥匙签的（STATE_DIR/dev-preview.key，自动生成），只认对应那个槽；不经过聊天、不进日志。
DEV_URL = os.environ.get("XW_WORKBENCH_DEV_URL", SITE_DEV_URL)
DEV_SLOTS = int(os.environ.get("XW_WORKBENCH_DEV_SLOTS", "3") or 0)
DEV_COOKIE = "xw_dev"
DEV_LOGIN = "/__xw_dev_login"
DEV_TICKET_S = 90
DEV_COOKIE_S = 30 * 86400
_dev_key_cache: bytes | None = None


def _dev_urls() -> list[str]:
    return [DEV_URL.format(n=i) for i in range(1, DEV_SLOTS + 1)] if DEV_URL and DEV_SLOTS > 0 else []


def _dev_slot(host: str) -> int:
    from urllib.parse import urlsplit
    host = (host or "").split(",")[0].strip().lower().split(":")[0]
    for i, u in enumerate(_dev_urls(), 1):
        if host and (urlsplit(u).hostname or "").lower() == host:
            return i
    return 0


def _dev_key() -> bytes:
    global _dev_key_cache
    if _dev_key_cache:
        return _dev_key_cache
    path = STATE_DIR / "dev-preview.key"
    try:
        key = path.read_bytes()
    except FileNotFoundError:
        key = b""
    if len(key) < 32:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        key = os.urandom(32)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
    _dev_key_cache = key
    return key


def _dev_sign(kind: str, slot: int, ttl: int) -> str:
    exp = int(time.time()) + ttl
    sig = hmac.new(_dev_key(), f"{kind}.{slot}.{exp}".encode(), hashlib.sha256).hexdigest()[:40]
    return f"{exp}.{sig}"


def _dev_valid(kind: str, slot: int, token: str) -> bool:
    exp, _, sig = (token or "").partition(".")
    if not exp.isdigit() or int(exp) < time.time() or not slot:
        return False
    good = hmac.new(_dev_key(), f"{kind}.{slot}.{exp}".encode(), hashlib.sha256).hexdigest()[:40]
    return hmac.compare_digest(sig, good)


def _dev_denied() -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>开发预览</title><div style='font:16px/1.7 system-ui,sans-serif;max-width:340px;margin:30vh auto;padding:0 20px;color:#4a3b2f'>"
        "<b>这是工作台的开发预览</b><br>请回到工作台，点号发给你的预览链接打开（会自动登录）。"
        "<p><a href='javascript:history.back()' style='display:inline-block;margin-top:14px;padding:8px 18px;border-radius:99px;background:#d9774b;color:#fff;text-decoration:none'>← 返回</a></p></div>",
        status_code=401)


@router.post("/api/workbench/dev-ticket")
async def dev_ticket(req: Request):
    """前端点预览链接时要票（这个接口在工作台的门里面，外人要不到）。"""
    from urllib.parse import quote, urlsplit
    url = str((await req.json()).get("url") or "")
    u = urlsplit(url)
    slot = _dev_slot(u.hostname or "")
    if not slot or u.scheme not in ("http", "https"):
        raise HTTPException(400, "不是开发预览链接")
    nxt = (u.path or "/") + (("?" + u.query) if u.query else "") + (("#" + u.fragment) if u.fragment else "")
    return {"url": f"{u.scheme}://{u.netloc}{DEV_LOGIN}?t={_dev_sign('t', slot, DEV_TICKET_S)}&next={quote(nxt, safe='')}"}


@router.get("/api/workbench/dev-auth")
async def dev_auth(req: Request):
    """反代每个预览请求都先问这里：200 放行；302+种 cookie；401 挡住。"""
    from http.cookies import SimpleCookie
    from urllib.parse import parse_qs, urlsplit
    slot = _dev_slot(req.headers.get("x-forwarded-host") or req.headers.get("host") or "")
    if not slot:
        return Response("不是预览槽", status_code=403)
    uri = urlsplit(req.headers.get("x-forwarded-uri") or "/")
    if uri.path == DEV_LOGIN:
        q = parse_qs(uri.query)
        if not _dev_valid("t", slot, (q.get("t") or [""])[0]):
            return _dev_denied()
        nxt = (q.get("next") or ["/"])[0]
        if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt:
            nxt = "/"
        return Response(status_code=302, headers={
            "Location": nxt, "Cache-Control": "no-store",
            "Set-Cookie": f"{DEV_COOKIE}={_dev_sign('c', slot, DEV_COOKIE_S)}; Path=/; Max-Age={DEV_COOKIE_S}; Secure; HttpOnly; SameSite=Lax"})
    jar = SimpleCookie()
    try:
        jar.load(req.headers.get("cookie") or "")
    except Exception:
        pass
    if DEV_COOKIE in jar and _dev_valid("c", slot, jar[DEV_COOKIE].value):
        return Response(status_code=200)
    return _dev_denied()


@router.post("/api/workbench/projects")
async def create_project(req: Request):
    try:
        return {"ok": True, "project": store.create_project(await req.json())}
    except FileExistsError:
        raise HTTPException(409, "project id already exists")
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/workbench/profiles")
async def create_profile(req: Request):
    try:
        return {"ok": True, "profile": store.create_profile(await req.json())}
    except FileExistsError:
        raise HTTPException(409, "profile id already exists")
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/workbench/profiles/{profile_id}")
async def get_profile(profile_id: str):
    try:
        return {"ok": True, "profile": store.get_profile(profile_id)}
    except KeyError:
        raise HTTPException(404, "profile not found")


@router.post("/api/workbench/profiles/{profile_id}/update")
async def update_profile(profile_id: str, req: Request):
    try:
        row = store.update_profile(profile_id, await req.json())
    except KeyError:
        raise HTTPException(404, "profile not found")
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))
    store.audit("profile_updated", action="update", detail=profile_id)
    return {"ok": True, "profile": row}


@router.post("/api/workbench/profiles/{profile_id}/delete")
async def delete_profile(profile_id: str):
    try:
        fallback = store.delete_profile(profile_id)
    except KeyError:
        raise HTTPException(404, "profile not found")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    store.audit("profile_deleted", action="delete", detail=profile_id)
    return {"ok": True, "fallback": fallback}


@router.post("/api/workbench/collaboration/drafts")
async def create_collaboration_draft(req: Request):
    """Save a reviewable Codex task package; this endpoint never dispatches it."""
    try:
        row = store.create_collaboration_draft(await req.json())
        return {"ok": True, "draft": row, "dispatch_available": False,
                "message": "草稿已保存；Codex 官方适配器接入前不会投递"}
    except KeyError:
        raise HTTPException(404, "session not found")
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/workbench/collaboration/drafts/{draft_id}/approve")
async def approve_collaboration_draft(draft_id: str):
    try:
        row = store.approve_collaboration_draft(draft_id)
    except KeyError:
        raise HTTPException(404, "draft not found")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return {"ok": True, "draft": row, "dispatch_available": _codex_ready(),
            "message": "草稿已确认"}


@router.post("/api/workbench/collaboration/drafts/{draft_id}/dispatch")
async def dispatch_codex_draft(draft_id: str):
    try:
        row = store.codex_dispatch("queue", draft_id)
    except KeyError:
        raise HTTPException(404, "draft not found")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return {"ok": True, "draft": row}


@router.get("/api/workbench/collaboration/drafts/{draft_id}")
async def codex_draft_status(draft_id: str):
    try:
        row = store.codex_dispatch("status", draft_id)
    except KeyError:
        raise HTTPException(404, "draft not found")
    return {"ok": True, "status": row.get("dispatch_status", "undispatched"),
            "output": row.get("dispatch_output", "")}


@router.post("/api/workbench/collaboration/runner", include_in_schema=False)
async def codex_runner(req: Request):
    global _codex_runner_seen
    provided = req.headers.get("authorization", "").encode()
    expected = ("Bearer " + CODEX_RUNNER_TOKEN).encode()
    if not CODEX_RUNNER_TOKEN or not hmac.compare_digest(provided, expected):
        raise HTTPException(401, "unauthorized")
    body = await req.json()
    operation = body.get("operation")
    _codex_runner_seen = time.monotonic()
    if operation == "ping":  # 只报到、不领活（runner --check 用）
        return {"ok": True, "queued": store.codex_queued_count()}
    if operation == "claim":
        row = store.codex_dispatch("claim")
        return {"job": {"id": row["id"], "objective": row["objective"]} if row else None}
    if operation == "complete":
        try:
            store.codex_dispatch("complete", str(body.get("id", "")), body)
        except KeyError:
            raise HTTPException(404, "draft not found")
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        return {"ok": True}
    raise HTTPException(400, "unknown operation")


@router.post("/api/workbench/sessions/{session_id}/root/{message_id}")
async def decide_root(session_id: str, message_id: str, req: Request):
    """用户对「需要 root 执行」卡片点批准/不行。批准必须带上用户看到的那份命令的 sha256，对不上就不执行。"""
    body = await req.json()
    decision = str(body.get("decision") or "")
    if decision not in ("approve", "reject"):
        raise HTTPException(400, "decision must be approve or reject")
    try:
        return {"ok": True, **store.root_decide(session_id, message_id, decision, str(body.get("sha256") or ""))}
    except KeyError:
        raise HTTPException(404, "card not found")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    except PermissionError as exc:
        raise HTTPException(409, str(exc))


@router.post("/api/workbench/collaboration/root-runner", include_in_schema=False)
async def root_runner(req: Request):
    """Vultr 上 root 执行器专用（单独令牌）：ping / claim / complete。它只执行用户批准过的原样命令。"""
    provided = req.headers.get("authorization", "").encode()
    host = None
    for h, tok in _root_tokens().items():
        if tok and len(tok) >= 32 and hmac.compare_digest(provided, ("Bearer " + tok).encode()):
            host = h
    if host is None:
        raise HTTPException(401, "unauthorized")
    body = await req.json()
    op = body.get("operation")
    try:
        if op == "ping":
            return {"ok": True, "host": host, **store.root_dispatch("ping", host=host)}
        if op == "claim":
            return {"job": store.root_dispatch("claim", host=host)}
        if op == "complete":
            return store.root_dispatch("complete", str(body.get("id", "")), body, host=host)
    except KeyError:
        raise HTTPException(404, "job not found")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    raise HTTPException(400, "unknown operation")


@router.post("/api/workbench/sessions")
async def create_session(req: Request):
    try:
        return {"ok": True, "session": store.create_session(await req.json(), await _connected_ids())}
    except KeyError:
        raise HTTPException(404, "project not found")
    except PermissionError:
        raise HTTPException(409, "account is not connected")
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/workbench/sessions/{session_id}")
async def get_session(session_id: str):
    row = store.session(session_id)
    if not row:
        raise HTTPException(404, "session not found")
    running = tasks.running_for(session_id)
    return {"ok": True, "session": row, "messages": store.messages(session_id),
            "active_task": ({"id": running["id"], "last_seq": len(running["events"])} if running else None)}


@router.post("/api/workbench/uploads")
async def upload(req: Request):
    raw_len = req.headers.get("content-length", "")
    if raw_len.isdigit() and int(raw_len) > MAX_UPLOAD_BYTES + 1024 * 1024:
        raise HTTPException(413, "upload too large")
    form = await req.form()
    project_id = str(form.get("project_id") or "")
    file = form.get("file")
    if not store.project(project_id):
        raise HTTPException(404, "project not found")
    if file is None or isinstance(file, str):
        raise HTTPException(400, "file field required")
    current_bytes = store.project_bytes(project_id)
    if current_bytes >= MAX_PROJECT_BYTES:
        raise HTTPException(413, "project storage limit reached")
    original = _safe_download_name(str(getattr(file, "filename", "") or ""))
    suffix = Path(original).suffix.lower()
    if len(suffix) > 16 or not re.fullmatch(r"(?:\.[a-z0-9]+)?", suffix):
        suffix = ""
    stored = uuid.uuid4().hex + suffix
    dest_dir = store.upload_root / project_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    free_bytes = shutil.disk_usage(dest_dir).free
    if free_bytes < MIN_FREE_BYTES + min(MAX_UPLOAD_BYTES, MAX_PROJECT_BYTES - current_bytes):
        raise HTTPException(507, "server storage reserve is too low")
    dest = dest_dir / stored
    total = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, "upload too large")
                if current_bytes + total > MAX_PROJECT_BYTES:
                    raise HTTPException(413, "project storage limit reached")
                out.write(chunk)
        os.chmod(dest, 0o600)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    return {"ok": True, "file": store.record_upload(project_id, original, stored, total)}


@router.get("/api/workbench/files/{file_id}")
async def download_file(file_id: str, inline: int = 0):
    found = store.file(file_id)
    if not found or not found[1].is_file():
        raise HTTPException(404, "file not found")
    row, path = found
    name = _safe_download_name(str(row.get("name") or "file"))
    if inline:  # 气泡里的缩略图 / 点开直接看；html 一律当下载，免得在主站域名下执行
        mt = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if mt in ("text/html", "image/svg+xml", "application/xhtml+xml", "text/xml", "application/xml"):
            mt = "application/octet-stream"
        return FileResponse(path, media_type=mt, filename=name, content_disposition_type="inline",
                            headers={"X-Content-Type-Options": "nosniff"})
    return FileResponse(path, filename=name)


@router.post("/api/workbench/files/{file_id}/delete")
async def delete_file(file_id: str):
    try:
        row = store.delete_file(file_id)
    except KeyError:
        raise HTTPException(404, "file not found")
    store.audit("file_deleted", project_id=str(row.get("project_id") or ""), action="delete")
    return {"ok": True, "file": {"id": row.get("id"), "project_id": row.get("project_id")}}


@router.get("/api/workbench/quota")
async def quota():
    rows = await bridges.public_accounts()

    async def one(row):
        if row["id"] == "current" and row["status"] != "connected":
            try:   # 主站里才有 dashmod（号B额度的老路）；开源单独跑时没有，就照常报「没接上」
                from dashmod import quota as current_subscription_quota
            except ImportError:
                return {"id": row["id"], "ok": False, "error": row["detail"]}
            result = await current_subscription_quota()
            return {"id": "current", "source": "vultr_subscription", **{
                key: result[key] for key in ("ok", "bars", "stale", "error", "fetched_at")
                if key in result
            }}
        if row["status"] != "connected":
            return {"id": row["id"], "ok": False, "error": row["detail"]}
        try:
            return {"id": row["id"], **(await bridges.quota(row["id"]))}
        except Exception:
            return {"id": row["id"], "ok": False, "error": "额度暂时不可用"}
    return {"ok": True, "accounts": list(await asyncio.gather(*(one(x) for x in rows)))}


@router.get("/api/workbench/projects/{project_id}/status")
async def project_status(project_id: str, account_id: str):
    project = store.project(project_id)
    if not project:
        raise HTTPException(404, "project not found")
    try:
        return await bridges.project_status(account_id, project)
    except Exception as exc:
        raise HTTPException(502, f"project status unavailable: {type(exc).__name__}")


@router.get("/api/workbench/projects/{project_id}/artifact")
async def artifact(project_id: str, account_id: str, path: str, inline: int = 0):
    if not store.project(project_id):
        raise HTTPException(404, "project not found")
    try:
        client, response = await bridges.open_artifact(account_id, project_id, path)
    except Exception as exc:
        raise HTTPException(502, f"artifact unavailable: {type(exc).__name__}")

    async def chunks():
        try:
            async for chunk in response.aiter_bytes():
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    media = response.headers.get("content-type", "application/octet-stream")
    if inline:
        guessed = _guess_mime(path)
        media = guessed or media
        if media.startswith("text/") or media in ("application/json", "application/javascript", "image/svg+xml"):
            media = media.split(";")[0] + "; charset=utf-8"
        headers["Content-Disposition"] = "inline"
        if any(x in media for x in ("html", "svg", "xml")):
            # 直接打开也不让里面的脚本跑（预览网页效果走 preview-html + 沙盒 iframe）
            headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"
    elif response.headers.get("content-disposition"):
        headers["Content-Disposition"] = response.headers["content-disposition"]
    return StreamingResponse(chunks(), media_type=media, headers=headers)


_MIME = {".html": "text/html", ".htm": "text/html", ".css": "text/css", ".js": "application/javascript", ".mjs": "application/javascript",
         ".json": "application/json", ".md": "text/markdown", ".txt": "text/plain", ".csv": "text/csv", ".py": "text/plain",
         ".sh": "text/plain", ".ts": "text/plain", ".tsx": "text/plain", ".jsx": "text/plain", ".yaml": "text/plain", ".yml": "text/plain",
         ".xml": "application/xml", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
         ".gif": "image/gif", ".webp": "image/webp", ".ico": "image/x-icon", ".pdf": "application/pdf", ".mp3": "audio/mpeg",
         ".mp4": "video/mp4", ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf"}


def _guess_mime(path: str) -> str | None:
    ext = posixpath.splitext(path.lower())[1]
    if ext in _MIME:
        return _MIME[ext]
    try:
        return mimetypes.guess_type(path)[0]
    except Exception:
        return None


async def _artifact_bytes(account_id: str, project_id: str, path: str, limit: int) -> bytes | None:
    """从所选账号的 bridge 取一个施工文件，超过 limit 就放弃（返回 None）。"""
    try:
        client, response = await bridges.open_artifact(account_id, project_id, path)
    except Exception:
        return None
    buf = bytearray()
    try:
        async for chunk in response.aiter_bytes():
            buf += chunk
            if len(buf) > limit:
                return None
    finally:
        await response.aclose()
        await client.aclose()
    return bytes(buf)


_REF_RE = re.compile(r"""<(link|script|img|source)\b([^>]*?)\b(href|src)\s*=\s*["']([^"']+)["']([^>]*)>""", re.I)


def _local_ref(base: str, ref: str) -> str | None:
    ref = ref.split("#", 1)[0].split("?", 1)[0].strip()
    if not ref or re.match(r"^(?:[a-z][a-z0-9+.-]*:|//|/)", ref, re.I):
        return None
    out = posixpath.normpath(posixpath.join(posixpath.dirname(base), ref))
    return None if out.startswith("..") else out


@router.get("/api/workbench/projects/{project_id}/preview-html")
async def preview_html(project_id: str, account_id: str, path: str):
    """把设计稿 HTML 连同它引用的本地 CSS/JS/图片一起打包成一页，给前端放进沙盒 iframe（srcdoc，独立来源，碰不到用户的登录）。"""
    if not store.project(project_id):
        raise HTTPException(404, "project not found")
    raw = await _artifact_bytes(account_id, project_id, path, 3 * 1024 * 1024)
    if raw is None:
        raise HTTPException(404, "页面打不开或太大（>3MB）")
    html = raw.decode("utf-8", "replace")
    budget = [12 * 1024 * 1024]
    inlined, skipped = [], []
    cache: dict[str, bytes | None] = {}

    async def fetch(rel: str) -> bytes | None:
        if rel not in cache:
            data = await _artifact_bytes(account_id, project_id, rel, min(4 * 1024 * 1024, max(0, budget[0])))
            if data is not None:
                budget[0] -= len(data)
            cache[rel] = data
        return cache[rel]

    parts, last = [], 0
    for m in _REF_RE.finditer(html):
        tag, pre, attr, ref, post = m.group(1).lower(), m.group(2), m.group(3).lower(), m.group(4), m.group(5)
        rel = _local_ref(path, ref)
        rep = None
        if rel:
            data = await fetch(rel)
            if data is None:
                skipped.append(rel)
            elif tag == "link" and "stylesheet" in (pre + post).lower():
                rep = "<style>/* " + rel.replace("*/", "") + " */\n" + data.decode("utf-8", "replace") + "\n</style>"
            elif tag == "script" and attr == "src":
                body = data.decode("utf-8", "replace").replace("</script", "<\\/script")
                rep = "<script" + pre + post.rstrip("/") + ">" + body
                inlined.append(rel)
            else:
                mime = _guess_mime(rel) or "application/octet-stream"
                rep = m.group(0).replace(ref, f"data:{mime};base64," + base64.b64encode(data).decode(), 1)
            if rep and tag != "script":
                inlined.append(rel)
        if rep is not None:
            parts.append(html[last:m.start()])
            parts.append(rep)
            last = m.end()
            if tag == "script":  # 原来的 </script> 留着收尾
                pass
    parts.append(html[last:])
    return {"ok": True, "html": "".join(parts), "inlined": sorted(set(inlined)), "skipped": sorted(set(skipped))}


# ---------------------------------------------------------------- 一键部署（用户在工作台点，等于用户亲手跑 rn-workbench-test.sh）
DEPLOY_REPO = Path(os.environ.get("XW_WORKBENCH_REPO", SITE_DEPLOY_REPO))
DEPLOY_SCRIPT = DEPLOY_REPO / os.environ.get("XW_WORKBENCH_DEPLOY_SCRIPT", SITE_DEPLOY_SCRIPT)
DEPLOY_PATHS = [x for x in os.environ.get("XW_WORKBENCH_DEPLOY_PATHS", "").split(",") if x.strip()] or SITE_DEPLOY_PATHS
DEPLOY_UNIT = "xw-wb-deploy"
DEPLOY_CMD = os.environ.get("XW_WORKBENCH_DEPLOY_CMD", SITE_DEPLOY_CMD)


def _git(*args: str) -> str:
    r = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(DEPLOY_REPO), *args],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=15)
    return r.stdout.strip() if r.returncode == 0 else ""


DEPLOY_CRED = Path(os.environ.get("XW_WORKBENCH_GIT_CREDENTIALS", SITE_GIT_CREDENTIALS))
_SYNC = {"at": 0.0, "error": ""}


def _git_sync() -> str:
    """fetch + 只快进合并部署仓库；60 秒内不重复拉。返回错误说明（空 = 成功或不用拉）。"""
    if time.time() - _SYNC["at"] < 60:
        return _SYNC["error"]
    _SYNC["at"] = time.time()
    try:
        st = DEPLOY_REPO.stat()
    except OSError:
        _SYNC["error"] = "找不到部署仓库"
        return _SYNC["error"]
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    if not branch or branch == "HEAD":
        _SYNC["error"] = "部署仓库不在分支上，没有自动拉"
        return _SYNC["error"]
    pre: list[str] = []
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "GIT_TERMINAL_PROMPT": "0", "LANG": "C.UTF-8"}
    try:
        import pwd
        env["HOME"] = pwd.getpwuid(st.st_uid).pw_dir
    except Exception:
        env["HOME"] = "/nonexistent"
    if os.geteuid() == 0 and st.st_uid != 0:
        pre = ["setpriv", f"--reuid={st.st_uid}", f"--regid={st.st_gid}", "--clear-groups"]
    base = pre + ["git", "-c", "safe.directory=*", "-C", str(DEPLOY_REPO)]
    if DEPLOY_CRED.is_file():
        base += ["-c", f"credential.helper=store --file={DEPLOY_CRED}"]
    try:
        for args in (["fetch", "--quiet", "origin", branch], ["merge", "--ff-only", "--quiet", f"origin/{branch}"]):
            r = subprocess.run(base + args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=40)
            if r.returncode != 0:
                _SYNC["error"] = ("从 GitHub 拿新版失败：" if args[0] == "fetch" else "新版合不上（部署仓库里有本地改动？）：") + (r.stdout or "").strip()[-160:]
                return _SYNC["error"]
    except Exception as exc:
        _SYNC["error"] = f"从 GitHub 拿新版失败：{type(exc).__name__}"
        return _SYNC["error"]
    _SYNC["error"] = ""
    return ""


def _deploy_meta() -> dict[str, Any]:
    try:
        return json.loads((STATE_DIR / "deploy.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _deploy_state() -> dict[str, Any]:
    meta = _deploy_meta()
    cur = meta.get("current") or {}
    if cur.get("status") == "running":
        try:
            tail = (STATE_DIR / "deploy.log").read_text(encoding="utf-8", errors="replace")[-4000:]
        except OSError:
            tail = ""
        m = re.search(r"^EXIT=(\d+)$", tail, re.M)
        if m:
            cur["status"] = "ok" if m.group(1) == "0" else "failed"
            cur["finished_ms"] = _now_ms()
            if cur["status"] == "ok":
                meta["last_ok"] = cur.get("commit")
            meta["current"] = cur
            tmp = STATE_DIR / "deploy.json.tmp"
            tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8"); os.replace(tmp, STATE_DIR / "deploy.json")
    return meta


@router.get("/api/workbench/deploy")
async def deploy_status():
    meta = await asyncio.to_thread(_deploy_state)
    sync_error = ""
    if (meta.get("current") or {}).get("status") != "running":
        sync_error = await asyncio.to_thread(_git_sync)
    head = await asyncio.to_thread(_git, "rev-parse", "HEAD")
    last = meta.get("last_ok") or ""
    rng = f"{last}..HEAD" if last else "-15"
    log = await asyncio.to_thread(_git, "log", "--format=%h%x09%s", rng, "--", *DEPLOY_PATHS) if head else ""
    pending = [dict(zip(("id", "title"), x.split("\t", 1))) for x in log.splitlines() if "\t" in x][:40]
    tail = ""
    if (meta.get("current") or {}).get("status") in ("running", "failed"):
        try:
            tail = (STATE_DIR / "deploy.log").read_text(encoding="utf-8", errors="replace")[-2500:]
        except OSError:
            pass
    return {"ok": True, "head": head, "deployed": last, "pending": pending if head != last else [],
            "current": meta.get("current"), "log_tail": tail, "available": DEPLOY_SCRIPT.is_file(),
            "sync_error": sync_error}


@router.post("/api/workbench/deploy")
async def deploy_start(req: Request):
    """只部署用户在页面上看到的那一版（head 要对得上）；用 systemd-run 另起一个单元跑，重启 workbench-central 也不会把自己掐断。"""
    body = await req.json()
    head = await asyncio.to_thread(_git, "rev-parse", "HEAD")
    if not head or body.get("head") != head:
        raise HTTPException(409, "仓库刚又有新提交，请刷新后重新确认要部署的内容")
    meta = await asyncio.to_thread(_deploy_state)
    if (meta.get("current") or {}).get("status") == "running":
        raise HTTPException(409, "正在部署，等它做完")
    if not DEPLOY_SCRIPT.is_file():
        raise HTTPException(404, "找不到部署脚本")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "deploy.log").write_text(f"== 工作台点的部署  {time.strftime('%F %T')}  {head[:7]}\n", encoding="utf-8")
    meta["current"] = {"commit": head, "status": "running", "started_ms": _now_ms()}
    (STATE_DIR / "deploy.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    log = str(STATE_DIR / "deploy.log")
    if DEPLOY_CMD:   # 开源版：固定的部署服务自己往 deploy.log 里写、最后写 EXIT=
        import shlex
        cmd = shlex.split(DEPLOY_CMD)
    else:
        cmd = ["systemd-run", f"--unit={DEPLOY_UNIT}-{int(time.time())}", "--collect", "--quiet",
               "/bin/bash", "-c", f'bash "{DEPLOY_SCRIPT}" >> "{log}" 2>&1; echo "EXIT=$?" >> "{log}"']
    r = await asyncio.to_thread(subprocess.run, cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=20)
    if r.returncode != 0:
        meta["current"]["status"] = "failed"
        (STATE_DIR / "deploy.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        raise HTTPException(500, "启动部署失败：" + (r.stdout or "")[-200:])
    store.audit("deploy_started", action="deploy", status="running")
    return {"ok": True, "commit": head}


@router.post("/api/workbench/projects/{project_id}/update")
async def update_project(project_id: str, req: Request):
    try:
        row = store.update_project(project_id, await req.json())
    except KeyError:
        raise HTTPException(404, "project not found")
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))
    store.audit("project_updated", project_id=project_id, action="update")
    return {"ok": True, "project": row}


@router.post("/api/workbench/sessions/{session_id}/update")
async def update_session(session_id: str, req: Request):
    try:
        row = store.update_session(session_id, await req.json())
    except KeyError:
        raise HTTPException(404, "session not found")
    return {"ok": True, "session": row}


@router.post("/api/workbench/projects/{project_id}/notes")
async def save_project_notes(project_id: str, req: Request):
    body = await req.json()
    try:
        row = store.set_project_notes(project_id, str(body.get("notes") or ""), "用户")
    except KeyError:
        raise HTTPException(404, "project not found")
    store.audit("notes_saved", project_id=project_id, action="notes")
    return {"ok": True, "project": row}


@router.post("/api/workbench/projects/{project_id}/artifact/delete")
async def delete_artifact(project_id: str, req: Request):
    body = await req.json()
    account_id = str(body.get("account_id") or "")
    path = str(body.get("path") or "")
    if account_id not in ROUTABLE_ACCOUNT_IDS or not path:
        raise HTTPException(400, "account_id and path required")
    if not store.project(project_id):
        raise HTTPException(404, "project not found")
    try:
        await bridges.delete_artifact(account_id, project_id, path)
    except FileNotFoundError:
        raise HTTPException(404, "file not found")
    except PermissionError:
        raise HTTPException(409, "account is not connected")
    except Exception as exc:
        raise HTTPException(502, f"删除失败：{type(exc).__name__}")
    store.audit("artifact_deleted", project_id=project_id, account_id=account_id, action="delete")
    return {"ok": True}


@router.post("/api/workbench/sessions/{session_id}/codex")
async def mention_codex(session_id: str, req: Request):
    """用户在窗口里直接 @Codex：用户亲手发的，不用再批准，直接排给 Codex；带上窗口最近几句当背景。"""
    session = store.session(session_id)
    if not session:
        raise HTTPException(404, "session not found")
    body = await req.json()
    text = str(body.get("text") or "").strip()
    if not text or len(text) > 12000:
        raise HTTPException(400, "说点什么（12000 字以内）")
    project = store.project(str(session.get("project_id"))) or {}
    recent = []
    for m in store.messages(session_id)[-6:]:
        who = "用户" if m.get("role") == "user" and not m.get("handoff_from") else (
            _member_name(str(m.get("account_id"))))
        recent.append(f"- {who}：{str(m.get('text') or '')[:600]}")
    task = re.sub(r"^@\S+\s*", "", text) or text
    objective = (f"【用户在工作台窗口里直接 @ 你】\n{task}\n\n"
                 f"（窗口「{session.get('title')}」，项目「{project.get('name', '')}」。最近几句，帮你接上下文：\n" + "\n".join(recent) +
                 "\n规矩：删除、改 Caddy、动 systemd/防火墙前先只出方案、回报等用户再批准；需要 root 的写成 <root_request>；令牌和私密路径不要写进回报；回报简短，用户只看结论。）")
    if not CODEX_IDS:
        raise HTTPException(404, "这个工作台没有配 Codex")
    row = store.append_message(session_id, "user", text, account_id=str(session.get("selected_account") or ACCOUNT_ORDER[0]),
                               extra={"handoff": {"to": sorted(CODEX_IDS)[0], "from": "her", "task": task[:8000], "status": "pending"}})
    job = store.queue_codex_handoff(session_id, row["id"], objective)
    msg = next((m for m in store.messages(session_id) if m.get("id") == row["id"]), row)
    return {"ok": True, "message": msg, "job_id": job["id"],
            "note": "已交给 Codex" + ("，他在线，马上会领" if _codex_ready() else "，他现在不在线，上线后会领")}


@router.post("/api/workbench/sessions/{session_id}/messages")
async def send_message(session_id: str, req: Request):
    """只做最快的检查，立刻存下用户的话并返回任务号；其余（账号检查、摘要、传文件、干活）都在后台任务里。"""
    session = store.session(session_id)
    if not session:
        raise HTTPException(404, "session not found")
    body = await req.json()
    account_id = str(body.get("account_id") or session.get("selected_account") or "")
    if account_id not in ROUTABLE_ACCOUNT_IDS:
        raise HTTPException(400, "unknown account")
    text = str(body.get("text") or "").strip()
    file_ids = [str(x) for x in (body.get("file_ids") or [])][:20]
    if not text or len(text) > MAX_TEXT_CHARS:
        raise HTTPException(400, "message text required or too long")
    project = store.project(str(session.get("project_id")))
    if not project:
        raise HTTPException(404, "project not found")
    if tasks.running_for(session_id):
        raise HTTPException(409, "这个窗口还有一条在做，等它做完或者先停掉")

    return _start_task(session_id, account_id, text, body, project, file_ids)


def _start_task(session_id: str, account_id: str, text: str, body: dict[str, Any], project: dict[str, Any],
                file_ids: list[str], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    before = store.messages(session_id)
    user_row = store.append_message(session_id, "user", text, account_id=account_id, files=file_ids)
    if extra:
        user_row.update(extra)
    task = tasks.create(session_id)
    bg = asyncio.create_task(_run_task(task, session_id, account_id, {**body, "text": text}, project, before, file_ids))
    task["bg"] = bg
    _BG.add(bg)
    bg.add_done_callback(_BG.discard)
    return {"ok": True, "task_id": task["id"], "message": user_row}


@router.post("/api/workbench/sessions/{session_id}/handoffs/{message_id}")
async def decide_handoff(session_id: str, message_id: str, req: Request):
    """用户对交接卡片点「批准」或「不行」。批准 = 把任务作为一条新消息发给目标号，在同一窗口里跑。"""
    body = await req.json()
    decision = str(body.get("decision") or "")
    session = store.session(session_id)
    if not session:
        raise HTTPException(404, "session not found")
    msg = next((m for m in store.messages(session_id) if m.get("id") == message_id), None)
    ho = (msg or {}).get("handoff")
    if not isinstance(ho, dict):
        raise HTTPException(404, "handoff not found")
    if ho.get("status") != "pending":
        raise HTTPException(409, "这张卡片已经处理过了")
    if decision == "reject":
        store.update_handoff(session_id, message_id, "rejected")
        return {"ok": True, "status": "rejected"}
    if decision != "approve":
        raise HTTPException(400, "decision must be approve or reject")
    to = ho.get("to")
    if to in CODEX_IDS:
        frm = ACCOUNT_DEFAULTS.get(str(ho.get("from")), {}).get("name", "号")
        project = store.project(str(session.get("project_id"))) or {}
        objective = (f"【{frm}转来的任务 · 用户已在工作台批准】\n{ho.get('task')}\n\n"
                     f"（来自工作台窗口「{session.get('title')}」，项目「{project.get('name', '')}」。"
                     f"规矩：删除、改 Caddy、动 systemd/防火墙前先只出方案、回报等用户再批准；令牌和私密路径不要写进回报。）")
        job = store.queue_codex_handoff(session_id, message_id, objective)
        return {"ok": True, "status": "codex_queued", "job_id": job["id"],
                "message": "已交给 Codex" + ("，他在线，马上会领" if _codex_ready() else "，他现在不在线，上线后会领")}
    if to not in ROUTABLE_ACCOUNT_IDS:
        raise HTTPException(400, "unknown target")
    if to not in await _connected_ids():
        raise HTTPException(409, f"「{ACCOUNT_DEFAULTS[to]['name']}」现在没接上，批准不了")
    if tasks.running_for(session_id):
        raise HTTPException(409, "这个窗口还有一条在做，等它做完再批准")
    project = store.project(str(session.get("project_id")))
    if not project:
        raise HTTPException(404, "project not found")
    store.update_handoff(session_id, message_id, "approved")
    frm = ACCOUNT_DEFAULTS.get(str(ho.get("from")), {}).get("name", "另一个号")
    text = f"【{frm}转来的任务 · 用户已批准】\n{ho.get('task')}"
    store.audit("handoff_approved", session_id=session_id, account_id=to, action="handoff")
    return _start_task(session_id, to, text, {"model": body.get("model"), "effort": body.get("effort"),
                                              "profile_id": body.get("profile_id")}, project, [],
                       extra={"handoff_from": ho.get("from")})


async def _run_task(task: dict[str, Any], session_id: str, account_id: str, body: dict[str, Any],
                    project: dict[str, Any], before: list[dict[str, Any]], file_ids: list[str]) -> None:
    started_ms = _now_ms()
    health: dict[str, Any] = {}
    full: list[str] = []
    usage: dict[str, Any] = {}
    steps: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    think: list[str] = []
    carry: list[str] = []

    def fold_process() -> None:
        # 工具调用之前说的话、思考，都算「过程」：折叠进步骤区，正文只留最后一次工具之后的回复
        if think and "".join(think).strip():
            steps.append({"id": f"think-{len(steps)}", "kind": "thinking", "text": "".join(think).strip()[:20000]})
        think.clear()
        if full and "".join(full).strip():
            note = "".join(full).strip()[:20000]
            steps.append({"id": f"note-{len(steps)}", "kind": "note", "text": note})
            carry.extend(_IMG_MD_RE.findall(note))   # 过程里给用户看的图：最后带到回复里，别跟着过程折起来
        full.clear()

    async def status(text: str) -> None:
        await tasks.push(task, {"type": "status", "text": text})

    try:
        await status("检查账号…")
        try:
            health = await bridges.health(account_id, fresh=True)
        except Exception as exc:
            raise RuntimeError(f"所选账号现在连不上（{type(exc).__name__}），没有自动换号") from exc
        session = store.session(session_id) or {}
        cursor = int((session.get("sync_cursors") or {}).get(account_id, 0))
        native_id = str((session.get("native_sessions") or {}).get(account_id) or "")
        wm = int((session.get("watermarks") or {}).get(account_id, 0))
        waterline = ACCOUNT_DEFAULTS[account_id]["waterline"]
        # 用户定（12-03）：工作台用原生 compact，不自动摘要。auto=True 时才按水位提前整理（TG 的摘要另算，不受影响）
        if waterline.get("auto") and native_id and wm >= waterline["high"]:
            await status("上下文快满了，整理上下文中…")
            summary_payload = {
                "session_id": session_id, "project": project,
                "existing_summary": session.get("summary") or "", "messages": before[-80:],
                "reason": "flood" if wm >= waterline["flood"] else ("urgent" if wm >= waterline["urgent"] else "high"),
            }
            try:
                summary = await bridges.summarize(account_id, summary_payload)
            except Exception:
                summary = ""
            if summary:
                native_id = str(uuid.uuid4())
                store.checkpoint(session_id, account_id, summary, native_id)
                session = store.session(session_id) or session
                cursor = len(before)
            elif wm >= waterline["flood"]:
                raise RuntimeError("交接摘要失败，已在洪水位暂停，避免原生压缩抢跑")

        handoff = _handoff_text(session, before, cursor)
        if not native_id:
            native_id = str(uuid.uuid4())
            handoff = _handoff_text(session, before, 0)
            store.set_native_session(session_id, account_id, native_id, len(before))

        store.audit("task_accepted", task_id=task["id"], session_id=session_id,
                    project_id=project["id"], account_id=account_id,
                    bridge_id=health.get("bridge_id"), status="accepted")
        known_files = []
        for fid in file_ids:
            found = store.file(fid)
            if found and found[0].get("project_id") == project["id"]:
                known_files.append({"id": fid, "name": found[0]["name"], "path": str(found[1])})
        if known_files:
            await status(f"把 {len(known_files)} 个文件交给他…")
        try:
            remote_files = await bridges.stage_files(account_id, project["id"], known_files)
        except Exception as exc:
            raise RuntimeError(f"文件同步到所选账号失败（{type(exc).__name__}）") from exc
        payload = {
            "account_id": account_id, "bridge_id": health.get("bridge_id"),
            "session_id": native_id, "workbench_session_id": session_id,
            "project": project, "model": body.get("model") or session.get("model"),
            "effort": body.get("effort") or session.get("effort"),
            "profile": _agent_profile(account_id, store.profile_prompt(str(body.get("profile_id") or session.get("profile_id") or "work")),
                                      store.project(project["id"]) or project),
            "text": body.get("text"), "handoff": handoff, "files": remote_files,
        }
        await status("准备项目、开始工作…")
        async for line in bridges.stream_message(account_id, payload):
            try:
                ev = json.loads(line[5:].strip() if line.startswith("data:") else line)
            except Exception:
                continue
            if ev.get("account_id") and ev.get("account_id") != account_id:
                raise RuntimeError("bridge response account mismatch")
            if ev.get("bridge_id") and ev.get("bridge_id") != health.get("bridge_id"):
                raise RuntimeError("bridge response identity mismatch")
            kind = ev.get("type")
            if kind == "text":
                if think:
                    if "".join(think).strip():
                        steps.append({"id": f"think-{len(steps)}", "kind": "thinking", "text": "".join(think).strip()[:20000]})
                    think.clear()
                full.append(str(ev.get("text") or ""))
            elif kind == "thinking":
                think.append(str(ev.get("text") or ""))
            elif kind == "usage" and isinstance(ev.get("usage"), dict):
                usage.update(ev["usage"])
            elif kind == "error":
                raise RuntimeError(str(ev.get("text") or "bridge execution failed") +
                                   (f"：{ev.get('detail')}" if ev.get("detail") else ""))
            elif kind == "notes_file":
                try:
                    store.set_project_notes(project["id"], str(ev.get("notes") or ""), ACCOUNT_DEFAULTS[account_id]["name"])
                    await tasks.push(task, {"type": "notes_updated", "by": ACCOUNT_DEFAULTS[account_id]["name"]})
                except KeyError:
                    pass
                continue
            elif kind in ("tool_use", "tool_input", "tool_result"):
                sid = str(ev.get("id") or f"step-{len(steps)}")
                step = by_id.get(sid)
                if step is None:
                    fold_process()
                    step = {"id": sid, "tool": str(ev.get("tool") or ""), "input": "", "output": "", "is_error": False}
                    by_id[sid] = step
                    steps.append(step)
                if ev.get("tool"):
                    step["tool"] = str(ev["tool"])
                if kind == "tool_input":
                    step["input"] = str(ev.get("input") or "")
                elif kind == "tool_result":
                    step["output"] = str(ev.get("output") or "")
                    step["is_error"] = bool(ev.get("is_error"))
            for k in ("account_id", "bridge_id"):
                ev.pop(k, None)
            await tasks.push(task, ev)
        answer = "".join(full).strip()
        if not answer:  # 最后一次工具之后没再说话：把最后一段话当回复
            last = next((i for i in range(len(steps) - 1, -1, -1) if steps[i].get("kind") == "note"), None)
            if last is not None:
                answer = steps.pop(last)["text"]
        missing = [x for x in dict.fromkeys(carry) if x not in answer]
        if missing:
            answer = (answer + "\n\n" + "\n".join(missing)).strip()
        # 号在回复末尾附了 <project_notes_update>…</project_notes_update>：存成新的项目须知，回复里只留一句提示
        m = _NOTES_RE.search(answer)
        if m and m.group(1).strip():
            try:
                store.set_project_notes(project["id"], m.group(1), ACCOUNT_DEFAULTS[account_id]["name"])
                answer = (_NOTES_RE.sub("", answer).strip() + "\n\n（已更新项目须知）").strip()
                await tasks.push(task, {"type": "notes_updated", "by": ACCOUNT_DEFAULTS[account_id]["name"]})
            except KeyError:
                pass
        ho_card = None
        hm = _HANDOFF_RE.search(answer)
        if hm and hm.group(2).strip():
            to = HANDOFF_TARGETS.get(hm.group(1).strip(), HANDOFF_TARGETS.get(hm.group(1).strip().lower()))
            if to and to != account_id:
                ho_card = {"to": to, "from": account_id, "task": hm.group(2).strip()[:8000], "status": "pending"}
            answer = _HANDOFF_RE.sub("", answer).strip()
        # 号自己要 root：<root_request host="rn|vultr"> → 红卡片；号A默认 RN、号B默认 Vultr
        root_card = None
        rq = _ROOT_RE.search(answer)
        if rq:
            root_card = _root_card(rq, str(ACCOUNT_DEFAULTS[account_id].get("host") or next(iter(HOSTS))))
            answer = _ROOT_RE.sub("（命令见下方「需要 root 执行」卡片）", answer, count=1).strip()
        elif "<root_request" in answer:
            answer += "\n\n（root 命令不完整——结尾被截掉了，没有生成卡片）"
        if not answer and not steps and not ho_card:
            raise RuntimeError("bridge returned no assistant response")
        extra = {}
        if ho_card:
            extra["handoff"] = ho_card
        if root_card:
            extra["root_request"] = root_card
        row = store.append_message(session_id, "assistant", answer or ("（提议交接，见下方卡片）" if ho_card else "（这一轮只做了操作，没有文字回复）"),
                                   account_id=account_id, usage=usage, steps=steps, extra=extra or None)
        store.set_sync_cursor(session_id, account_id, len(store.messages(session_id)))
        await tasks.push(task, {"type": "saved", "message": row})
        store.audit("task_finished", task_id=task["id"], session_id=session_id,
                    project_id=project["id"], account_id=account_id,
                    bridge_id=health.get("bridge_id"), status="ok",
                    duration_ms=_now_ms() - started_ms)
        await tasks.finish(task, "ok")
    except asyncio.CancelledError:
        # 用户点了暂停：断开 bridge（bridge 那边会结束 claude 进程），已做的部分存下来
        fold_process()
        try:
            row = store.append_message(session_id, "assistant", "（你点了暂停，这一轮停在这里）",
                                       account_id=account_id, usage=usage, steps=steps)
            await tasks.push(task, {"type": "saved", "message": row})
        except Exception:
            pass
        store.audit("task_finished", task_id=task["id"], session_id=session_id,
                    project_id=project["id"], account_id=account_id,
                    bridge_id=health.get("bridge_id"), status="stopped",
                    duration_ms=_now_ms() - started_ms)
        await tasks.push(task, {"type": "stopped", "text": "已暂停"})
        await tasks.finish(task, "stopped")
    except Exception as exc:
        # 做了一半也存下来，不让已经做的步骤和文字丢掉
        partial = "".join(full).strip()
        if partial or steps:
            try:
                row = store.append_message(session_id, "assistant", (partial + "\n\n" if partial else "") + "（中途中断）",
                                           account_id=account_id, usage=usage, steps=steps)
                await tasks.push(task, {"type": "saved", "message": row})
            except Exception:
                pass
        store.audit("task_finished", task_id=task["id"], session_id=session_id,
                    project_id=project["id"], account_id=account_id,
                    bridge_id=health.get("bridge_id"), status="error",
                    error_code=type(exc).__name__, duration_ms=_now_ms() - started_ms)
        await tasks.push(task, {"type": "error", "text": str(exc)[:300] or "工作 bridge 中断，未自动切换账号",
                                "code": type(exc).__name__})
        await tasks.finish(task, "error")


@router.post("/api/workbench/tasks/{task_id}/cancel")
async def cancel_task(task_id: str):
    task = tasks.tasks.get(task_id)
    if not task:
        raise HTTPException(404, "task not found")
    bg = task.get("bg")
    if task["done"] or bg is None or bg.done():
        return {"ok": True, "status": task.get("status")}
    bg.cancel()
    for _ in range(100):  # 最多等 5 秒，让半截存好
        if task["done"]:
            break
        await asyncio.sleep(0.05)
    return {"ok": True, "status": task.get("status")}


@router.get("/api/workbench/tasks/{task_id}/events")
async def task_events(task_id: str, request: Request, after: int = 0):
    """页面订阅任务进度。断了再连，带上 after=最后收到的序号，就从那里接着发。"""
    task = tasks.tasks.get(task_id)
    if not task:
        raise HTTPException(404, "task not found（可能已结束超过 30 分钟，刷新窗口看保存下来的结果）")

    async def gen():
        pos = max(0, int(after))
        while True:
            async with task["cond"]:
                if pos >= len(task["events"]) and not task["done"]:
                    try:
                        await asyncio.wait_for(task["cond"].wait(), timeout=15)
                    except asyncio.TimeoutError:
                        pass
                batch = task["events"][pos:]
                done = task["done"]
            for ev in batch:
                pos = ev["seq"]
                yield f"id: {ev['seq']}\ndata: " + json.dumps(ev, ensure_ascii=False) + "\n\n"
            if done and pos >= len(task["events"]):
                yield "data: " + json.dumps({"type": "done", "status": task["status"]}) + "\n\n"
                return
            if not batch:
                yield ": keepalive\n\n"  # 让手机和代理知道线还活着
            if await request.is_disconnected():
                return

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.post("/api/workbench/sessions/{session_id}/archive")
async def archive_session(session_id: str, req: Request):
    body = await req.json() if (req.headers.get("content-length") or "0") != "0" else {}
    if tasks.running_for(session_id):
        raise HTTPException(409, "这个窗口还在做事，做完再收起来")
    try:
        return {"ok": True, "session": store.set_archived("session", session_id, body.get("archived", True))}
    except KeyError:
        raise HTTPException(404, "session not found")


@router.post("/api/workbench/projects/{project_id}/archive")
async def archive_project(project_id: str, req: Request):
    body = await req.json() if (req.headers.get("content-length") or "0") != "0" else {}
    try:
        return {"ok": True, "project": store.set_archived("project", project_id, body.get("archived", True))}
    except KeyError:
        raise HTTPException(404, "project not found")
