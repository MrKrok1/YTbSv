"""
YouTube Shorts Comment Collector
==================================
Скачивает комментарии со всех Shorts канала за последние N дней.
Сортировка в Excel: по автору (А→Я), внутри — по дате комментария.

Требования:
    pip install google-api-python-client openpyxl

Запуск:
    python youtube_comments_collector.py
"""

import re
import time
from datetime import datetime, timezone, timedelta
from googleapiclient.discovery import build
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

# ══════════════════════════════════════════
#  НАСТРОЙКИ
# ══════════════════════════════════════════

API_KEY = "ВАШ_API_КЛЮЧ_ЗДЕСЬ"

# ID канала (из URL: youtube.com/channel/UC...)
# или @handle, например "@МойКанал"
CHANNEL_ID = "ID_ИЛИ_@HANDLE_КАНАЛА"

# Глубина: комментарии с видео, опубликованных за последние N дней
DAYS_BACK = 14

# Имя выходного файла
OUTPUT_FILE = "shorts_comments.xlsx"

# ══════════════════════════════════════════


def resolve_channel_id(youtube, channel):
    if channel.startswith("@"):
        handle = channel.lstrip("@")
        resp = youtube.search().list(
            part="snippet", q=handle, type="channel", maxResults=1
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


def get_recent_shorts(youtube, channel_id, since_date):
    """Получить Shorts канала, опубликованные не раньше since_date"""
    print(f"📋 Ищу Shorts с {since_date.date()} по сегодня...")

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
            if pub_dt < since_date:
                stop = True
                break
            video_ids.append(item["contentDetails"]["videoId"])

        next_page = pl_resp.get("nextPageToken")
        if not next_page:
            break
        time.sleep(0.1)

    if not video_ids:
        return []

    # Фильтр по длительности ≤ 60 сек (= Shorts)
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
                    "published": v["snippet"]["publishedAt"][:10],
                    "url": f"https://youtube.com/shorts/{v['id']}",
                })
        time.sleep(0.1)

    print(f"   Найдено Shorts: {len(shorts)}")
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
                    "likes": c["likeCount"],
                    "reply_count": item["snippet"]["totalReplyCount"],
                    "published": c["publishedAt"],
                    "published_short": c["publishedAt"][:10],
                })
            next_page = resp.get("nextPageToken")
            if not next_page:
                break
            time.sleep(0.15)
    except Exception as e:
        if "commentsDisabled" not in str(e) and "403" not in str(e):
            print(f"     ⚠️  {e}")
    return comments


def save_excel(all_rows, shorts, filepath):
    wb = Workbook()
    ws = wb.active
    ws.title = "Комментарии"

    headers = ["№", "Автор", "Ссылка на канал автора",
               "Комментарий", "Лайки", "Ответов",
               "Дата комментария", "Видео", "Ссылка на видео",
               "Дата публикации видео", "Период сбора", "Дата сбора"]

    hfill = PatternFill("solid", start_color="1F4E79")
    hfont = Font(bold=True, color="FFFFFF", name="Arial", size=10)
    for col, h in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=h)
        cell.fill = hfill
        cell.font = hfont
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    sorted_rows = sorted(all_rows, key=lambda r: (r[1].lower(), r[6]))

    video_pub = {s["id"]: s["published"] for s in shorts}
    collected_date = datetime.now().strftime("%Y-%m-%d %H:%M")
    period_label = f"последние {DAYS_BACK} дней"

    even = PatternFill("solid", start_color="D6E4F0")
    dfont = Font(name="Arial", size=9)
    for i, r in enumerate(sorted_rows, 1):
        row_n = i + 1
        fill = even if i % 2 == 0 else None
        # Извлекаем video_id из ссылки (последний сегмент)
        vid_url = r[8]
        vid_id = vid_url.rstrip("/").split("/")[-1]
        extra = [video_pub.get(vid_id, ""), period_label, collected_date]
        for col, val in enumerate([i] + r[:9] + extra, 1):
            cell = ws.cell(row=row_n, column=col, value=val)
            cell.font = dfont
            cell.alignment = Alignment(vertical="top", wrap_text=(col == 4))
            if fill:
                cell.fill = fill

    widths = [5, 28, 38, 65, 8, 8, 12, 40, 40, 14, 16, 16]
    for col, w in enumerate(widths, 1):
        ws.column_dimensions[ws.cell(1, col).column_letter].width = w
    ws.freeze_panes = "A2"

    wb.save(filepath)


def main():
    print("🚀 YouTube Shorts Comment Collector")
    print("=" * 42)

    youtube = build("youtube", "v3", developerKey=API_KEY)
    channel_id = resolve_channel_id(youtube, CHANNEL_ID)
    since = datetime.now(timezone.utc) - timedelta(days=DAYS_BACK)

    shorts = get_recent_shorts(youtube, channel_id, since)
    if not shorts:
        print("❌ Shorts за указанный период не найдено")
        return

    all_rows = []
    for i, video in enumerate(shorts, 1):
        print(f"[{i}/{len(shorts)}] {video['title'][:55]}...")
        comments = get_comments(youtube, video["id"])
        print(f"         → {len(comments)} комм.")
        for c in comments:
            all_rows.append([
                c["author"],
                c["author_channel"],
                c["text"],
                c["likes"],
                c["reply_count"],
                c["published_short"],
                c["published"],       # для сортировки
                video["title"],
                video["url"],
            ])
        time.sleep(0.2)

    print(f"\n💾 Сохраняю {len(all_rows)} комментариев...")
    save_excel(all_rows, shorts, OUTPUT_FILE)
    print(f"✅ Готово! → {OUTPUT_FILE}")
    print(f"   Видео: {len(shorts)} | Комм.: {len(all_rows)} | Авторов: {len({r[0] for r in all_rows})}")


if __name__ == "__main__":
    main()
