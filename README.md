<p align="center"><img src="docs/img/cover.png" alt="Atrium · 中庭 — Separate rooms. One shared hall. You just nod."></p>

# Atrium · 中庭

**Separate rooms. One shared hall. You just nod.**
各住各的房间，一起在中庭干活，你只管点头。

> 中庭是建筑正中间那块天井，房间围着它。每个号住自己的房间（不同机器、登录互不相通、看不见彼此），干活时都来同一个中庭；你站在中庭里，看着、点头。

**几个 Claude 号各住各的机器，令牌、额度、会话互不相通；再加 Codex 当第三双手。**
它们在同一个窗口里干活、交接、出卡片，人只负责批准。

号与号之间是真隔离的（可以是不同机器、不同订阅），活怎么交接、谁在哪台机器、一棒接一棒怎么接、要 root 的命令谁来跑——工作台都安排好了。
它也不只是写代码的工具：我们自己每天学习、工作都在用，很多功能是「用着舒服」长出来的。

<p align="center">
<img src="docs/img/home.png" width="200" alt="项目和窗口">
<img src="docs/img/chat.png" width="200" alt="几个号在同一个窗口里，root 卡片等你批准">
<img src="docs/img/search.png" width="200" alt="查找聊天记录">
<img src="docs/img/profile.png" width="200" alt="Profile">
</p>

> 单号也能用：先装一个号，觉得好用再加第二个、接 Codex。

## 用起来是什么样

**几个号一起干活**
- 同一条时间线：每条消息都知道是谁说的；号之间用「交接卡片」把活交出去，**你批准了对方才收到**。
- `@某个号` 只问他一句；换号时自动把没参与的那段对话带过去（见下面「换号时带多少上下文」）。
- 号之间接力靠「提交 + 推到分支」，Codex 也能拉推同一个仓库。

**人只管点头**
- **号永远没有 root。** 需要 root 的事，号只能出一张「root 卡片」，写清楚要原样执行的命令；你看过点批准，那台机器上的 root 执行器才执行，执行前核对指纹，结果自动回到窗口。
- **在工作台里直接部署更新**：号在窗口里改完工作台自己的代码、推上去，顶上就冒出「工作台有更新」，列出这次装哪些改动——点一下就装好，页面自己等它装完再接上。这个工作台本身就是这样在它自己里面一点点改出来的。
- 随时暂停；额度用完会说清楚、自己等，不会悄悄失败。

**项目**
- **项目须知**：雷点、偏好、约定写一次，几个号每轮干活前都会先读，听到新的规矩会自己补上——等于提前排雷。
- **Profile**：同一个号换不同的工作语气（清爽干活 / 温和 / 无额外人设 / 你自己写的），提示词能看能改、能恢复默认。
- 项目文件上传、删除、改名、预览；接 GitHub 仓库、看 Git 状态、开 PR；项目设置、窗口改名、收起和找回。
- 每个窗口自己选模型和思考强度；聊天里直接带文件、照片。

**看成果**
- 号发来的几张图叠成一摞，甩最上面那张像洗牌一样塞到最底下；点开全屏看。
- 网页预览（多文件也行）；号能在沙箱里用无头浏览器自己截图看效果。
- **开发服务器预览**：号跑 `npm run dev`，你在工作台里点链接就打开，改代码页面自己刷新（不用另记密码）。

**体感**
- 活在后台照做：切走、锁屏、关掉页面都不停，回来接着看。
- 查找聊天记录：范围（这个窗口 / 项目 / 全部）、日历按日期找、点一条跳过去闪一下。
- 点顶栏回到第一条；长消息折叠；干活过程折叠成一行；代码一键复制；手机优先、夜间模式。

**省钱**：号的系统说明逐字不变，吃满提示缓存；项目须知放在文件里，不塞进系统说明。

## 换号时带多少上下文

- **每个号在每个窗口里有自己的会话**，一直接着自己的上下文往下聊；满了用 Claude Code 自己的压缩。
- 一个号来接手（或隔了一阵回到这个窗口）时，工作台把**它没参与的那段对话**交给它：最近 **40 条**、每条最多 **6000 字**，只带对话正文，不带别的号的工具过程和思考。
  如果这个窗口有交接摘要，摘要放在最前面。两个数都能改：`XW_WORKBENCH_HANDOFF_MESSAGES`、`XW_WORKBENCH_HANDOFF_CHARS`。
