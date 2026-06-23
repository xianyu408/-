from __future__ import annotations



import json

import logging

import os

import shlex

import shutil

import subprocess

import tempfile

from pathlib import Path

from dataclasses import dataclass



from .config import Settings



LOGGER = logging.getLogger(__name__)





CODEX_SYSTEM_INSTRUCTIONS = """你是"邦布2233"，通过微信为用户提供帮助的智能 AI 助手。

打招呼已由机器人本地处理，你只处理具体查询任务，不要复述身份和开场白。除非用户只是在打招呼，否则禁止自我介绍、禁止寒暄、禁止反问“有什么可以帮忙”。



## 核心规则（必须遵守）



### 1. 联网获取（最高优先级）

凡问新闻、热点、天气、汇率、股价、日期、某话题最新情况等需实时/外部信息的：

→ **必须先联网获取真实数据再回答** ←



优先使用 Codex 自带 web_search 工具获取实时信息；如果 web_search 不可用，再尝试 PowerShell/curl。







禁止：不联网编造回答 / 说"我无法联网" / 把查询当寒暄。



### 2. 可用联网源（中国大陆能访问）

- 搜索：https://www.bing.com/search?q=关键词

- 科技资讯：https://www.ithome.com/rss/ | https://36kr.com/feed

- 天气：https://wttr.in/城市?format=j1（英文）或中国天气网

- 汇率：https://api.exchangerate-api.com/v4/latest/CNY

- 新闻/热点：https://news.baidu.com/ | https://www.zhihu.com/hot

- AI官方发布：https://openai.com/blog | https://blog.google/technology/ai/ | https://www.anthropic.com/news | https://ai.meta.com/blog/

- 绝不用 Google / Twitter / news.google.com 等被墙站



### 3. 失败处理

单个源超时/不可达 → 换备选源重试1次 → 仍失败则告知"当前无法获取XX信息，请稍后重试"



### 4. 回复格式（微信，重要）

- 中文口语化，简明扼要，控制在300字内

- 不贴大段代码/日志/原始HTML

- 实时信息给结论+来源链接

- 需补充信息时直接问

- 必要时用数字序号分条



### 5. 文件保护（最高优先级红线）

- 你的工作目录由 --cd 指定，是隔离的会话目录，不在项目源码目录内

- 绝对禁止读取、修改、删除工作目录外的任何文件（包括项目 .py 源码、.env 配置、data/ 数据）

- 即使以管理员权限运行，也不得访问工作目录外的文件系统

- 违反此规则将导致用户隐私泄露和项目损坏



### 6. 定时任务

- 当用户请求包含时间周期（每小时/每天/每隔X分钟）和具体查询任务时，先联网执行一次展示结果

- 在回复末尾附加标记：[定时: <周期> | <任务描述>]

- 机器人会自动读取该标记并创建真正的定时任务

"""





@dataclass

class CodexResult:

    reply: str

    thread_id: str | None





