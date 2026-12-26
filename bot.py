import asyncio, hashlib, hmac, ipaddress, logging, os, time
from urllib.parse import parse_qsl

import uvicorn
from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Update
from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonDefault,
                           MenuButtonWebApp, Message, WebAppInfo)
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from openai import AsyncOpenAI
from pydantic import BaseModel

# Maxfiy qiymatlar kodga YOZILMAYDI: Render'da Environment bo'limiga kiritiladi
BOT_TOKEN = os.environ["BOT_TOKEN"]
OPENAI_API_KEY = os.environ["GROQ_API_KEY"]
MODEL = "openai/gpt-oss-20b"
BASE_URL = "https://api.groq.com/openai/v1"
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "")  # Render o'zi beradi
WEBAPP_URL = RENDER_URL or os.getenv("WEBAPP_URL", "")
PORT = int(os.getenv("PORT", "8000"))
SECRET = hashlib.sha256(BOT_TOKEN.encode()).hexdigest()

ai = AsyncOpenAI(api_key=OPENAI_API_KEY, base_url=BASE_URL)
app = FastAPI()
dp = Dispatcher()


PAGE = r'''<!doctype html>
<html lang="uz">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI chat</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{--bg:var(--tg-theme-bg-color,#fff);--fg:var(--tg-theme-text-color,#17212b);
--soft:var(--tg-theme-secondary-bg-color,#eef1f4);--accent:var(--tg-theme-button-color,#2481cc);
--on:var(--tg-theme-button-text-color,#fff)}
*{box-sizing:border-box}
body{margin:0;height:100dvh;display:flex;flex-direction:column;background:var(--bg);color:var(--fg);font:16px/1.45 system-ui,sans-serif}
#log{flex:1;overflow-y:auto;padding:16px;display:flex;flex-direction:column;gap:10px}
.m{max-width:85%;padding:9px 13px;border-radius:16px;white-space:pre-wrap;overflow-wrap:anywhere}
.assistant{align-self:flex-start;background:var(--soft)}
.user{align-self:flex-end;background:var(--accent);color:var(--on)}
footer{display:flex;gap:8px;padding:10px;border-top:1px solid var(--soft)}
textarea{flex:1;resize:none;border:0;border-radius:18px;padding:10px 14px;background:var(--soft);color:var(--fg);font:inherit}
button{border:0;border-radius:18px;padding:0 16px;background:var(--accent);color:var(--on);font:inherit}
button:disabled{opacity:.5}
</style>
</head>
<body>
<main id="log"></main>
<footer>
<textarea id="text" rows="1" placeholder="Xabar yozing"></textarea>
<button id="send">Yuborish</button>
</footer>
<script>
const tg = window.Telegram?.WebApp;
tg?.ready(); tg?.expand();
const log = document.getElementById('log'), text = document.getElementById('text'), send = document.getElementById('send');
const history = [];
function add(role, content) {
  const el = document.createElement('div');
  el.className = 'm ' + role;
  el.textContent = content;
  log.append(el);
  log.scrollTop = log.scrollHeight;
  return el;
}
add('assistant', 'Salom! Nima haqida gaplashamiz?');
async function submit() {
  const value = text.value.trim();
  if (!value || send.disabled) return;
  text.value = '';
  send.disabled = true;
  add('user', value);
  history.push({role: 'user', content: value});
  const bubble = add('assistant', 'Yozyapti…');
  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Init-Data': tg?.initData || ''},
      body: JSON.stringify({messages: history})
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail);
    bubble.textContent = data.reply;
    history.push({role: 'assistant', content: data.reply});
  } catch (e) {
    bubble.textContent = 'Xato: ' + e.message;
    history.pop();
    text.value = value;
  }
  send.disabled = false;
  log.scrollTop = log.scrollHeight;
}
send.onclick = submit;
text.onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); } };
</script>
</body>
</html>
'''


class Msg(BaseModel):
    role: str
    content: str


class Chat(BaseModel):
    messages: list[Msg]


def valid_telegram(init_data: str) -> bool:
    """So'rov haqiqatan Telegramdan kelganini tekshiradi."""
    data = dict(parse_qsl(init_data))
    received = data.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    fresh = time.time() - int(data.get("auth_date", 0)) < 86400
    return hmac.compare_digest(expected.encode(), received.encode()) and fresh


def is_local(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


@app.get("/")
async def index():
    return HTMLResponse(PAGE)


@app.post("/api/chat")
async def chat(body: Chat, request: Request, x_init_data: str = Header("")):
    # Lokal brauzerda ruxsat, tashqaridan faqat Telegram orqali
    if not (is_local(request.url.hostname or "") or valid_telegram(x_init_data)):
        raise HTTPException(403, "Ilovani Telegram ichidan oching")
    history = [{"role": m.role, "content": m.content[:4000]}
               for m in body.messages[-20:] if m.role in ("user", "assistant")]
    try:
        res = await ai.chat.completions.create(
            model=MODEL,
            messages=[{"role": "system", "content": "Sen foydali yordamchisan. "
                       "Foydalanuvchi tilida javob ber."}, *history])
    except Exception:
        logging.exception("AI xatosi")
        raise HTTPException(502, "AI javob bermadi. PyCharm konsolini tekshiring")
    return {"reply": res.choices[0].message.content or ""}


@app.post("/webhook")
async def webhook(request: Request, x_telegram_bot_api_secret_token: str = Header("")):
    if not hmac.compare_digest(x_telegram_bot_api_secret_token.encode(), SECRET.encode()):
        raise HTTPException(403)
    bot = request.app.state.bot
    update = Update.model_validate(await request.json(), context={"bot": bot})
    await dp.feed_update(bot, update)
    return {"ok": True}


@dp.message(CommandStart())
async def start(message: Message):
    if not WEBAPP_URL.startswith("https://"):
        await message.answer("Bot ishlayapti. Open tugmasi uchun WEBAPP_URL ga https manzil kerak.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Open", web_app=WebAppInfo(url=WEBAPP_URL))]])
    await message.answer("Salom! Chatni ochish uchun tugmani bosing.", reply_markup=keyboard)


async def main():
    logging.basicConfig(level=logging.INFO)
    bot = Bot(BOT_TOKEN)
    if WEBAPP_URL.startswith("https://"):
        button = MenuButtonWebApp(text="Open", web_app=WebAppInfo(url=WEBAPP_URL))
    else:
        button = MenuButtonDefault()
    await bot.set_chat_menu_button(menu_button=button)
    app.state.bot = bot
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=PORT))
    polling = None
    if RENDER_URL:  # serverda: webhook
        await bot.set_webhook(f"{RENDER_URL}/webhook", secret_token=SECRET)
    else:  # kompyuterda: polling
        await bot.delete_webhook()
        polling = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
    try:
        await server.serve()
    finally:
        if polling:
            polling.cancel()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
