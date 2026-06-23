import io, sys, os, time
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
os.environ.pop("CODEX_SANDBOX", None); os.environ.pop("BOT_DISPLAY_NAME", None)
from dotenv import load_dotenv; load_dotenv(".env")
from wechat_bot.config import Settings
from wechat_bot.codex_client import CodexClient
s=Settings(); c=CodexClient(s)
msg = "联网查今日AI热点，给我两条最新的，带来源"
t0=time.time()
r=c.run(msg, sender="tester", room_id="diag6", workdir=s.codex_workdir/"data"/"sessions"/"diag6_test")
print(f"[{int(time.time()-t0)}s] REPLY:\n{r.reply}")