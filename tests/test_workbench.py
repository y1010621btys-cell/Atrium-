"""工作台中控「后台任务 + 断点续看」的离线测试。不需要装 FastAPI/httpx：用最小的假模块顶替。

跑法（仓库根目录）：python3 -I vps/workbench/tests/test_taskhub.py
测什么：
  1 发消息立刻返回任务号，用户的话已经存下；
  2 页面中途断开（只读前几个事件就走），任务照跑完、回复和工具步骤都存下；
  3 带 after=序号 重连，只补发后面的事件，最后有 done；
  4 同一窗口还在跑时再发 → 409；
  5 bridge 中途报错 → 已做的部分存为「（中途中断）」，事件里有 error；
  6 归档窗口 / 项目。
"""
import asyncio
import json
import os
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIVE = HERE.parent / "server"


# ---------------------------------------------------------------- 假 fastapi / httpx
class HTTPException(Exception):
    def __init__(self, status_code, detail=""):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


class APIRouter:
    def __init__(self):
        self.routes = {}

    def _reg(self, method, path, **_):
        def deco(fn):
            self.routes[(method, path)] = fn
            return fn
        return deco

    def get(self, path, **kw): return self._reg("GET", path, **kw)
    def post(self, path, **kw): return self._reg("POST", path, **kw)


class StreamingResponse:
    def __init__(self, body, media_type=None, headers=None):
        self.body, self.media_type, self.headers = body, media_type, headers or {}


class FakeRequest:
    def __init__(self, body=None):
        self._body = body or {}
        self.headers = {"content-length": str(len(json.dumps(self._body))) if body is not None else "0"}
        self.disconnected = False

    async def json(self):
        return self._body

    async def is_disconnected(self):
        return self.disconnected


fastapi = types.ModuleType("fastapi")
fastapi.APIRouter, fastapi.HTTPException, fastapi.Request = APIRouter, HTTPException, FakeRequest
fastapi.UploadFile = object
responses = types.ModuleType("fastapi.responses")
class Response:
    def __init__(self, content=b"", status_code=200, headers=None, media_type=None):
        self.body, self.status_code, self.headers = content, status_code, headers or {}


class HTMLResponse(Response):
    pass


responses.StreamingResponse, responses.FileResponse = StreamingResponse, object
responses.Response, responses.HTMLResponse = Response, HTMLResponse
httpx = types.ModuleType("httpx")
httpx.Timeout = lambda *a, **k: None
httpx.AsyncClient = object
sys.modules.update({"fastapi": fastapi, "fastapi.responses": responses, "httpx": httpx})


# 开源版：测试按「两个号 + Codex」的成员表跑（跟默认的单号不同），预览槽用 example.com
import json as _json, tempfile as _tf
_mdir = _tf.mkdtemp(prefix="wbmembers-")
_mpath = os.path.join(_mdir, "members.json")
with open(_mpath, "w", encoding="utf-8") as _f:
    _json.dump({"hosts": {"rn": "RN", "vultr": "Vultr"}, "members": [
        {"id": "new", "kind": "claude", "name": "号A", "host": "rn", "home": "Max · RN", "aliases": ["max"], "context_limit": 1000000},
        {"id": "current", "kind": "claude", "name": "号B", "host": "vultr", "home": "Pro · Vultr", "aliases": ["pro"], "context_limit": 200000},
        {"id": "codex", "kind": "codex", "name": "Codex", "host": "vultr"}]}, _f, ensure_ascii=False)
os.environ.setdefault("XW_WORKBENCH_MEMBERS", _mpath)
os.environ.setdefault("XW_WORKBENCH_DEV_URL", "https://dev{n}.example.com/")
os.environ.setdefault("XW_WORKBENCH_OWNER", "用户")
state = tempfile.mkdtemp(prefix="wbtest-")
os.environ["XW_WORKBENCH_STATE_DIR"] = state
sys.path.insert(0, str(LIVE))
import workbenchmod as wb  # noqa: E402


# ---------------------------------------------------------------- 假 bridge
class FakeBridges:
    def __init__(self, script):
        self.script = script  # list of events, or Exception to raise at that point

    async def health(self, account_id, fresh=False):
        return {"bridge_id": "b1", "account_id": account_id}

    async def stage_files(self, *a):
        return []

    async def summarize(self, *a):
        return ""

    async def public_accounts(self):
        return [{"id": "new", "status": "connected"}, {"id": "current", "status": "connected"}]

    async def delete_artifact(self, account_id, project_id, path):
        if path != "BF梗概.md":
            raise FileNotFoundError(path)
        self.deleted = (account_id, project_id, path)

    async def stream_message(self, account_id, payload):
        self.last_payload = (account_id, payload)
        for ev in self.script:
            await asyncio.sleep(0.01)
            if isinstance(ev, Exception):
                raise ev
            yield json.dumps({"account_id": account_id, "bridge_id": "b1", **ev})


OK_SCRIPT = [
    {"type": "text", "text": "好的，"},
    {"type": "tool_use", "id": "t1", "tool": "Bash"},
    {"type": "tool_input", "id": "t1", "tool": "Bash", "input": "{\"command\": \"ls\"}"},
    {"type": "tool_result", "id": "t1", "output": "a.txt\nb.txt", "is_error": False},
    {"type": "text", "text": "目录里有两个文件。"},
    {"type": "usage", "usage": {"input_tokens": 1234}},
]


async def read_events(task_id, after=0, limit=None):
    req = FakeRequest()
    resp = await wb.task_events(task_id, req, after=after)
    out = []
    async for chunk in resp.body:
        for line in chunk.splitlines():
            if line.startswith("data: "):
                out.append(json.loads(line[6:]))
        if limit and len(out) >= limit:
            req.disconnected = True  # 模拟手机切后台：页面走了
            break
        if out and out[-1].get("type") == "done":
            break
    return out


