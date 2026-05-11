import asyncio
import logging
import os
import sqlite3
from contextlib import closing
from typing import Optional

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ContentType, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DB_NAME = os.getenv("DB_NAME", "/data/kino_bot.db")
ADMINS_RAW = os.getenv("ADMINS", "")
ADMINS = {int(x.strip()) for x in ADMINS_RAW.split(",") if x.strip().isdigit()}
DEFAULT_PAGE_SIZE = 8

logging.basicConfig(level=logging.INFO)
router = Router()


def db_connect():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    db_dir = os.path.dirname(DB_NAME)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)

    with closing(db_connect()) as conn:
        cur = conn.cursor()

        cur.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                full_name TEXT,
                username TEXT,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id TEXT UNIQUE NOT NULL,
                invite_link TEXT NOT NULL
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS genres (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS movies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                genre TEXT NOT NULL,
                description TEXT DEFAULT '',
                file_id TEXT NOT NULL,
                media_type TEXT DEFAULT 'video',
                source_chat_id TEXT,
                source_message_id INTEGER,
                caption_template TEXT DEFAULT '',
                views INTEGER DEFAULT 0,
                added_by INTEGER,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS movie_views (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                movie_id INTEGER NOT NULL,
                viewed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS broadcasts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT,
                sent_count INTEGER DEFAULT 0,
                failed_count INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        for admin_id in ADMINS:
            cur.execute("INSERT OR IGNORE INTO admins (user_id) VALUES (?)", (admin_id,))

        cols = [row[1] for row in cur.execute("PRAGMA table_info(movies)").fetchall()]
        if "media_type" not in cols:
            cur.execute("ALTER TABLE movies ADD COLUMN media_type TEXT DEFAULT 'video'")

        conn.commit()


def add_user(user_id: int, full_name: str, username: Optional[str]):
    with closing(db_connect()) as conn:
        conn.execute("""
            INSERT OR IGNORE INTO users (user_id, full_name, username)
            VALUES (?, ?, ?)
        """, (user_id, full_name, username))
        conn.commit()


def is_admin(user_id: int) -> bool:
    with closing(db_connect()) as conn:
        row = conn.execute("SELECT 1 FROM admins WHERE user_id = ?", (user_id,)).fetchone()
        return row is not None


def get_all_user_ids() -> list[int]:
    with closing(db_connect()) as conn:
        rows = conn.execute("SELECT user_id FROM users ORDER BY user_id ASC").fetchall()
        return [r["user_id"] for r in rows]


def add_channel(channel_id: str, invite_link: str):
    with closing(db_connect()) as conn:
        conn.execute("""
            INSERT OR REPLACE INTO channels (channel_id, invite_link)
            VALUES (?, ?)
        """, (channel_id.strip(), invite_link.strip()))
        conn.commit()


def remove_channel(channel_id: str) -> int:
    with closing(db_connect()) as conn:
        cur = conn.execute("DELETE FROM channels WHERE channel_id = ?", (channel_id.strip(),))
        conn.commit()
        return cur.rowcount


def get_channels():
    with closing(db_connect()) as conn:
        return conn.execute("SELECT * FROM channels ORDER BY id ASC").fetchall()


def ensure_genre(name: str):
    g = normalize_text(name)
    if not g:
        return
    with closing(db_connect()) as conn:
        conn.execute("INSERT OR IGNORE INTO genres (name) VALUES (?)", (g,))
        conn.commit()


def list_genres() -> list[str]:
    with closing(db_connect()) as conn:
        rows = conn.execute("SELECT name FROM genres ORDER BY name ASC").fetchall()
        return [r["name"] for r in rows]


def add_movie(
    code: str,
    title: str,
    genre: str,
    description: str,
    file_id: str,
    media_type: str,
    source_chat_id: Optional[str],
    source_message_id: Optional[int],
    caption_template: str,
    added_by: int,
):
    code = normalize_code(code)
    genre = normalize_text(genre)
    ensure_genre(genre)

    with closing(db_connect()) as conn:
        conn.execute("""
            INSERT INTO movies (
                code, title, genre, description, file_id, media_type,
                source_chat_id, source_message_id, caption_template, added_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            code,
            title.strip(),
            genre,
            description.strip(),
            file_id,
            media_type,
            source_chat_id,
            source_message_id,
            caption_template.strip(),
            added_by,
        ))
        conn.commit()


def update_movie_field(movie_id: int, field: str, value):
    allowed = {"code", "title", "genre", "description"}
    if field not in allowed:
        raise ValueError("Ruxsat etilmagan maydon")

    if field == "code":
        value = normalize_code(str(value))
    elif field == "genre":
        value = normalize_text(str(value))
        ensure_genre(value)

    with closing(db_connect()) as conn:
        conn.execute(f"UPDATE movies SET {field} = ? WHERE id = ?", (value, movie_id))
        conn.commit()


def delete_movie(movie_id: int) -> int:
    with closing(db_connect()) as conn:
        cur = conn.execute("DELETE FROM movies WHERE id = ?", (movie_id,))
        conn.commit()
        return cur.rowcount


def get_movie_by_id(movie_id: int):
    with closing(db_connect()) as conn:
        return conn.execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone()


def get_movie_by_code(code: str):
    with closing(db_connect()) as conn:
        return conn.execute(
            "SELECT * FROM movies WHERE code = ?",
            (normalize_code(code),),
        ).fetchone()


def search_movies_by_title(query: str, offset: int = 0, limit: int = DEFAULT_PAGE_SIZE):
    q = f"%{normalize_text(query)}%"
    with closing(db_connect()) as conn:
        return conn.execute("""
            SELECT * FROM movies
            WHERE lower(title) LIKE ?
            ORDER BY views DESC, title COLLATE NOCASE ASC
            LIMIT ? OFFSET ?
        """, (q, limit, offset)).fetchall()


def count_movies_by_title(query: str) -> int:
    q = f"%{normalize_text(query)}%"
    with closing(db_connect()) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM movies WHERE lower(title) LIKE ?",
            (q,),
        ).fetchone()
        return row["c"]


def get_movies_by_genre(genre: str, offset: int = 0, limit: int = DEFAULT_PAGE_SIZE):
    with closing(db_connect()) as conn:
        return conn.execute("""
            SELECT * FROM movies
            WHERE genre = ?
            ORDER BY views DESC, title COLLATE NOCASE ASC
            LIMIT ? OFFSET ?
        """, (normalize_text(genre), limit, offset)).fetchall()


def count_movies_by_genre(genre: str) -> int:
    with closing(db_connect()) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM movies WHERE genre = ?",
            (normalize_text(genre),),
        ).fetchone()
        return row["c"]


def get_top_movies(limit: int = 10, offset: int = 0):
    with closing(db_connect()) as conn:
        return conn.execute("""
            SELECT * FROM movies
            ORDER BY views DESC, added_at DESC
            LIMIT ? OFFSET ?
        """, (limit, offset)).fetchall()


def count_movies() -> int:
    with closing(db_connect()) as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM movies").fetchone()
        return row["c"]


def increment_view(user_id: int, movie_id: int):
    with closing(db_connect()) as conn:
        conn.execute("UPDATE movies SET views = views + 1 WHERE id = ?", (movie_id,))
        conn.execute(
            "INSERT INTO movie_views (user_id, movie_id) VALUES (?, ?)",
            (user_id, movie_id),
        )
        conn.commit()


def get_stats():
    with closing(db_connect()) as conn:
        users = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        movies = conn.execute("SELECT COUNT(*) AS c FROM movies").fetchone()["c"]
        views = conn.execute("SELECT COUNT(*) AS c FROM movie_views").fetchone()["c"]
        channels = conn.execute("SELECT COUNT(*) AS c FROM channels").fetchone()["c"]
        return users, movies, views, channels


def normalize_text(text: str) -> str:
    return " ".join(text.strip().lower().split())


def normalize_code(code: str) -> str:
    return "".join(code.strip().lower().split())


def escape_html(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def is_valid_code(code: str) -> bool:
    code = normalize_code(code)
    return 1 <= len(code) <= 40 and code.replace("_", "a").replace("-", "a").isalnum()


def is_valid_channel_id(channel_id: str) -> bool:
    channel_id = channel_id.strip()
    return channel_id.startswith("@") or channel_id.startswith("-100")


def main_menu_kb(is_admin_user: bool = False):
    kb = InlineKeyboardBuilder()
    kb.button(text="🎬 Kod orqali qidirish", callback_data="menu:code")
    kb.button(text="🔎 Nom orqali qidirish", callback_data="menu:title")
    kb.button(text="🎭 Janr bo‘yicha", callback_data="menu:genre")
    kb.button(text="🔥 Eng ko‘p ko‘rilgan", callback_data="menu:top:0")
    if is_admin_user:
        kb.button(text="👤 Admin panel", callback_data="menu:admin")
    kb.adjust(1)
    return kb.as_markup()


def admin_menu_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Kino qo‘shish", callback_data="admin:add_movie")
    kb.button(text="📝 Kino tahrirlash", callback_data="admin:edit_lookup")
    kb.button(text="🗑 Kino o‘chirish", callback_data="admin:delete_lookup")
    kb.button(text="📢 Broadcast", callback_data="admin:broadcast")
    kb.button(text="📊 Statistika", callback_data="admin:stats")
    kb.button(text="📡 Kanallar", callback_data="admin:channels")
    kb.button(text="⬅️ Orqaga", callback_data="back:main")
    kb.adjust(1)
    return kb.as_markup()


def channels_menu_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Kanal qo‘shish", callback_data="admin:add_channel")
    kb.button(text="➖ Kanal o‘chirish", callback_data="admin:remove_channel")
    kb.button(text="📋 Kanallar ro‘yxati", callback_data="admin:list_channels")
    kb.button(text="⬅️ Orqaga", callback_data="menu:admin")
    kb.adjust(1)
    return kb.as_markup()


def required_sub_kb(channels):
    rows = []
    for ch in channels:
        rows.append([InlineKeyboardButton(text="📢 Obuna bo‘lish", url=ch["invite_link"])])
    rows.append([InlineKeyboardButton(text="✅ Tekshirish", callback_data="subs:check")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def movie_list_kb(rows, prefix: str, query: str, page: int, total: int, page_size: int = DEFAULT_PAGE_SIZE):
    kb = InlineKeyboardBuilder()
    for row in rows:
        kb.button(text=f"🎬 {row['title']} | {row['code']}", callback_data=f"movie:show:{row['id']}")
    kb.adjust(1)

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"{prefix}:{query}:{page-1}"))
    if (page + 1) * page_size < total:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"{prefix}:{query}:{page+1}"))
    if nav:
        kb.row(*nav)

    kb.button(text="⬅️ Bosh menyu", callback_data="back:main")
    kb.adjust(1)
    return kb.as_markup()


def top_list_kb(rows, page: int, total: int, page_size: int = DEFAULT_PAGE_SIZE):
    kb = InlineKeyboardBuilder()
    for idx, row in enumerate(rows, start=page * page_size + 1):
        kb.button(text=f"{idx}. {row['title']} ({row['views']})", callback_data=f"movie:show:{row['id']}")
    kb.adjust(1)

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"menu:top:{page-1}"))
    if (page + 1) * page_size < total:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"menu:top:{page+1}"))
    if nav:
        kb.row(*nav)

    kb.button(text="⬅️ Bosh menyu", callback_data="back:main")
    kb.adjust(1)
    return kb.as_markup()


def edit_movie_kb(movie_id: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="🆔 Kod", callback_data=f"edit:field:{movie_id}:code")
    kb.button(text="📌 Nomi", callback_data=f"edit:field:{movie_id}:title")
    kb.button(text="🎭 Janr", callback_data=f"edit:field:{movie_id}:genre")
    kb.button(text="📝 Tavsif", callback_data=f"edit:field:{movie_id}:description")
    kb.button(text="🗑 O‘chirish", callback_data=f"delete:confirm:{movie_id}")
    kb.button(text="⬅️ Admin panel", callback_data="menu:admin")
    kb.adjust(2, 2, 1, 1)
    return kb.as_markup()


def format_movie_caption(movie) -> str:
    title = escape_html(movie["title"])
    genre = escape_html(movie["genre"])
    code = escape_html(movie["code"])
    desc = escape_html(movie["description"] or "")
    extra = escape_html(movie["caption_template"] or "")
    parts = [
        f"🎬 <b>{title}</b>",
        f"🆔 Kod: <code>{code}</code>",
        f"🎭 Janr: {genre}",
        f"👁 Ko‘rishlar: {movie['views'] + 1}",
    ]
    if desc:
        parts.append("")
        parts.append(desc)
    if extra:
        parts.append("")
        parts.append(extra)
    return "\n".join(parts)


async def check_subscription(bot: Bot, user_id: int):
    channels = get_channels()
    if not channels:
        return True, []

    failed = []

    for ch in channels:
        channel_id = ch["channel_id"].strip()

        try:
            member = await bot.get_chat_member(channel_id, user_id)

            allowed_statuses = {
                ChatMemberStatus.MEMBER,
                ChatMemberStatus.ADMINISTRATOR,
                ChatMemberStatus.CREATOR,
                ChatMemberStatus.RESTRICTED,
            }

            if member.status not in allowed_statuses:
                failed.append(ch)

        except TelegramBadRequest as e:
            print(f"[SUB CHECK ERROR] channel={channel_id} user={user_id} error={e}")
            failed.append(ch)

        except TelegramForbiddenError as e:
            print(f"[SUB CHECK FORBIDDEN] channel={channel_id} user={user_id} error={e}")
            failed.append(ch)

        except Exception as e:
            print(f"[SUB CHECK UNKNOWN] channel={channel_id} user={user_id} error={e}")
            failed.append(ch)

    return len(failed) == 0, failed


async def ensure_subscribed_message(target: Message | CallbackQuery, bot: Bot, user_id: int) -> bool:
    ok, missing = await check_subscription(bot, user_id)
    if ok:
        return True

    text = "Botdan foydalanish uchun avval quyidagi kanallarga obuna bo‘ling:"
    if isinstance(target, CallbackQuery):
        await target.message.answer(text, reply_markup=required_sub_kb(missing))
        await target.answer()
    else:
        await target.answer(text, reply_markup=required_sub_kb(missing))
    return False


async def send_movie_message(target: Message | CallbackQuery, movie):
    caption = format_movie_caption(movie)

    try:
        if movie["source_chat_id"] and movie["source_message_id"]:
            if isinstance(target, CallbackQuery):
                await target.message.bot.copy_message(
                    chat_id=target.message.chat.id,
                    from_chat_id=movie["source_chat_id"],
                    message_id=movie["source_message_id"],
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                )
            else:
                await target.bot.copy_message(
                    chat_id=target.chat.id,
                    from_chat_id=movie["source_chat_id"],
                    message_id=movie["source_message_id"],
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                )
            return
    except Exception:
        pass

    media_type = (movie["media_type"] or "video").lower()
    if isinstance(target, CallbackQuery):
        if media_type == "document":
            await target.message.answer_document(document=movie["file_id"], caption=caption)
        else:
            await target.message.answer_video(video=movie["file_id"], caption=caption)
    else:
        if media_type == "document":
            await target.answer_document(document=movie["file_id"], caption=caption)
        else:
            await target.answer_video(video=movie["file_id"], caption=caption)


class AddMovieState(StatesGroup):
    code = State()
    title = State()
    genre = State()
    description = State()
    video = State()


class SearchState(StatesGroup):
    title = State()
    genre = State()


class BroadcastState(StatesGroup):
    text = State()


class ChannelState(StatesGroup):
    add = State()
    remove = State()


class EditLookupState(StatesGroup):
    code = State()


class EditValueState(StatesGroup):
    value = State()


@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot):
    add_user(message.from_user.id, message.from_user.full_name, message.from_user.username)
    if not await ensure_subscribed_message(message, bot, message.from_user.id):
        return

    await message.answer(
        f"Assalomu alaykum, <b>{escape_html(message.from_user.full_name)}</b>!\n\nKerakli bo‘limni tanlang:",
        reply_markup=main_menu_kb(is_admin(message.from_user.id)),
    )


@router.message(Command("help"))
async def cmd_help(message: Message):
    text = (
        "<b>Foydalanish usuli</b>\n\n"
        "• Kod yuborsangiz bot kino topadi\n"
        "• Yoki menyudan nom/janr bo‘yicha qidiring\n"
        "• Adminlar /admin orqali panelga kiradi\n\n"
        "<b>Admin buyruqlari</b>\n"
        "/addchannel @kanal https://t.me/kanal_link\n"
        "/removechannel @kanal\n"
        "/checksubs\n"
        "/admin"
    )
    await message.answer(text)


@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("Siz admin emassiz.")
        return
    await message.answer("Admin panel", reply_markup=admin_menu_kb())


@router.callback_query(F.data == "back:main")
async def back_main(callback: CallbackQuery):
    await callback.message.answer("Bosh menyu:", reply_markup=main_menu_kb(is_admin(callback.from_user.id)))
    await callback.answer()


@router.callback_query(F.data == "menu:admin")
async def open_admin_menu(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return
    await callback.message.answer("Admin panel", reply_markup=admin_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "subs:check")
async def cb_subs_check(callback: CallbackQuery, bot: Bot):
    ok, missing = await check_subscription(bot, callback.from_user.id)
    if ok:
        await callback.message.answer(
            "Obuna tasdiqlandi ✅",
            reply_markup=main_menu_kb(is_admin(callback.from_user.id)),
        )
    else:
        await callback.message.answer(
            "Hali barcha kanallarga obuna bo‘lmagansiz.",
            reply_markup=required_sub_kb(missing),
        )
    await callback.answer()


@router.callback_query(F.data == "menu:code")
async def menu_code(callback: CallbackQuery):
    await callback.message.answer("Kino kodini yuboring. Masalan: <code>kino101</code>")
    await callback.answer()


@router.message(StateFilter(None), F.text)
async def text_router(message: Message, bot: Bot):
    text = message.text.strip()
    normalized = normalize_code(text)

    if len(normalized) > 40:
        return

    if not await ensure_subscribed_message(message, bot, message.from_user.id):
        return

    movie = get_movie_by_code(normalized)
    if not movie:
        if 1 <= len(normalized) <= 40:
            await message.answer("Bunday kodli kino topilmadi.")
        return

    increment_view(message.from_user.id, movie["id"])
    fresh_movie = get_movie_by_id(movie["id"])
    try:
        await send_movie_message(message, fresh_movie)
    except (TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError, Exception):
        await message.answer(
            "Kinoni yuborishda xatolik bo‘ldi. Bu odatda fayl turi noto‘g‘ri saqlanganda yoki manba xabar o‘chirilganda yuz beradi."
        )


@router.callback_query(F.data == "menu:title")
async def menu_title(callback: CallbackQuery, state: FSMContext):
    await state.set_state(SearchState.title)
    await callback.message.answer("Kino nomini yuboring:")
    await callback.answer()


@router.message(SearchState.title)
async def search_title_input(message: Message, state: FSMContext, bot: Bot):
    if not await ensure_subscribed_message(message, bot, message.from_user.id):
        return
    if not message.text:
        await message.answer("Kino nomini matn ko‘rinishida yuboring.")
        return

    query = message.text.strip()
    await state.clear()

    total = count_movies_by_title(query)
    rows = search_movies_by_title(query, 0, DEFAULT_PAGE_SIZE)
    if not rows:
        await message.answer("Bu nom bo‘yicha kino topilmadi.")
        return

    await message.answer(
        f"<b>Topilgan kinolar:</b> {total} ta",
        reply_markup=movie_list_kb(rows, "titlepage", query, 0, total),
    )


@router.callback_query(F.data.startswith("titlepage:"))
async def title_page(callback: CallbackQuery, bot: Bot):
    if not await ensure_subscribed_message(callback, bot, callback.from_user.id):
        return

    _, query, page = callback.data.split(":", 2)
    page = int(page)
    total = count_movies_by_title(query)
    rows = search_movies_by_title(query, page * DEFAULT_PAGE_SIZE, DEFAULT_PAGE_SIZE)
    await callback.message.answer(
        f"<b>Topilgan kinolar:</b> {total} ta",
        reply_markup=movie_list_kb(rows, "titlepage", query, page, total),
    )
    await callback.answer()


@router.callback_query(F.data == "menu:genre")
async def menu_genre(callback: CallbackQuery, state: FSMContext):
    genres = list_genres()
    if genres:
        kb = InlineKeyboardBuilder()
        for g in genres[:30]:
            kb.button(text=g.title(), callback_data=f"genrepick:{g}")
        kb.button(text="✍️ Qo‘lda yozish", callback_data="genre:manual")
        kb.button(text="⬅️ Bosh menyu", callback_data="back:main")
        kb.adjust(2)
        await callback.message.answer("Janr tanlang yoki qo‘lda yozing:", reply_markup=kb.as_markup())
    else:
        await state.set_state(SearchState.genre)
        await callback.message.answer("Janr yuboring. Masalan: drama, komediya, triller")
    await callback.answer()


@router.callback_query(F.data == "genre:manual")
async def genre_manual(callback: CallbackQuery, state: FSMContext):
    await state.set_state(SearchState.genre)
    await callback.message.answer("Janr yuboring:")
    await callback.answer()


@router.callback_query(F.data.startswith("genrepick:"))
async def genre_pick(callback: CallbackQuery, bot: Bot):
    if not await ensure_subscribed_message(callback, bot, callback.from_user.id):
        return
    genre = callback.data.split(":", 1)[1]
    total = count_movies_by_genre(genre)
    rows = get_movies_by_genre(genre, 0, DEFAULT_PAGE_SIZE)
    if not rows:
        await callback.message.answer("Bu janr bo‘yicha kino topilmadi.")
    else:
        await callback.message.answer(
            f"<b>{escape_html(genre.title())}</b> janridagi kinolar: {total} ta",
            reply_markup=movie_list_kb(rows, "genrepage", genre, 0, total),
        )
    await callback.answer()


@router.message(SearchState.genre)
async def search_genre_input(message: Message, state: FSMContext, bot: Bot):
    if not await ensure_subscribed_message(message, bot, message.from_user.id):
        return
    if not message.text:
        await message.answer("Janrni matn ko‘rinishida yuboring.")
        return

    genre = normalize_text(message.text)
    await state.clear()
    total = count_movies_by_genre(genre)
    rows = get_movies_by_genre(genre, 0, DEFAULT_PAGE_SIZE)

    if not rows:
        await message.answer("Bu janr bo‘yicha kino topilmadi.")
        return

    await message.answer(
        f"<b>{escape_html(genre.title())}</b> janridagi kinolar: {total} ta",
        reply_markup=movie_list_kb(rows, "genrepage", genre, 0, total),
    )


@router.callback_query(F.data.startswith("genrepage:"))
async def genre_page(callback: CallbackQuery, bot: Bot):
    if not await ensure_subscribed_message(callback, bot, callback.from_user.id):
        return

    _, genre, page = callback.data.split(":", 2)
    page = int(page)
    total = count_movies_by_genre(genre)
    rows = get_movies_by_genre(genre, page * DEFAULT_PAGE_SIZE, DEFAULT_PAGE_SIZE)
    await callback.message.answer(
        f"<b>{escape_html(genre.title())}</b> janridagi kinolar: {total} ta",
        reply_markup=movie_list_kb(rows, "genrepage", genre, page, total),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("menu:top:"))
async def menu_top(callback: CallbackQuery, bot: Bot):
    if not await ensure_subscribed_message(callback, bot, callback.from_user.id):
        return

    page = int(callback.data.split(":")[-1])
    total = count_movies()
    rows = get_top_movies(DEFAULT_PAGE_SIZE, page * DEFAULT_PAGE_SIZE)
    if not rows:
        await callback.message.answer("Hozircha kinolar yo‘q.")
    else:
        await callback.message.answer(
            "🔥 <b>Eng ko‘p ko‘rilgan kinolar</b>",
            reply_markup=top_list_kb(rows, page, total),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("movie:show:"))
async def show_movie(callback: CallbackQuery, bot: Bot):
    if not await ensure_subscribed_message(callback, bot, callback.from_user.id):
        return

    movie_id = int(callback.data.split(":")[-1])
    movie = get_movie_by_id(movie_id)
    if not movie:
        await callback.message.answer("Kino topilmadi.")
        await callback.answer()
        return

    increment_view(callback.from_user.id, movie_id)
    fresh_movie = get_movie_by_id(movie_id)
    try:
        await send_movie_message(callback, fresh_movie)
    except (TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError, Exception):
        await callback.message.answer("Kinoni yuborishda xatolik bo‘ldi. Fayl turi yoki manba xabarni tekshiring.")
    await callback.answer()


@router.callback_query(F.data == "admin:channels")
async def admin_channels(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return
    await callback.message.answer("Kanal boshqaruvi", reply_markup=channels_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "admin:add_channel")
async def admin_add_channel(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return
    await state.set_state(ChannelState.add)
    await callback.message.answer("Bitta qatorda yuboring:\n<code>@kanal_username https://t.me/kanal_link</code>")
    await callback.answer()


@router.message(ChannelState.add)
async def channel_add_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not message.text:
        await message.answer("Kanal ma’lumotini matn ko‘rinishida yuboring.")
        return

    parts = message.text.strip().split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Format noto‘g‘ri. Masalan:\n<code>@mychannel https://t.me/mychannel</code>")
        return

    channel_id, invite_link = parts[0], parts[1]

    if not is_valid_channel_id(channel_id):
        await message.answer(
            "Kanal ID noto‘g‘ri.\n\n"
            "To‘g‘ri format:\n"
            "<code>@kanal_username</code>\n"
            "yoki\n"
            "<code>-100xxxxxxxxxx</code>"
        )
        return

    add_channel(channel_id, invite_link)
    await state.clear()
    await message.answer("Kanal qo‘shildi ✅", reply_markup=channels_menu_kb())


@router.callback_query(F.data == "admin:remove_channel")
async def admin_remove_channel(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return
    await state.set_state(ChannelState.remove)
    await callback.message.answer("O‘chiriladigan kanal username yuboring. Masalan: <code>@mychannel</code>")
    await callback.answer()


@router.message(ChannelState.remove)
async def channel_remove_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not message.text:
        await message.answer("Kanal username ni matn ko‘rinishida yuboring.")
        return

    deleted = remove_channel(message.text.strip())
    await state.clear()
    if deleted:
        await message.answer("Kanal o‘chirildi ✅", reply_markup=channels_menu_kb())
    else:
        await message.answer("Bunday kanal topilmadi.", reply_markup=channels_menu_kb())


@router.callback_query(F.data == "admin:list_channels")
async def admin_list_channels(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return
    channels = get_channels()
    if not channels:
        text = "Kanallar hali qo‘shilmagan."
    else:
        text = "<b>Kanallar ro‘yxati</b>\n\n" + "\n".join(
            f"• {escape_html(ch['channel_id'])} — {escape_html(ch['invite_link'])}" for ch in channels
        )
    await callback.message.answer(text, reply_markup=channels_menu_kb())
    await callback.answer()


@router.message(Command("addchannel"))
async def command_add_channel(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("Siz admin emassiz.")
        return
    parts = message.text.split(maxsplit=2)
    if len(parts) != 3:
        await message.answer("Format: <code>/addchannel @kanal https://t.me/link</code>")
        return

    if not is_valid_channel_id(parts[1]):
        await message.answer("Kanal ID noto‘g‘ri. <code>@kanal_username</code> yoki <code>-100xxxxxxxxxx</code> yuboring.")
        return

    add_channel(parts[1], parts[2])
    await message.answer("Kanal qo‘shildi ✅")


@router.message(Command("removechannel"))
async def command_remove_channel(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("Siz admin emassiz.")
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Format: <code>/removechannel @kanal</code>")
        return
    deleted = remove_channel(parts[1])
    await message.answer("Kanal o‘chirildi ✅" if deleted else "Bunday kanal topilmadi.")


@router.message(Command("checksubs"))
async def checksubs_debug(message: Message, bot: Bot):
    if not is_admin(message.from_user.id):
        return

    channels = get_channels()
    if not channels:
        await message.answer("Kanallar yo‘q.")
        return

    lines = []
    for ch in channels:
        channel_id = ch["channel_id"]
        try:
            member = await bot.get_chat_member(channel_id, message.from_user.id)
            lines.append(f"{channel_id} -> {member.status}")
        except Exception as e:
            lines.append(f"{channel_id} -> ERROR: {e}")

    await message.answer("\n".join(lines))


@router.callback_query(F.data == "admin:add_movie")
async def admin_add_movie(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return
    await state.clear()
    await state.set_state(AddMovieState.code)
    await callback.message.answer("Kino kodini yuboring. Masalan: <code>kino101</code>")
    await callback.answer()


@router.message(AddMovieState.code)
async def add_movie_code_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not message.text:
        await message.answer("Kino kodi matn ko‘rinishida yuborilishi kerak. Masalan: <code>kino101</code>")
        return

    code = message.text.strip()
    if not is_valid_code(code):
        await message.answer("Kod noto‘g‘ri. Faqat harf, son, _ va - ishlating.")
        return
    if get_movie_by_code(code):
        await message.answer("Bu kod allaqachon mavjud. Boshqa kod yuboring.")
        return

    await state.update_data(code=normalize_code(code))
    await state.set_state(AddMovieState.title)
    await message.answer("Kino nomini yuboring:")


@router.message(AddMovieState.title)
async def add_movie_title_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not message.text:
        await message.answer("Kino nomini matn ko‘rinishida yuboring.")
        return

    title = message.text.strip()
    if len(title) < 1:
        await message.answer("Nom bo‘sh bo‘lmasin.")
        return

    await state.update_data(title=title)
    await state.set_state(AddMovieState.genre)
    await message.answer("Janr yuboring. Masalan: drama")


@router.message(AddMovieState.genre)
async def add_movie_genre_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not message.text:
        await message.answer("Janrni matn ko‘rinishida yuboring.")
        return

    genre = normalize_text(message.text)
    if len(genre) < 2:
        await message.answer("Janr juda qisqa.")
        return

    await state.update_data(genre=genre)
    await state.set_state(AddMovieState.description)
    await message.answer("Qisqa tavsif yuboring. Kerak bo‘lmasa <code>-</code> yuboring.")


@router.message(AddMovieState.description)
async def add_movie_desc_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not message.text:
        await message.answer("Tavsifni matn ko‘rinishida yuboring yoki <code>-</code> yuboring.")
        return

    desc = "" if message.text.strip() == "-" else message.text.strip()
    await state.update_data(description=desc)
    await state.set_state(AddMovieState.video)
    await message.answer(
        "Endi kino videosini yuboring.\n\n"
        "Tavsiya: kinoni private kanalga tashlab, o‘sha yerdan botga forward qiling yoki bevosita yuboring."
    )


@router.message(AddMovieState.video, F.content_type.in_({ContentType.VIDEO, ContentType.DOCUMENT}))
async def add_movie_video_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    data = await state.get_data()

    file_id = None
    media_type = "video"

    if message.video:
        file_id = message.video.file_id
        media_type = "video"
    elif message.document and (message.document.mime_type or "").startswith("video/"):
        file_id = message.document.file_id
        media_type = "document"
    elif message.document:
        file_id = message.document.file_id
        media_type = "document"

    if not file_id:
        await message.answer("Video yoki video hujjat yuboring.")
        return

    source_chat_id = str(message.chat.id)
    source_message_id = message.message_id

    try:
        add_movie(
            code=data["code"],
            title=data["title"],
            genre=data["genre"],
            description=data["description"],
            file_id=file_id,
            media_type=media_type,
            source_chat_id=source_chat_id,
            source_message_id=source_message_id,
            caption_template="",
            added_by=message.from_user.id,
        )
        await message.answer(
            "Kino muvaffaqiyatli qo‘shildi ✅\n\n"
            f"📦 Turi: {'document' if media_type == 'document' else 'video'}\n"
            f"🆔 Kod: <code>{escape_html(data['code'])}</code>\n"
            f"📌 Nomi: {escape_html(data['title'])}\n"
            f"🎭 Janr: {escape_html(data['genre'])}",
            reply_markup=admin_menu_kb(),
        )
    except sqlite3.IntegrityError:
        await message.answer("Bu kod allaqachon bazada bor.")
    finally:
        await state.clear()


@router.callback_query(F.data == "admin:edit_lookup")
async def admin_edit_lookup(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return
    await state.set_state(EditLookupState.code)
    await state.update_data(mode="edit")
    await callback.message.answer("Tahrir qilinadigan kino kodini yuboring:")
    await callback.answer()


@router.callback_query(F.data == "admin:delete_lookup")
async def admin_delete_lookup(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return
    await state.set_state(EditLookupState.code)
    await state.update_data(mode="delete")
    await callback.message.answer("O‘chiriladigan kino kodini yuboring:")
    await callback.answer()


@router.message(EditLookupState.code)
async def edit_lookup_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not message.text:
        await message.answer("Kino kodini matn ko‘rinishida yuboring.")
        return

    movie = get_movie_by_code(message.text)
    if not movie:
        await message.answer("Bunday kodli kino topilmadi.")
        return

    data = await state.get_data()
    mode = data.get("mode")
    await state.clear()

    info = (
        f"🎬 <b>{escape_html(movie['title'])}</b>\n"
        f"🆔 <code>{escape_html(movie['code'])}</code>\n"
        f"🎭 {escape_html(movie['genre'])}\n"
        f"👁 {movie['views']}"
    )
    if mode == "delete":
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✅ Ha, o‘chirish", callback_data=f"delete:confirm:{movie['id']}")],
                [InlineKeyboardButton(text="❌ Bekor qilish", callback_data="menu:admin")],
            ]
        )
        await message.answer(info + "\n\nShuni o‘chirasizmi?", reply_markup=kb)
    else:
        await message.answer(info + "\n\nTahrir maydonini tanlang:", reply_markup=edit_movie_kb(movie["id"]))


@router.callback_query(F.data.startswith("edit:field:"))
async def edit_field_pick(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return

    _, _, _, movie_id, field = callback.data.split(":")
    movie_id = int(movie_id)
    movie = get_movie_by_id(movie_id)
    if not movie:
        await callback.message.answer("Kino topilmadi.")
        await callback.answer()
        return

    await state.set_state(EditValueState.value)
    await state.update_data(movie_id=movie_id, field=field)

    field_names = {
        "code": "yangi kod",
        "title": "yangi nom",
        "genre": "yangi janr",
        "description": "yangi tavsif",
    }
    await callback.message.answer(f"{field_names[field].title()} yuboring:")
    await callback.answer()


@router.message(EditValueState.value)
async def edit_value_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not message.text:
        await message.answer("Yangi qiymatni matn ko‘rinishida yuboring.")
        return

    data = await state.get_data()
    movie_id = int(data["movie_id"])
    field = data["field"]
    value = message.text.strip()

    if field == "code":
        if not is_valid_code(value):
            await message.answer("Kod noto‘g‘ri.")
            return
        other = get_movie_by_code(value)
        if other and other["id"] != movie_id:
            await message.answer("Bu kod boshqa kinoda ishlatilgan.")
            return
    elif field == "genre":
        if len(normalize_text(value)) < 2:
            await message.answer("Janr noto‘g‘ri.")
            return
    elif field == "title":
        if len(value) < 1:
            await message.answer("Nom bo‘sh bo‘lmasin.")
            return

    update_movie_field(movie_id, field, value)
    movie = get_movie_by_id(movie_id)
    await state.clear()
    await message.answer(
        "Yangilandi ✅\n\n"
        f"🎬 <b>{escape_html(movie['title'])}</b>\n"
        f"🆔 <code>{escape_html(movie['code'])}</code>\n"
        f"🎭 {escape_html(movie['genre'])}\n"
        f"👁 {movie['views']}",
        reply_markup=edit_movie_kb(movie_id),
    )


@router.callback_query(F.data.startswith("delete:confirm:"))
async def delete_confirm(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return

    movie_id = int(callback.data.split(":")[-1])
    movie = get_movie_by_id(movie_id)
    if not movie:
        await callback.message.answer("Kino topilmadi.")
    else:
        delete_movie(movie_id)
        await callback.message.answer(
            f"O‘chirildi ✅\n\n🎬 {escape_html(movie['title'])}\n🆔 <code>{escape_html(movie['code'])}</code>",
            reply_markup=admin_menu_kb(),
        )
    await callback.answer()


@router.callback_query(F.data == "admin:broadcast")
async def admin_broadcast(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return
    await state.set_state(BroadcastState.text)
    await callback.message.answer("Barchaga yuboriladigan xabarni yuboring:")
    await callback.answer()


@router.message(BroadcastState.text)
async def broadcast_input(message: Message, state: FSMContext, bot: Bot):
    if not is_admin(message.from_user.id):
        return
    if not (message.text or message.html_text):
        await message.answer("Broadcast uchun matn yuboring.")
        return

    text = message.html_text or message.text or ""
    user_ids = get_all_user_ids()
    sent = 0
    failed = 0

    with closing(db_connect()) as conn:
        cur = conn.execute("INSERT INTO broadcasts (text) VALUES (?)", (text,))
        broadcast_id = cur.lastrowid
        conn.commit()

    await message.answer(f"Broadcast boshlandi. Jami foydalanuvchi: {len(user_ids)}")

    for user_id in user_ids:
        try:
            await bot.send_message(user_id, text)
            sent += 1
        except (TelegramForbiddenError, TelegramBadRequest, Exception):
            failed += 1

    with closing(db_connect()) as conn:
        conn.execute(
            "UPDATE broadcasts SET sent_count = ?, failed_count = ? WHERE id = ?",
            (sent, failed, broadcast_id),
        )
        conn.commit()

    await state.clear()
    await message.answer(
        f"Broadcast tugadi ✅\n\nYuborildi: {sent}\nXato: {failed}",
        reply_markup=admin_menu_kb(),
    )


@router.callback_query(F.data == "admin:stats")
async def admin_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q", show_alert=True)
        return
    users, movies, views, channels = get_stats()
    await callback.message.answer(
        "📊 <b>Statistika</b>\n\n"
        f"👥 Foydalanuvchilar: {users}\n"
        f"🎬 Kinolar: {movies}\n"
        f"👁 Umumiy ko‘rishlar: {views}\n"
        f"📡 Majburiy obuna kanallari: {channels}",
        reply_markup=admin_menu_kb(),
    )
    await callback.answer()


@router.message(F.content_type.in_({ContentType.VIDEO, ContentType.DOCUMENT}))
async def media_fallback(message: Message, state: FSMContext):
    current_state = await state.get_state()
    if current_state == AddMovieState.video.state:
        return
    if is_admin(message.from_user.id):
        await message.answer("Agar kino qo‘shmoqchi bo‘lsangiz, avval admin paneldan <b>Kino qo‘shish</b> ni bosing.")


async def main():
    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN topilmadi. Environment variable qo'ying.")

    init_db()
    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
