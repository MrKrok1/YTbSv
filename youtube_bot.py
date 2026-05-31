"""
YouTube Shorts Comment Bot
===========================
Telegram-бот для сбора и анализа комментариев с YouTube Shorts.

Команды:
  /start         — приветствие и помощь
  /stats         — комментарии за последние 14 дней
  /stats 2025-05-01 2025-05-31   — за указанный период

Требования:
    pip install python-telegram-bot google-api-python-client

Настройка:
    1. Создайте бота у @BotFather в Telegram → получите TELEGRAM_TOKEN
    2. Вставьте ключи ниже
    3. Запуск: python youtube_bot.py
"""

import re
import time
import logging
from datetime import datetime, timezone, timedelta
from googleapiclient.discovery import build
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ══════════════════════════════════════════
#  НАСТРОЙКИ
# ══════════════════════════════════════════

TELEGRAM_TOKEN = "ВАШ_TELEGRAM_TOKEN"
YOUTUBE_API_KEY = "ВАШ_YOUTUBE_API_KEY"
CHANNEL_ID = "ID_ИЛИ_@HANDLE_КАНАЛА"

# Лимит пользователей в одном сообщении (Telegram ограничивает ~4096 символов)
USERS_PER_MESSAGE = 20

# ══════════════════════════════════════════


def build_youtube():
    return build("youtube", "v3", developerKey=YOUTUBE_API_KEY)


def resolve_channel_id(youtube, channel):
    if channel.startswith("@"):
        resp = youtube.search().list(
            part="snippet", q=channel.lstrip("@"), type="channel", maxResults=1
        ).execute()
        if resp["items"]:
            return resp["items"][0]["snippet"]["channelId"]
        raise ValueError(f"Канал {channel} не найден")
    return channel


def parse_duration(iso):
    m = re.match(r'PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?', iso)
    if not m:
        return 0
    return int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)


