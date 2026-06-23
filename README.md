# 微信 @ 回复自动化机器人

本项目把当前 Windows 新版微信（Weixin 4.x）连到本地 Codex CLI：消息直接从 Weixin.exe 内存里读，回复通过 hook 的 HTTP API 发出去。

## 适配器选择 (`WECHAT_ADAPTER`)

| 模式 | 收消息 | 发消息 | 说明 |
| --- | --- | --- | --- |
| `memory` | `ReadProcessMemory` 扫 Weixin 主进程 | `aixed/WeChat-Hook` 的 `POST /SendTextMsg` | 推荐路径。需要管理员权限运行 bot。 |
| `hook_http` | hook DLL 的 `CallBackURL` 回调（当前 4.1.10.27 版 DLL 不实现接收） | hook 的 `POST /SendTextMsg` | 仅在 hook DLL 支持回调时可用。 |
| `hybrid` | 监控当前打开的微信窗口 UI 文本变化 | hook 的 `POST /SendTextMsg` | 旧的 UI 截图 + OCR 思路，作为回退保留。 |
| `window` | 同上但只用 UI | UIA + 剪贴板粘贴 | 完全不依赖 hook。 |
| `wcferry` | 旧版 PC 微信 WCF | WCF | 仅用于旧版微信。 |

`memory` 和 `hook_http` 都依赖把 `aixed/WeChat-Hook` 的 `version.dll` 注入到 `C:\Program Files\Tencent\Weixin\` 下；脚本在 `scripts/install_aixed_hook_4_1_10_27.ps1`。

## 内存 hook 是怎么工作的

`src/wechat_bot/memory_hook.py` 通过 `OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ)` 打开 Weixin 主进程，遍历所有可读的私有可写区域（`MEM_PRIVATE` + `PAGE_READWRITE`）。在每个区域里找形如：

```
0a <outer_len> 0a <wlen> <ascii_wxid> 12 <tlen> <utf8_text>
```

的 protobuf 信封（外层 `field 1` 包了一个内层 `field 1` 装 wxid，外层 `field 2` 是消息文本）。这是 Weixin 4.x 在收发文本消息时反复用到的结构。

启动时先做一次完整快照当 baseline，把已存在的 envelope 全部塞到 seen 集合里；之后每次轮询只发出新出现的 (peer, text) 对。Bot 自己通过 hook 发出的回复会先记进 seen，避免被当成新的入站消息再次触发 Codex。

一次完整快照在我这台机器上扫 226 MB 私有可写内存大约 5 秒，所以默认轮询周期是 4 秒。

## 运行

需要先：

1. 安装并登录 Weixin 4.1.10.27。
2. 用 `scripts/install_aixed_hook_4_1_10_27.ps1` 注入 hook DLL（管理员）。
3. 配 `.env`：

```text
WECHAT_ADAPTER=memory
HOOK_HTTP_BASE_URL=http://127.0.0.1:30001
WINDOW_SEND_ROOM_ID=filehelper      # 当 envelope 的 peer 是空时回到这里
BOT_BACKEND=codex
CODEX_EXECUTABLE=codex              # 不在 PATH 时改成绝对路径，例如 npm 装的 codex.cmd
CODEX_WORKDIR=C:\Users\23659\Documents\wechat_bot_sessions\default
CODEX_SESSIONS_ROOT=C:\Users\23659\Documents\wechat_bot_sessions
CODEX_SANDBOX=workspace-write
CODEX_ENABLE_SEARCH=true
```

然后用**管理员**身份启动 bot（普通终端会因为没有 SeDebugPrivilege 拿不到 Weixin 进程的句柄）：

```powershell
# 先用管理员开一个 PowerShell
Set-Location C:\Users\23659\Documents\微信机器人
.\.venv\Scripts\Activate.ps1
$env:PYTHONUNBUFFERED = '1'
python -m wechat_bot.cli
```

启动后 bot 会先打 baseline，然后每 4 秒扫一次。私聊或群聊里 @机器人 时，文本经 `CodexBotService` → `codex exec --json` 来回，最终把 agent_message 通过 hook 发回原会话。

## 会话隔离（每个对话独立目录 + 独立 Codex 线程）

为避免不同微信对话互相串上下文、以及 Codex 改坏机器人自身代码，每个会话被隔离开：

- 每个 `room_id`（私聊对端 wxid 或群 `@chatroom`）分配一个独立工作目录，位于 `CODEX_SESSIONS_ROOT` 下，目录名是 `安全化名_哈希`（例如 `filehelper_04044dcf`）。Codex 以该目录为 `--cd`，`workspace-write` 沙箱把写操作关在目录内，碰不到机器人项目。
- 每个会话维护独立的 Codex 线程：首条消息记录 `thread.started` 的 `thread_id`，后续消息用 `codex exec resume <thread_id>` 续接，上下文按会话隔离。线程过期/失效时自动回退为新线程。
- 映射持久化在 SQLite 的 `sessions` 表（`room_id, workdir, thread_id`），重启不丢。
- 同一会话内的请求串行执行（每会话一把锁），不同会话并行互不影响。

相关配置：

```text
CODEX_SESSIONS_ROOT=...\wechat_bot_sessions # 各会话工作目录的父目录，建议放在项目目录外并使用 ASCII 路径
CODEX_ISOLATE_SESSIONS=true             # 关掉则回退为共用 CODEX_WORKDIR
CODEX_RESUME_THREADS=true               # 关掉则每条消息都开新线程，不保留上下文
CODEX_ENABLE_SEARCH=true                # 给实时查询启用 Codex 原生 web_search
```

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest tests
```

## 安全说明

- 内存 hook 只读不写，不会对 Weixin 进程注入或修改字节。
- hook 的 `version.dll` 是第三方编译产物，安装会改动微信安装目录，请自行权衡。
- Codex 会按 `CODEX_SANDBOX` 限制；默认 `workspace-write` 只允许写当前会话的隔离目录。实时查询通过 `CODEX_ENABLE_SEARCH=true` 启用的 Codex 原生 web_search 完成，不需要把沙箱改成 `danger-full-access`。不要把 `CODEX_WORKDIR` 或 `CODEX_SESSIONS_ROOT` 指向机器人项目目录。