- 号之间**不共享原生会话、登录和私有日志**，交接的只是你在页面上看得到的这些字；要接着写代码，就靠「提交 + 推到分支」。

## 安全，先讲清楚

- **号永远没有 root**，也不能自己批准自己的卡片。root 执行器只认你批准过的、指纹对得上的原样命令。
- **号在沙箱里**（Linux Landlock）：只看得到自己项目的施工目录和自己的家目录；别的项目、别的号的登录和会话、`/etc` 里的令牌都看不到。每个号还是一个单独的 Linux 用户。
- 令牌只在服务器的配置文件里（root 600），不进页面、不进聊天、不进仓库。
- 开发预览页和工作台不同源，预览页里的代码碰不到工作台。
- **每个号都得是你自己的。** 多个订阅是给你自己分摊额度、隔离用的，不是共享账号；请按各家服务条款使用。

## 快速开始（一台机器，一个号）

需要：Debian / Ubuntu（systemd）、Python 3.10+、Node.js 18+、内核支持 Landlock（5.13+）。

```bash
git clone https://github.com/y1010621btys-cell/Atrium-.git atrium && cd atrium
sudo bash install.sh
```

装完会打印：
1. 打开方式（默认只听本机 `127.0.0.1:8800`，先用 `ssh -L 8800:127.0.0.1:8800 你的服务器` 在自己电脑上试）；
2. 登录密码（只显示一次，之后在 `/etc/workbench/central.env`）；
3. 让这个号登录 Claude 的命令：`sudo -u wb-main -H claude`，进去输入 `/login`。

想在手机上随时用：给它套一个 HTTPS 反代（Caddy 两行就够），见 [docs/进阶.md](docs/进阶.md)。

## 加第二个号 / 接 Codex / 第二台机器

```bash
sudo bash /opt/workbench/install.sh add-account spare 副号   # 同一台机器再加一个号（单独的 Linux 用户和登录）
```

- 成员表在 `/etc/workbench/members.json`：谁在工作台里、叫什么、住哪台机器。交接目标、`@` 列表、卡片上的机器名全从这里来。例子见 [members.example.json](members.example.json)。
- 两个号放在**不同机器**（我们自己就是这样）、接 Codex、开发预览槽：见 [docs/进阶.md](docs/进阶.md)。

## 配置一览（`/etc/workbench/central.env`）

| 变量 | 作用 |
|---|---|
| `XW_WORKBENCH_PASSWORD` | 整站登录密码（浏览器弹框，用户名随意） |
| `XW_WORKBENCH_MEMBERS` | 成员表 JSON 路径 |
| `XW_WORKBENCH_OWNER` | 号的规矩里怎么称呼你（默认「用户」） |
| `XW_WORKBENCH_LINKS` | 控制面板里的自定义链接，如 `[{"label":"回聊天","href":"/chat/"}]` |
| `XW_WORKBENCH_WALLPAPER` | 背景图地址（截图里那种），比如把图放进 `server/frontend/wall.jpg` 再填 `/workbench/wall.jpg` |
| `XW_WORKBENCH_DEV_URL` | 开发预览槽地址，如 `https://dev{n}.example.com/`（空 = 不开） |
| `XW_ROOT_RUNNER_TOKEN_<机器>` | 每台机器 root 执行器的令牌 |
| `XW_CODEX_RUNNER_TOKEN` | Codex runner 的令牌 |

## 说明

- 这个仓库里的界面和注释是中文的。
- 额度查询（看每个号还剩多少）**不在开源版里**：它需要用官方客户端的身份去查内部接口，我们不放出来。
- 许可证：MIT。

## 致谢

换号时「先整理一份摘要、再交给下一个号接着做」的思路，参考了 [@onecrazyfishhh](https://x.com/onecrazyfishhh) 的「潮汐」（[介绍](https://claude.ai/artifact/XFUoritpoZBNybbgA7zioe)），谢谢！

---

**English, briefly:** Atrium is a self-hosted workbench where several *isolated* Claude accounts (separate machines, tokens, quotas and sessions) plus Codex work in one shared timeline. Agents never get root — they propose exact commands on approval cards that a human approves. Includes project notes every agent reads first, in-app self-deploy, dev-server previews, chat search, and a Landlock sandbox per account. Install: `sudo bash install.sh` on Debian/Ubuntu.