async def wait_done(task_id):
    for _ in range(300):
        if wb.tasks.tasks[task_id]["done"]:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("任务没结束")


async def main():
    proj = wb.store.create_project({"name": "测试"})
    sess = wb.store.create_session({"project_id": proj["id"], "account_id": "new"}, {"new"})
    sid = sess["id"]

    # 1 立刻返回
    wb.bridges = FakeBridges(OK_SCRIPT)
    r = await wb.send_message(sid, FakeRequest({"account_id": "new", "text": "列一下目录"}))
    tid = r["task_id"]
    assert r["message"]["role"] == "user" and wb.store.messages(sid)[-1]["text"] == "列一下目录", "用户的话应立刻存下"

    # 4 还在跑时再发 → 409
    try:
        await wb.send_message(sid, FakeRequest({"account_id": "new", "text": "再来"}))
        raise AssertionError("应该 409")
    except HTTPException as e:
        assert e.status_code == 409

    # 2 只看两条就断开
    first = await read_events(tid, limit=2)
    assert len(first) >= 2
    await wait_done(tid)
    msgs = wb.store.messages(sid)
    ans = msgs[-1]
    # 工具前说的「好的，」是过程，折进步骤区；正文只留最后的回复
    assert ans["role"] == "assistant" and ans["text"] == "目录里有两个文件。", ans
    assert ans["steps"][0] == {"id": "note-0", "kind": "note", "text": "好的，"}, ans["steps"]
    assert ans["steps"][1]["tool"] == "Bash" and "ls" in ans["steps"][1]["input"] and "a.txt" in ans["steps"][1]["output"]
    sess_now = wb.store.session(sid)
    assert sess_now["watermarks"]["new"] == 1234

    # 3 断点续看
    last_seq = max(e["seq"] for e in first if "seq" in e)
    rest = await read_events(tid, after=last_seq)
    assert rest[-1] == {"type": "done", "status": "ok"}, rest[-1]
    seqs = [e["seq"] for e in rest if "seq" in e]
    assert seqs and seqs[0] == last_seq + 1, seqs
    assert any(e["type"] == "saved" for e in rest)
    assert all("account_id" not in e and "bridge_id" not in e for e in rest)

    # get_session 不再显示正在跑
    g = await wb.get_session(sid)
    assert g["active_task"] is None

    # 5 中途报错：已做的部分存下
    wb.bridges = FakeBridges([{"type": "text", "text": "做到一半"}, RuntimeError("断了")])
    r = await wb.send_message(sid, FakeRequest({"account_id": "new", "text": "再做一件"}))
    await wait_done(r["task_id"])
    evs = await read_events(r["task_id"])
    assert any(e["type"] == "error" for e in evs) and evs[-1]["status"] == "error"
    assert wb.store.messages(sid)[-1]["text"].startswith("做到一半") and "中途中断" in wb.store.messages(sid)[-1]["text"]

    # 6 归档
    a = await wb.archive_session(sid, FakeRequest({"archived": True}))
    assert a["session"]["archived"] is True
    a = await wb.archive_project(proj["id"], FakeRequest({"archived": False}))
    assert a["project"]["archived"] is False

    # 7 删除文件：记录和文件本体都没了；再删 → 404
    d = wb.store.upload_root / proj["id"]; d.mkdir(parents=True, exist_ok=True)
    (d / "abc.txt").write_text("hi")
    row = wb.store.record_upload(proj["id"], "笔记.txt", "abc.txt", 2)
    r = await wb.delete_file(row["id"])
    assert r["ok"] and not (d / "abc.txt").exists() and not wb.store.file(row["id"])
    try:
        await wb.delete_file(row["id"]); raise AssertionError("应该 404")
    except HTTPException as e:
        assert e.status_code == 404

    # 8 删施工空间里的文件：转给所选账号 bridge；不存在 → 404；缺参数 → 400
    wb.bridges = FakeBridges([])
    r = await wb.delete_artifact(proj["id"], FakeRequest({"account_id": "new", "path": "BF梗概.md"}))
    assert r["ok"] and wb.bridges.deleted == ("new", proj["id"], "BF梗概.md")
    for body, code in (({"account_id": "new", "path": "没有.md"}, 404), ({"account_id": "new"}, 400)):
        try:
            await wb.delete_artifact(proj["id"], FakeRequest(body)); raise AssertionError("应该报错")
        except HTTPException as e:
            assert e.status_code == code, (body, e.status_code)

    # 9 项目须知：用户手动保存；号在回复末尾附更新块 → 自动存、回复里只留提示
    r = await wb.save_project_notes(proj["id"], FakeRequest({"notes": "雷点：不写动物"}))
    assert r["project"]["notes"] == "雷点：不写动物" and r["project"]["notes_by"] == "用户"
    sess2 = wb.store.create_session({"project_id": proj["id"], "account_id": "new"}, {"new"})
    wb.bridges = FakeBridges([{"type": "text", "text": "好的，记住了。<project_notes_update>雷点：不写动物\n- 不写监控</project_notes_update>"}])
    r = await wb.send_message(sess2["id"], FakeRequest({"account_id": "new", "text": "以后也别写监控"}))
    await wait_done(r["task_id"])
    assert wb.store.project(proj["id"])["notes"] == "雷点：不写动物\n- 不写监控"
    assert wb.store.project(proj["id"])["notes_by"] == "号A"
    last = wb.store.messages(sess2["id"])[-1]["text"]
    assert "project_notes_update" not in last and last.endswith("（已更新项目须知）"), last
    evs = await read_events(r["task_id"])
    assert any(e["type"] == "notes_updated" for e in evs)

    # 10 协作：号A提议交给号B → 卡片待批准；号收到的 profile 里有身份、交接规则和须知
    sess3 = wb.store.create_session({"project_id": proj["id"], "account_id": "new"}, {"new"})
    wb.bridges = FakeBridges([{"type": "text", "text": "脚本写好了。<handoff to=\"号B\">在 Vultr 上跑 check 并回报输出</handoff>"}])
    r = await wb.send_message(sess3["id"], FakeRequest({"account_id": "new", "text": "写个脚本"}))
    await wait_done(r["task_id"])
    prof = wb.bridges.last_payload[1]["profile"]
    # 须知正文不进系统说明（说明逐字不变才吃得到缓存），只指向项目须知.md
    assert "「号A」" in prof and "<handoff" in prof and "项目须知.md" in prof and "不写监控" not in prof, prof[-300:]
    m = wb.store.messages(sess3["id"])[-1]
    assert m["text"] == "脚本写好了。" and m["handoff"] == {"to": "current", "from": "new", "task": "在 Vultr 上跑 check 并回报输出", "status": "pending"}
    # 批准 → 号B收到「号A转来的任务」，同一窗口跑
    wb.bridges = FakeBridges([{"type": "text", "text": "跑完了，输出正常。<handoff to=\"号A\">check 输出：全部 ok</handoff>"}])
    r = await wb.decide_handoff(sess3["id"], m["id"], FakeRequest({"decision": "approve"}))
    assert r["message"]["handoff_from"] == "new" and r["message"]["account_id"] == "current"
    await wait_done(r["task_id"])
    assert wb.bridges.last_payload[0] == "current" and "号A转来的任务" in wb.bridges.last_payload[1]["text"]
    assert "「号B」" in wb.bridges.last_payload[1]["profile"]
    msgs = wb.store.messages(sess3["id"])
    assert next(x for x in msgs if x["id"] == m["id"])["handoff"]["status"] == "approved"
    back = msgs[-1]
    assert back["account_id"] == "current" and back["handoff"]["to"] == "new"   # 号B把结果交回号A
    # 再点一次 → 409；不行 → rejected；交给 Codex → 先记下
    try:
        await wb.decide_handoff(sess3["id"], m["id"], FakeRequest({"decision": "approve"})); raise AssertionError("应该 409")
    except HTTPException as e:
        assert e.status_code == 409
    r = await wb.decide_handoff(sess3["id"], back["id"], FakeRequest({"decision": "reject"}))
    assert r["status"] == "rejected"
    wb.bridges = FakeBridges([{"type": "text", "text": "<handoff to=\"Codex\">root 重启 nginx</handoff>"}])
    r = await wb.send_message(sess3["id"], FakeRequest({"account_id": "new", "text": "重启一下"}))
    await wait_done(r["task_id"])
    cm = wb.store.messages(sess3["id"])[-1]
    assert cm["handoff"]["to"] == "codex" and cm["text"].startswith("（提议交接")
    r = await wb.decide_handoff(sess3["id"], cm["id"], FakeRequest({"decision": "approve"}))
    assert r["status"] == "codex_queued" and r["job_id"]
    # Codex 的 runner 来领活、交回结果 → 卡片状态跟着变，结果作为「Codex」的消息出现在同一窗口
    wb.CODEX_RUNNER_TOKEN = "runner-secret"
    def runner(body):
        q = FakeRequest(body); q.headers["authorization"] = "Bearer runner-secret"; return q
    assert (await wb.codex_runner(runner({"operation": "ping"}))) == {"ok": True, "queued": 1}   # ping 不领活
    got = await wb.codex_runner(runner({"operation": "claim"}))
    assert got["job"]["id"] == r["job_id"] and "号A转来的任务" in got["job"]["objective"] and "root 重启 nginx" in got["job"]["objective"]
    assert next(x for x in wb.store.messages(sess3["id"]) if x["id"] == cm["id"])["handoff"]["status"] == "codex_running"
    await wb.codex_runner(runner({"operation": "complete", "id": r["job_id"], "ok": True, "output": "方案：先 nginx -t 再 reload；等你批准"}))
    msgs = wb.store.messages(sess3["id"])
    assert next(x for x in msgs if x["id"] == cm["id"])["handoff"]["status"] == "codex_done"
    assert msgs[-1]["account_id"] == "codex" and msgs[-1]["text"].startswith("方案：先 nginx -t")
    assert (await wb.codex_runner(runner({"operation": "claim"})))["job"] is None
    try:
        q = FakeRequest({"operation": "claim"}); q.headers["authorization"] = "Bearer wrong"
        await wb.codex_runner(q); raise AssertionError("应该 401")
    except HTTPException as e:
        assert e.status_code == 401

    # 11 设计稿预览：本地 CSS/JS/图片打包进一页；外链、跳出项目的不动；页面太大或打不开 → 404
    files = {"site/index.html": b'<html><head><link rel="stylesheet" href="style.css"><script src="js/app.js"></script>'
                                b'<link rel="stylesheet" href="https://cdn.x/y.css"></head><body><img src="img/a.png"><img src="../../etc/passwd"></body></html>',
             "site/style.css": b"body{color:red}", "site/js/app.js": b"console.log('</script>')", "site/img/a.png": b"\x89PNG"}
    async def fake_bytes(account_id, project_id, path, limit):
        return files.get(path)
    real = wb._artifact_bytes; wb._artifact_bytes = fake_bytes
    r = await wb.preview_html(proj["id"], "new", "site/index.html")
    h = r["html"]
    assert "<style>/* site/style.css */" in h and "body{color:red}" in h and 'href="style.css"' not in h
    assert "console.log('<\\/script>')" in h and 'src="js/app.js"' not in h
    assert "data:image/png;base64," in h and "https://cdn.x/y.css" in h and "../../etc/passwd" in h
    assert r["inlined"] == ["site/img/a.png", "site/js/app.js", "site/style.css"], r["inlined"]
    try:
        await wb.preview_html(proj["id"], "new", "nope.html"); raise AssertionError("应该 404")
    except HTTPException as e:
        assert e.status_code == 404
    wb._artifact_bytes = real

    # 12 一键部署：列出没装的改动；只部署用户看到的那一版；部署中不能再点；做完记下版本
    import subprocess as sp
    repo = Path(tempfile.mkdtemp(prefix="wbrepo-"))
    def g(*a): sp.run(["git", "-C", str(repo), *a], check=True, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
    (repo / "vps/workbench/live").mkdir(parents=True); (repo / "vps/migration").mkdir(parents=True)
    (repo / "vps/migration/rn-workbench-test.sh").write_text("echo hi")
    (repo / "vps/workbench/live/a.txt").write_text("1"); g("add", "-A"); g("commit", "-qm", "第一版")
    first = sp.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    (repo / "vps/workbench/live/a.txt").write_text("2"); g("commit", "-qam", "改了输入框")
    (repo / "README").write_text("x"); g("add", "-A"); g("commit", "-qm", "不相关的改动")
    wb.DEPLOY_REPO, wb.DEPLOY_SCRIPT = repo, repo / "vps/migration/rn-workbench-test.sh"
    wb.DEPLOY_PATHS, wb.DEPLOY_CMD = ["vps/workbench/live", "vps/migration/rn-workbench-test.sh"], ""   # 测试固定用 systemd-run 那条路
    (wb.STATE_DIR / "deploy.json").write_text(json.dumps({"last_ok": first}))
    real_run = wb.subprocess.run
    def fake_run(cmd, *a, **k):
        if cmd[0] == "systemd-run":
            log = wb.STATE_DIR / "deploy.log"
            log.write_text(log.read_text() + "部署中…\n")
            class R: returncode = 0; stdout = ""
            return R()
        return real_run(cmd, *a, **k)
    wb.subprocess.run = fake_run
    st = await wb.deploy_status()
    assert [x["title"] for x in st["pending"]] == ["改了输入框"] and st["deployed"] == first, st["pending"]
    try:
        await wb.deploy_start(FakeRequest({"head": first})); raise AssertionError("旧版本应 409")
    except HTTPException as e:
        assert e.status_code == 409
    r = await wb.deploy_start(FakeRequest({"head": st["head"]}))
    assert r["ok"] and (await wb.deploy_status())["current"]["status"] == "running"
    try:
        await wb.deploy_start(FakeRequest({"head": st["head"]})); raise AssertionError("部署中应 409")
    except HTTPException as e:
        assert e.status_code == 409
    with open(wb.STATE_DIR / "deploy.log", "a") as f:
        f.write("EXIT=0\n")
    st2 = await wb.deploy_status()
    assert st2["current"]["status"] == "ok" and st2["deployed"] == st["head"] and st2["pending"] == []
    wb.subprocess.run = real_run

    # 13 root 审批：Codex 回报里带 <root_request> → 红卡片；sha 不对不执行；Codex 的令牌领不到 root 活；root 执行器领活、交回
    wb.bridges = FakeBridges([{"type": "text", "text": "<handoff to=\"Codex\">重启 nginx</handoff>"}])
    r = await wb.send_message(sess3["id"], FakeRequest({"account_id": "new", "text": "nginx 好像卡了"}))
    await wait_done(r["task_id"])
    hm = wb.store.messages(sess3["id"])[-1]
    r = await wb.decide_handoff(sess3["id"], hm["id"], FakeRequest({"decision": "approve"}))
    await wb.codex_runner(runner({"operation": "claim"}))
    script = "cp /etc/nginx/nginx.conf /root/nginx.conf.bak\nnginx -t && systemctl reload nginx"
    await wb.codex_runner(runner({"operation": "complete", "id": r["job_id"], "ok": True,
                                   "output": "查过了，配置没问题，需要 reload。\n<root_request>\n" + script + "\n</root_request>\n撤回：恢复备份再 reload"}))
    cm = wb.store.messages(sess3["id"])[-1]
    rr = cm["root_request"]
    assert cm["account_id"] == "codex" and rr["script"] == script and rr["status"] == "pending" and "<root_request>" not in cm["text"]
    import hashlib
    assert rr["sha256"] == hashlib.sha256(script.encode()).hexdigest()
    try:
        await wb.decide_root(sess3["id"], cm["id"], FakeRequest({"decision": "approve", "sha256": "0" * 64})); raise AssertionError("sha 不对应 409")
    except HTTPException as e:
        assert e.status_code == 409
    wb.ROOT_RUNNER_TOKEN = "root-secret-" + "x" * 30
    def rootq(body, tok=None):
        q = FakeRequest(body); q.headers["authorization"] = "Bearer " + (tok or wb.ROOT_RUNNER_TOKEN); return q
    try:
        await wb.root_runner(rootq({"operation": "claim"}, "runner-secret")); raise AssertionError("Codex 令牌应 401")
    except HTTPException as e:
        assert e.status_code == 401
    assert (await wb.root_runner(rootq({"operation": "claim"})))["job"] is None   # 没批准前领不到
    d = await wb.decide_root(sess3["id"], cm["id"], FakeRequest({"decision": "approve", "sha256": rr["sha256"]}))
    assert d["status"] == "queued"
    assert (await wb.root_runner(rootq({"operation": "ping"})))["queued"] == 1
    job = (await wb.root_runner(rootq({"operation": "claim"})))["job"]
    assert job["script"] == script and job["sha256"] == rr["sha256"]
    assert next(x for x in wb.store.messages(sess3["id"]) if x["id"] == cm["id"])["root_request"]["status"] == "running"
    await wb.root_runner(rootq({"operation": "complete", "id": job["id"], "ok": True, "exit_code": 0, "output": "nginx: configuration file test is successful\ntoken=abc"}))
    msgs = wb.store.messages(sess3["id"])
    assert next(x for x in msgs if x["id"] == cm["id"])["root_request"]["status"] == "done"
    assert msgs[-1]["account_id"] == "root" and "test is successful" in msgs[-1]["text"] and "token=abc" not in msgs[-1]["text"]
    try:
        await wb.decide_root(sess3["id"], cm["id"], FakeRequest({"decision": "approve", "sha256": rr["sha256"]})); raise AssertionError("重复批准应 409")
    except HTTPException as e:
        assert e.status_code == 409
    assert wb._root_danger("rm -rf /var/x\nsystemctl stop nginx") == ["删除文件", "停服务"]

    # 14 须知文件：bridge 报告号直接改了「项目须知.md」→ 中控保存，署名号A
    sess4 = wb.store.create_session({"project_id": proj["id"], "account_id": "new"}, {"new"})
    wb.bridges = FakeBridges([{"type": "text", "text": "记下了。"}, {"type": "notes_file", "notes": "雷点：不写动物\n- 不写监控\n- 不写撕合同"}])
    r = await wb.send_message(sess4["id"], FakeRequest({"account_id": "new", "text": "撕合同也不行"}))
    await wait_done(r["task_id"])
    pr = wb.store.project(proj["id"])
    assert pr["notes"].endswith("不写撕合同") and pr["notes_by"] == "号A"
    assert any(e["type"] == "notes_updated" for e in await read_events(r["task_id"]))
    assert wb.store.messages(sess4["id"])[-1]["text"] == "记下了。"

    # 15 过程折叠：思考 + 工具前的话进步骤区；最后一次工具后没说话 → 拿最后一段话当回复
    sess5 = wb.store.create_session({"project_id": proj["id"], "account_id": "new"}, {"new"})
    wb.bridges = FakeBridges([
        {"type": "thinking", "text": "先看看"}, {"type": "thinking", "text": "目录。"},
        {"type": "text", "text": "Checking the folder."},
        {"type": "tool_use", "id": "a1", "tool": "Bash"},
        {"type": "tool_result", "id": "a1", "output": "x", "is_error": False},
        {"type": "text", "text": "Now the second one."},
        {"type": "tool_use", "id": "a2", "tool": "Read"},
        {"type": "tool_result", "id": "a2", "output": "y", "is_error": False},
    ])
    r = await wb.send_message(sess5["id"], FakeRequest({"account_id": "new", "text": "看看"}))
    await wait_done(r["task_id"])
    m5 = wb.store.messages(sess5["id"])[-1]
    kinds = [x.get("kind") or x["tool"] for x in m5["steps"]]
    assert kinds == ["thinking", "note", "Bash", "Read"], kinds
    assert m5["steps"][0]["text"] == "先看看目录。" and m5["text"] == "Now the second one.", m5

    # 16 项目设置 / 窗口改名：id 不变，名字、仓库、分支能改；坏地址 400；不存在 404
    pid = proj["id"]
    r = await wb.update_project(pid, FakeRequest({"name": "  主站 搬家  ", "git_remote": "https://github.com/a/b.git", "branch": "dev"}))
    pr = wb.store.project(pid)
    assert r["project"]["id"] == pid and pr["name"] == "主站 搬家" and pr["kind"] == "git" and pr["branch"] == "dev", pr
    await wb.update_project(pid, FakeRequest({"git_remote": ""}))
    assert wb.store.project(pid)["kind"] == "files" and wb.store.project(pid)["name"] == "主站 搬家"
    for bad_id, bad_body, code in (("nope", {"name": "x"}, 404), (pid, {"git_remote": "https://evil.example/x"}, 400)):
        try:
            await wb.update_project(bad_id, FakeRequest(bad_body)); raise AssertionError("应该报错")
        except HTTPException as e:
            assert e.status_code == code, (bad_id, e.status_code)
    r = await wb.update_session(sess5["id"], FakeRequest({"title": "查连接器"}))
    assert wb.store.session(sess5["id"])["title"] == "查连接器" and len(wb.store.messages(sess5["id"])) == 2

    # 17 暂停：跑到一半点暂停 → 停下、已做的步骤存下、窗口能接着发
    sess6 = wb.store.create_session({"project_id": proj["id"], "account_id": "new"}, {"new"})
    wb.bridges = FakeBridges([{"type": "text", "text": "先看看。"}, {"type": "tool_use", "id": "z1", "tool": "Bash"}]
                             + [{"type": "status", "text": "…"}] * 400)
    r = await wb.send_message(sess6["id"], FakeRequest({"account_id": "new", "text": "发错了"}))
    await asyncio.sleep(0.1)
    c = await wb.cancel_task(r["task_id"])
    assert c["status"] == "stopped", c
    m6 = wb.store.messages(sess6["id"])
    assert m6[-1]["text"].startswith("（你点了暂停") and m6[-1]["steps"][0]["kind"] == "note", m6[-1]
    evs = await read_events(r["task_id"])
    assert any(e["type"] == "stopped" for e in evs) and evs[-1]["type"] == "done" and evs[-1]["status"] == "stopped", evs[-3:]
    assert wb.tasks.running_for(sess6["id"]) is None
    assert (await wb.cancel_task(r["task_id"]))["status"] == "stopped"  # 再点一次不报错
    try:
        await wb.cancel_task("task-nope"); raise AssertionError("应 404")
    except HTTPException as e:
        assert e.status_code == 404

    # 18 部署前自己去 GitHub 拿新版：远端有新提交 → 状态里直接看到
    origin = Path(tempfile.mkdtemp(prefix="wborigin-")) / "o.git"
    sp.run(["git", "clone", "-q", "--bare", str(repo), str(origin)], check=True)
    dep = Path(tempfile.mkdtemp(prefix="wbdep-")) / "r"
    sp.run(["git", "clone", "-q", str(origin), str(dep)], check=True)
    work = Path(tempfile.mkdtemp(prefix="wbwork-")) / "w"
    sp.run(["git", "clone", "-q", str(origin), str(work)], check=True)
    def gw(*a): sp.run(["git", "-C", str(work), "-c", "user.email=t@t", "-c", "user.name=t", *a], check=True, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    (work / "vps/workbench/live/a.txt").write_text("3"); gw("commit", "-qam", "加了暂停键"); gw("push", "-q", "origin", "HEAD")
    wb.DEPLOY_REPO, wb.DEPLOY_SCRIPT = dep, dep / "vps/migration/rn-workbench-test.sh"
    wb.DEPLOY_CRED = Path("/nonexistent-cred")
    (wb.STATE_DIR / "deploy.json").write_text(json.dumps({"last_ok": st["head"]}))
    wb._SYNC["at"] = 0
    st3 = await wb.deploy_status()
    assert st3["sync_error"] == "" and [x["title"] for x in st3["pending"]] == ["加了暂停键"], st3

    # 19 用户直接 @Codex：不用批准直接排队；带窗口最近几句；长 root 脚本整块成卡片；结尾被截掉的给提示
    sess7 = wb.store.create_session({"project_id": proj["id"], "account_id": "new"}, {"new"})
    r = await wb.mention_codex(sess7["id"], FakeRequest({"text": "@Codex 把刚才那张卡片拆短再交"}))
    assert r["message"]["handoff"]["status"] == "codex_queued" and r["message"]["handoff"]["from"] == "her"
    got = await wb.codex_runner(runner({"operation": "claim"}))
    assert got["job"]["id"] == r["job_id"] and "直接 @ 你" in got["job"]["objective"] and "把刚才那张卡片拆短再交" in got["job"]["objective"]
    long_script = "echo start\n" + "echo line\n" * 900 + "echo end"
    await wb.codex_runner(runner({"operation": "complete", "id": r["job_id"], "ok": True,
                                  "output": "说明。\n<root_request>\n" + long_script + "\n</root_request>"}))
    m7 = wb.store.messages(sess7["id"])[-1]
    assert m7["account_id"] == "codex" and m7["root_request"]["script"].endswith("echo end"), len(m7.get("root_request", {}).get("script", ""))
    r = await wb.mention_codex(sess7["id"], FakeRequest({"text": "@Codex 再来一次"}))
    await wb.codex_runner(runner({"operation": "claim"}))
    await wb.codex_runner(runner({"operation": "complete", "id": r["job_id"], "ok": True, "output": "说明。\n<root_request>\necho 被截断"}))
    m7 = wb.store.messages(sess7["id"])[-1]
    assert "root_request" not in m7 and "结尾被截掉" in m7["text"]

    # 20 RN 的 root 执行器：号A回复里的 <root_request host="rn"> → 红卡片（host=rn）；批准后只有 RN 的令牌领得到，Vultr 的领不到
    wb.ROOT_RUNNER_TOKEN_RN = "rn-root-secret-" + "y" * 30
    sess8 = wb.store.create_session({"project_id": proj["id"], "account_id": "new"}, {"new"})
    wb.bridges = FakeBridges([{"type": "text", "text": "查过了，要重启一下 caddy。<root_request host=\"rn\">\ncaddy validate --config /etc/caddy/Caddyfile && systemctl reload caddy\n</root_request>"}])
    r = await wb.send_message(sess8["id"], FakeRequest({"account_id": "new", "text": "帮我 reload caddy"}))
    await wait_done(r["task_id"])
    m8 = wb.store.messages(sess8["id"])[-1]
    assert m8["root_request"]["host"] == "rn" and "systemctl reload caddy" in m8["root_request"]["script"] and "<root_request" not in m8["text"], m8
    await wb.decide_root(sess8["id"], m8["id"], FakeRequest({"decision": "approve", "sha256": m8["root_request"]["sha256"]}))
    assert (await wb.root_runner(rootq({"operation": "claim"})))["job"] is None          # Vultr 的令牌领不到 RN 的活
    ping = await wb.root_runner(rootq({"operation": "ping"}, wb.ROOT_RUNNER_TOKEN_RN))
    assert ping["host"] == "rn" and ping["queued"] == 1
    job = (await wb.root_runner(rootq({"operation": "claim"}, wb.ROOT_RUNNER_TOKEN_RN)))["job"]
    assert job and "reload caddy" in job["script"]
    await wb.root_runner(rootq({"operation": "complete", "id": job["id"], "ok": True, "exit_code": 0, "output": "Valid configuration"}, wb.ROOT_RUNNER_TOKEN_RN))
    last = wb.store.messages(sess8["id"])[-1]
    assert last["account_id"] == "root" and last["text"].startswith("**RN root 执行完成**")
    # 号B（Pro，Vultr）不写 host 时默认 Vultr
    wb.bridges = FakeBridges([{"type": "text", "text": "<root_request>\nnginx -t\n</root_request>"}])
    r = await wb.send_message(sess8["id"], FakeRequest({"account_id": "current", "text": "看看 nginx"}))
    await wait_done(r["task_id"])
    assert wb.store.messages(sess8["id"])[-1]["root_request"]["host"] == "vultr"

    # 20a 动手前放的图被折进「过程」→ 自动带到最后的回复里（以前图只在过程里、还撑出屏幕）
    sess9 = wb.store.create_session({"project_id": proj["id"], "account_id": "new"}, {"new"})
    wb.bridges = FakeBridges([
        {"type": "text", "text": "先看图：\n![一](preview/a.png)\n![二](preview/b.png)\n然后我去查一下。"},
        {"type": "tool_use", "id": "g1", "tool": "Bash"}, {"type": "tool_result", "id": "g1", "output": "ok", "is_error": False},
        {"type": "text", "text": "查完了，没问题。"},
    ])
    r = await wb.send_message(sess9["id"], FakeRequest({"account_id": "new", "text": "发图"}))
    await wait_done(r["task_id"])
    m9 = wb.store.messages(sess9["id"])[-1]
    assert m9["text"].startswith("查完了") and "![一](preview/a.png)" in m9["text"] and "![二](preview/b.png)" in m9["text"], m9["text"]
    assert m9["steps"][0]["kind"] == "note" and "![一]" in m9["steps"][0]["text"]

    # 20b 纯中文项目名不再撞 id（以前「测试项目」→ id=project，跟老项目撞成 409）；自动 id 撞了自动换
    a = wb.store.create_project({"name": "测试项目"}); b = wb.store.create_project({"name": "测试项目"})
    c = wb.store.create_project({"name": "drift"}); c2 = wb.store.create_project({"name": "drift"})
    ids = {a["id"], b["id"], c["id"], c2["id"], proj["id"]}
    assert len(ids) == 5 and all(wb._ID_RE.fullmatch(i) for i in ids), ids
    try:
        wb.store.create_project({"name": "x", "id": c["id"]}); raise AssertionError("用户自己指定的 id 撞了应报错")
    except FileExistsError:
        pass
    p1 = wb.store.create_profile({"name": "工作"}); p2 = wb.store.create_profile({"name": "工作"})
    assert p1["id"] != p2["id"]

    # 21 成员表（开源用）：别人只有一个号、没有 Codex、都在本机 → 一切从成员表推出来
    import importlib.util
    mpath = Path(state) / "members-one.json"
    mpath.write_text(json.dumps({"hosts": {"local": "本机"},
                                 "members": [{"id": "main", "kind": "claude", "name": "主号", "host": "local", "home": "Max", "context_limit": 1000000}]}))
    os.environ["XW_WORKBENCH_MEMBERS"] = str(mpath)
    os.environ["XW_ROOT_RUNNER_TOKEN_LOCAL"] = "local-root-" + "z" * 30
    os.environ["XW_WORKBENCH_STATE_DIR"] = tempfile.mkdtemp(prefix="wbtest-one-")
    spec = importlib.util.spec_from_file_location("wb_one", str(LIVE / "workbenchmod.py"))
    one = importlib.util.module_from_spec(spec); spec.loader.exec_module(one)
    assert one.ROUTABLE_ACCOUNT_IDS == {"main"} and not one.CODEX_IDS and one.HOSTS == {"local": "本机"}
    prof1 = one._agent_profile("main", "", {"notes": ""})
    assert "只有你一个号" in prof1 and "<handoff" not in prof1 and 'host=\"local\"' in prof1 and "本机" in prof1, prof1
    assert one._root_tokens()["local"].startswith("local-root-")
    assert one.HANDOFF_TARGETS.get("主号") == "main"
    boot = one.store.bootstrap()
    assert [m["id"] for m in boot["members"]] == ["main"] and boot["hosts"] == {"local": "本机"}
    try:
        await one.mention_codex("x", FakeRequest({"text": "@Codex hi"})); raise AssertionError("没 Codex 应报错")
    except one.HTTPException as e:
        assert e.status_code == 404
    # 写坏的成员表不至于让中控起不来：退回默认
    mpath.write_text("{坏的"); spec2 = importlib.util.spec_from_file_location("wb_bad", str(LIVE / "workbenchmod.py"))
    bad = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(bad)
    assert bad.ROUTABLE_ACCOUNT_IDS == {"main"}
    os.environ.pop("XW_WORKBENCH_MEMBERS")

    # 开发预览槽：工作台里要票 → 带票打开种 cookie → 之后凭 cookie 放行；外人、错槽、过期、乱跳一律挡
    from urllib.parse import urlsplit, parse_qs
    class H:  # 只带请求头的假请求
        def __init__(self, **h): self.headers = {k.replace("_", "-"): v for k, v in h.items()}
    boot = await wb.bootstrap()
    assert boot["dev_slots"] == ["https://dev1.example.com/", "https://dev2.example.com/", "https://dev3.example.com/"]
    d = await wb.dev_ticket(FakeRequest({"url": "https://dev2.example.com/app/?x=1#top"}))
    tu = urlsplit(d["url"]); q = parse_qs(tu.query)
    assert tu.hostname == "dev2.example.com" and tu.path == "/__xw_dev_login" and q["next"] == ["/app/?x=1#top"]
    for bad in ("https://evil.com/", "https://dev9.example.com/", "javascript:alert(1)"):
        try:
            await wb.dev_ticket(FakeRequest({"url": bad})); raise AssertionError("不是预览槽也给票了：" + bad)
        except wb.HTTPException as e:
            assert e.status_code == 400
    host2 = "dev2.example.com"
    r = await wb.dev_auth(H(x_forwarded_host=host2, x_forwarded_uri="/__xw_dev_login?" + tu.query))
    assert r.status_code == 302 and r.headers["Location"] == "/app/?x=1#top"
    ck = r.headers["Set-Cookie"]; assert "HttpOnly" in ck and "Secure" in ck
    val = ck.split(";")[0]
    assert (await wb.dev_auth(H(x_forwarded_host=host2, x_forwarded_uri="/", cookie="a=b; " + val))).status_code == 200
    assert (await wb.dev_auth(H(x_forwarded_host=host2, x_forwarded_uri="/"))).status_code == 401           # 没 cookie
    assert (await wb.dev_auth(H(x_forwarded_host="dev1.example.com", x_forwarded_uri="/", cookie=val))).status_code == 401  # 别的槽的 cookie
    assert (await wb.dev_auth(H(x_forwarded_host="dev1.example.com", x_forwarded_uri="/__xw_dev_login?" + tu.query))).status_code == 401  # 别的槽的票
    assert (await wb.dev_auth(H(x_forwarded_host="other.example.org", x_forwarded_uri="/", cookie=val))).status_code == 403
    assert (await wb.dev_auth(H(x_forwarded_host=host2, x_forwarded_uri="/__xw_dev_login?t=1.abc"))).status_code == 401   # 假票/过期
    forged = val.split("=", 1)[1]; forged = forged[:-1] + ("0" if forged[-1] != "0" else "1")
    assert (await wb.dev_auth(H(x_forwarded_host=host2, x_forwarded_uri="/", cookie="xw_dev=" + forged))).status_code == 401
    tk = wb._dev_sign("t", 2, 60)
    for nxt, want in (("%2F%2Fevil.com", "/"), ("https%3A%2F%2Fevil.com", "/"), ("%2F%5Cevil.com", "/"), ("%2Fok", "/ok")):
        r = await wb.dev_auth(H(x_forwarded_host=host2, x_forwarded_uri=f"/__xw_dev_login?t={tk}&next={nxt}"))
        assert r.headers["Location"] == want, (nxt, r.headers["Location"])
    assert oct((Path(state) / "dev-preview.key").stat().st_mode & 0o777) == "0o600"

    # 查找聊天记录：只搜看得见的字（用户的话、号的话、过程小结；不搜思考），新→旧；范围：窗口 / 项目 / 全部；日历按用户的时区分天
    sp = wb.store.create_project({"name": "搜索测试"})
    sa = wb.store.create_session({"project_id": sp["id"], "account_id": "new"}, {"new"})
    sb = wb.store.create_session({"project_id": sp["id"], "account_id": "new"}, {"new"})
    m1 = wb.store.append_message(sa["id"], "user", "帮我查一下 Caddy 端口冲突", account_id="new")
    m2 = wb.store.append_message(sa["id"], "assistant", "好，" + "铺垫" * 30 + "端口 8792 被占了", account_id="new",
                                 steps=[{"kind": "thinking", "text": "思考里的秘密词 zebra"}, {"kind": "note", "text": "先看看 caddy 配置"}])
    m3 = wb.store.append_message(sb["id"], "assistant", "另一个窗口也提到 CADDY", account_id="current")
    r = await wb.search_history(q="caddy", scope="project", project_id=sp["id"])
    assert r["total"] == 3 and [h["mid"] for h in r["hits"]] == [m3["id"], m2["id"], m1["id"]]   # 新→旧，大小写不敏感
    assert r["hits"][1]["where"] == "过程" and r["hits"][1]["match"] == "caddy"
    assert (await wb.search_history(q="zebra", scope="all"))["total"] == 0                          # 思考不搜
    r = await wb.search_history(q="8792", scope="session", session_id=sa["id"])
    h = r["hits"][0]; assert r["total"] == 1 and h["cut"] and len(h["before"]) == 16 and h["sid"] == sa["id"] and h["pid"] == sp["id"]
    assert (await wb.search_history(q="8792", scope="session", session_id=sb["id"]))["total"] == 0
    assert (await wb.search_history(q="  ", scope="all"))["total"] == 0
    assert (await wb.search_history(q="a.c*(", scope="all"))["total"] == 0                          # 特殊字符当普通字
    d = (await wb.search_days(scope="project", project_id=sp["id"], tz=-480))["days"]
    assert sum(x["n"] for x in d.values()) == 3 and all(p["mid"] for x in d.values() for p in x["per"])

    # Profile：能看提示词、改（内置的也能改、能恢复默认）、删（自己写的删掉，用它的窗口改用别的；内置的藏起来，重启也不回来）
    boot = await wb.bootstrap()
    assert all("prompt" not in x and "preview" in x for x in boot["profiles"])
    assert (await wb.get_profile("work"))["profile"]["prompt"].startswith("专注完成工作")
    r = await wb.update_profile("work", FakeRequest({"name": "工作", "prompt": "只说结论"}))
    assert r["profile"]["name"] == "工作" and wb.store.profile_prompt("work") == "只说结论"
    r = await wb.update_profile("work", FakeRequest({"reset": True}))
    assert r["profile"]["name"] == "工作 · 清爽" and wb.store.profile_prompt("work").startswith("专注完成工作")
    mine = (await wb.create_profile(FakeRequest({"name": "写报告", "prompt": "用表格"})))["profile"]
    try:
        await wb.update_profile(mine["id"], FakeRequest({"reset": True})); raise AssertionError("自己写的不该能恢复默认")
    except wb.HTTPException as e:
        assert e.status_code == 400
    sx = wb.store.create_session({"project_id": sp["id"], "account_id": "new", "profile_id": mine["id"]}, {"new"})
    assert (await wb.delete_profile(mine["id"]))["ok"]
    assert wb.store.session(sx["id"])["profile_id"] != mine["id"]
    await wb.delete_profile("warm")
    assert "warm" not in [x["id"] for x in (await wb.bootstrap())["profiles"]]
    wb.store._write(wb.store._read())   # 读写一轮（会跑补默认）也不该把藏起来的内置补回来
    assert "warm" not in [x["id"] for x in (await wb.bootstrap())["profiles"]]
    try:
        await wb.get_profile("warm"); raise AssertionError("藏起来的不该还能取到")
    except wb.HTTPException as e:
        assert e.status_code == 404

    print("全部通过：立刻返回 / 断开照跑并保存步骤 / 断点续看 / 并发 409 / 中断存半截 / 归档 / 删文件 / 删施工文件 / 项目须知 / 协作交接 / Codex 领活交回 / 设计稿预览 / 一键部署 / root 审批 / 须知文件 / 过程折叠 / 项目设置与窗口改名 / 暂停 / 部署前自动拉新版 / @Codex 与长 root 卡片 / RN root 执行器 / 成员表 / 中文项目名 / 过程里的图带到回复 / 开发预览槽免密 / 查找聊天记录 / Profile 管理")


asyncio.run(main())