def get_shorts_in_period(youtube, channel_id, date_from, date_to):
    """Получить Shorts за указанный период"""
    channel_resp = youtube.channels().list(
        part="contentDetails", id=channel_id
    ).execute()
    uploads_id = channel_resp["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]

    video_ids = []
    next_page = None
    stop = False

    while not stop:
        pl_resp = youtube.playlistItems().list(
            part="contentDetails,snippet",
            playlistId=uploads_id,
            maxResults=50,
            pageToken=next_page,
        ).execute()

        for item in pl_resp["items"]:
            pub = item["snippet"]["publishedAt"]
            pub_dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
            if pub_dt < date_from:
                stop = True
                break
            if pub_dt <= date_to:
                video_ids.append(item["contentDetails"]["videoId"])

        next_page = pl_resp.get("nextPageToken")
        if not next_page:
            break
        time.sleep(0.1)

    if not video_ids:
        return []

    shorts = []
    for i in range(0, len(video_ids), 50):
        batch = video_ids[i:i+50]
        resp = youtube.videos().list(
            part="contentDetails,snippet", id=",".join(batch)
        ).execute()
        for v in resp["items"]:
            if parse_duration(v["contentDetails"]["duration"]) <= 60:
                shorts.append({
                    "id": v["id"],
                    "title": v["snippet"]["title"],
                    "url": f"https://youtube.com/shorts/{v['id']}",
                })
        time.sleep(0.1)

    return shorts


def get_comments(youtube, video_id):
    comments = []
    next_page = None
    try:
        while True:
            resp = youtube.commentThreads().list(
                part="snippet",
                videoId=video_id,
                maxResults=100,
                pageToken=next_page,
                textFormat="plainText",
                order="time",
            ).execute()
            for item in resp["items"]:
                c = item["snippet"]["topLevelComment"]["snippet"]
                comments.append({
                    "author": c["authorDisplayName"],
                    "author_channel": c.get("authorChannelUrl", ""),
                    "text": c["textDisplay"],
                    "published": c["publishedAt"][:10],
                })
            next_page = resp.get("nextPageToken")
            if not next_page:
                break
            time.sleep(0.15)
    except Exception:
        pass
    return comments


def collect_comments(date_from, date_to):
    """Собрать все комментарии и сгруппировать по авторам"""
    youtube = build_youtube()
    channel_id = resolve_channel_id(youtube, CHANNEL_ID)
    shorts = get_shorts_in_period(youtube, channel_id, date_from, date_to)

    # author → {channel, comments: [{text, video_title, video_url, date}]}
    by_author = {}

    for video in shorts:
        comments = get_comments(youtube, video["id"])
        for c in comments:
            if c["author"] not in by_author:
                by_author[c["author"]] = {
                    "channel": c["author_channel"],
                    "comments": [],
                    "count": 0,
                }
            by_author[c["author"]]["comments"].append({
                "text": c["text"],
                "video_title": video["title"],
                "video_url": video["url"],
                "date": c["published"],
            })
            by_author[c["author"]]["count"] += 1

    return shorts, by_author


def format_user_block(author, data):
    """Форматировать блок одного пользователя"""
    channel = data["channel"]
    name_line = f"👤 [{author}]({channel})" if channel else f"👤 {author}"
    lines = [f"{name_line} — {data['count']} коммент."]
    for c in data["comments"]:
        text = c["text"][:80] + "…" if len(c["text"]) > 80 else c["text"]
        lines.append(f"  • [{c['video_title'][:40]}]({c['video_url']})")
        lines.append(f"    _{text}_ ({c['date']})")
    return "\n".join(lines)


# ── Handlers ──

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "👋 *YouTube Shorts Comment Bot*\n\n"
        "Показывает комментарии с канала, сгруппированные по авторам.\n\n"
        "*Команды:*\n"
        "`/stats` — за последние 14 дней\n"
        "`/stats 2025-05-01 2025-05-31` — за конкретный период"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args

    # Парсим даты
    try:
        if len(args) == 2:
            date_from = datetime.strptime(args[0], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            date_to = datetime.strptime(args[1], "%Y-%m-%d").replace(
                hour=23, minute=59, second=59, tzinfo=timezone.utc
            )
        else:
            date_to = datetime.now(timezone.utc)
            date_from = date_to - timedelta(days=14)
    except ValueError:
        await update.message.reply_text(
            "❌ Неверный формат. Используйте: `/stats 2025-05-01 2025-05-31`",
            parse_mode="Markdown"
        )
        return

    period = f"{date_from.strftime('%d.%m.%Y')} — {date_to.strftime('%d.%m.%Y')}"
    msg = await update.message.reply_text(f"⏳ Собираю данные за {period}…")

    try:
        shorts, by_author = collect_comments(date_from, date_to)
    except Exception as e:
        await msg.edit_text(f"❌ Ошибка: {e}")
        return

    if not by_author:
        await msg.edit_text(f"За {period} комментариев не найдено.")
        return

    # Сортируем по количеству комментариев (убывание)
    sorted_authors = sorted(by_author.items(), key=lambda x: -x[1]["count"])
    total_comments = sum(d["count"] for _, d in sorted_authors)

    header = (
        f"📊 *Статистика за {period}*\n"
        f"Shorts: {len(shorts)} | Комментариев: {total_comments} | Авторов: {len(by_author)}\n"
        f"{'─'*30}"
    )
    await msg.edit_text(header, parse_mode="Markdown")

    # Отправляем по USERS_PER_MESSAGE авторов за раз
    for i in range(0, len(sorted_authors), USERS_PER_MESSAGE):
        chunk = sorted_authors[i:i + USERS_PER_MESSAGE]
        blocks = [format_user_block(author, data) for author, data in chunk]
        text = "\n\n".join(blocks)

        # Разбиваем если > 4000 символов
        if len(text) > 4000:
            text = text[:3990] + "\n…"

        await update.message.reply_text(text, parse_mode="Markdown", disable_web_page_preview=True)
        time.sleep(0.3)


def main():
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("stats", stats))
    print("🤖 Бот запущен. Нажмите Ctrl+C для остановки.")
    app.run_polling()


if __name__ == "__main__":
    main()