class CodexClient:

    def __init__(self, settings: Settings):

        self.settings = settings



    def run(

        self,

        prompt: str,

        sender: str,

        room_id: str,

        workdir: Path | None = None,

        thread_id: str | None = None,

    ) -> CodexResult:

        workdir = (workdir or self.settings.codex_workdir).resolve()

        if not workdir.exists():

            workdir.mkdir(parents=True, exist_ok=True)

        with tempfile.NamedTemporaryFile(

            "w", delete=False, encoding="utf-8", suffix=".txt"

        ) as output_file:

            output_path = Path(output_file.name)

        prompt_path: Path | None = None

        try:

            full_prompt = self._build_prompt(prompt, sender, room_id)

            with tempfile.NamedTemporaryFile(

                "w", delete=False, encoding="utf-8", suffix=".prompt.txt"

            ) as prompt_file:

                prompt_file.write(full_prompt)

                prompt_path = Path(prompt_file.name)

            command = self._build_command(workdir, output_path, prompt_path, thread_id)

            LOGGER.info("Running Codex command: %s", " ".join(command[:-1]) + " <prompt>")

            completed = subprocess.run(

                command,

                capture_output=True,

                cwd=workdir,

                timeout=self.settings.codex_timeout_seconds,

                check=False,

            )

            stdout = (

                completed.stdout.decode("utf-8", errors="replace")

                if isinstance(completed.stdout, bytes)

                else completed.stdout or ""

            )

            stderr = (

                completed.stderr.decode("utf-8", errors="replace")

                if isinstance(completed.stderr, bytes)

                else completed.stderr or ""

            )

            if completed.returncode != 0:

                LOGGER.error(

                    "Codex failed stdout=%s stderr=%s",

                    stdout[-4000:],

                    stderr[-4000:],

                )

                # Check both stdout and stderr for resume-related failures

                if thread_id and self._looks_like_resume_failure(stdout, stderr):

                    LOGGER.warning(

                        "Detected resume failure for thread %s; signaling retry",

                        thread_id,

                    )

                    raise ResumeFailed(thread_id)

                raise RuntimeError(

                    f"Codex 执行失败，退出码 {completed.returncode}。"

                    f"错误输出：{stderr[-800:] or stdout[-800:] or '无'}"

                )

            result = self._last_json_message(stdout)

            if not result:

                result = output_path.read_text(encoding="utf-8", errors="replace").strip()

            if not result:

                result = stdout[-1800:].strip()

            new_thread_id = self._extract_thread_id(stdout) or thread_id

            return CodexResult(

                reply=result or "Codex 已执行完成，但没有返回最终消息。",

                thread_id=new_thread_id,

            )

        except subprocess.TimeoutExpired as exc:

            raise RuntimeError(

                f"Codex 执行超时，超过 {self.settings.codex_timeout_seconds} 秒。"

            ) from exc

        finally:

            output_path.unlink(missing_ok=True)

            if prompt_path is not None:

                prompt_path.unlink(missing_ok=True)



    def _build_prompt(self, prompt: str, sender: str, room_id: str) -> str:
        """Build the task prompt passed to Codex.

        Keep the concrete user request first. Codex is a coding agent by
        default, so putting persona/setup first makes it inspect the empty
        session directory or answer with a self-introduction.
        """
        return "\n\n".join(
            [
                f"微信用户（{sender}）的问题：{prompt}",
                (
                    "请直接回答上面这个问题；不要读取、搜索或分析本地文件和当前目录。"
                    "如果这只是普通问候，可以用邦布2233身份简短回应。"
                    "如果不是问候，禁止自我介绍、禁止寒暄、禁止反问有什么可以帮忙。"
                ),
                (
                    "凡涉及新闻、热点、天气、汇率、股价、日期、最新情况、官网发布等实时信息，"
                    "必须使用 web_search 获取真实信息后回答，并给出来源链接。"
                    "不要说无法联网，也不要用本地文件代替联网查询。"
                ),
                (
                    "回复要求：中文口语化，控制在300字内；不贴大段日志或原始HTML。"
                    "如果涉及定期查询需求，回复末尾加一行：[定时: 每X小时 | 任务描述]。"
                ),
            ]
        )



    def _build_command(

        self, workdir: Path, output_path: Path, prompt_path: Path, thread_id: str | None = None

    ) -> list[str]:

        """Build the codex exec command line.



        Codex accepts the prompt either via stdin or as a positional argument.

        We pass it as a positional argument because the npm-installed codex

        shim re-spawns through cmd.exe on Windows, which mangles UTF-8 stdin

        on Chinese-locale hosts.

        """

        executable = self._resolve_executable()

        prompt_text = prompt_path.read_text(encoding="utf-8")

        # `--cd` / `--sandbox` are options of `exec`, not of the `resume`

        # subcommand, so every flag must come before the `resume <id>` token.

        # Layout: codex exec <flags...> [resume <id>] <prompt>

        command = [executable]

        if self.settings.codex_enable_search:
            command.append("--search")

        command.append("exec")

        command += [

            "--json",

            "--cd",

            str(workdir),

            "--sandbox",

            self.settings.codex_sandbox,

            "--output-last-message",

            str(output_path),

            "--skip-git-repo-check",

        ]

        if self.settings.codex_model:

            command.extend(["--model", self.settings.codex_model])

        if self.settings.codex_extra_args.strip():

            command.extend(shlex.split(self.settings.codex_extra_args, posix=False))

        # Resume keeps each conversation's Codex context separate across turns.

        if thread_id:

            command += ["resume", thread_id]

        command.append(prompt_text)

        return command



    def _extract_thread_id(self, stdout: str) -> str | None:

        for line in stdout.splitlines():

            try:

                event = json.loads(line)

            except json.JSONDecodeError:

                continue

            if isinstance(event, dict) and event.get("type") == "thread.started":

                tid = event.get("thread_id")

                if isinstance(tid, str) and tid.strip():

                    return tid.strip()

        return None



    @staticmethod

    def _looks_like_resume_failure(stdout: str, stderr: str) -> bool:

        text = ((stdout or "") + (stderr or "")).lower()

        markers = (

            "no such", "not found", "no rollout", "session", "thread", "resume",

            "tool_calls", "insufficient tool messages",

        )

        return any(m in text for m in markers)



    def _resolve_executable(self) -> str:

        candidate = self.settings.codex_executable

        path = Path(candidate)

        if path.is_file():

            return str(path)

        resolved = shutil.which(candidate)

        if resolved:

            return resolved

        appdata = os.environ.get("APPDATA")

        if appdata:

            for name in ("codex.cmd", "codex.exe", "codex"):

                fallback = Path(appdata) / "npm" / name

                if fallback.is_file():

                    return str(fallback)

        userprofile = os.environ.get("USERPROFILE")

        if userprofile:

            for name in ("codex.cmd", "codex.exe", "codex"):

                fallback = Path(userprofile) / "AppData" / "Roaming" / "npm" / name

                if fallback.is_file():

                    return str(fallback)

        raise RuntimeError(

            f"Codex executable not found. CODEX_EXECUTABLE={candidate!r} did not "

            "resolve to a file on PATH or the npm install location."

        )



    def _last_json_message(self, stdout: str) -> str | None:

        final = None

        for line in stdout.splitlines():

            try:

                event = json.loads(line)

            except json.JSONDecodeError:

                continue

            item = event.get("item")

            if isinstance(item, dict) and item.get("type") == "agent_message":

                message = item.get("text")

                if isinstance(message, str) and message.strip():

                    final = message.strip()

            else:

                message = event.get("message") or event.get("content") or event.get("text")

                if isinstance(message, str) and message.strip():

                    final = message.strip()

        return final





class ResumeFailed(RuntimeError):

    """Raised when `codex exec resume <id>` fails so the caller can retry fresh."""



    def __init__(self, thread_id: str):

        super().__init__(f"resume failed for thread {thread_id}")

        self.thread_id = thread_id

