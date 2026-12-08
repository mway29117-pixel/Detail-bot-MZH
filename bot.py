import os
import re
import sqlite3
import logging
from datetime import datetime

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, KeyboardButton
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ConversationHandler, ContextTypes, filters
)

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}
DB_PATH = os.getenv("DB_PATH", "details.sqlite3")

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO
)
log = logging.getLogger(__name__)

ADD_CODE, ADD_FIELDS, EDIT_CODE, EDIT_FIELDS = range(4)

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS details (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL,
            gauge TEXT NOT NULL DEFAULT '',
            imr_plus TEXT NOT NULL DEFAULT '',
            imr_minus TEXT NOT NULL DEFAULT '',
            per_turn TEXT NOT NULL DEFAULT '',
            per_tooth TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """)
        c.execute("""
        CREATE TABLE IF NOT EXISTS proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """)
        c.execute("""
        CREATE TABLE IF NOT EXISTS favorites (
            user_id INTEGER NOT NULL,
            detail_id INTEGER NOT NULL,
            PRIMARY KEY(user_id, detail_id)
        )
        """)
        c.execute("""
        CREATE TABLE IF NOT EXISTS searches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            query TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """)

def norm(s):
    return re.sub(r"\s+", "", s).casefold().replace("ё", "е")

def get_matches(query):
    q = norm(query)
    with db() as c:
        rows = c.execute("SELECT * FROM details ORDER BY code").fetchall()
    # First prioritize exact/full suffix matches, then partial matches.
    exact = [r for r in rows if norm(r["code"]) == q or norm(r["code"]).endswith(q)]
    partial = [r for r in rows if q in norm(r["code"]) and r not in exact]
    return exact + partial

def parse_proposal(payload):
    labels = {
        "номер детали": "code",
        "допуск по зубомеру": "gauge",
        "имр верхнее": "imr_plus",
        "имр+": "imr_plus",
        "имр нижнее": "imr_minus",
        "имр-": "imr_minus",
        "за оборот": "per_turn",
        "на 1 зубе": "per_tooth",
    }
    out = {}
    for line in payload.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().casefold()
        if key in labels:
            out[labels[key]] = value.strip()
    # Also accept compact IMR line: "Отклонение ИМР: +... / -..."
    for line in payload.splitlines():
        if line.strip().casefold().startswith("отклонение имр:"):
            vals = re.findall(r"[+−-]\\s*\\d+[.,]\\d+", line)
            if len(vals) >= 2:
                out["imr_plus"], out["imr_minus"] = vals[0].replace(" ", ""), vals[1].replace(" ", "")
    required = ["code", "gauge", "imr_plus", "imr_minus", "per_turn", "per_tooth"]
    return [out.get(k, "") for k in required] if all(out.get(k) for k in required) else None

def card(r):
    def val(v):
        return v if v else "не указано"
    return (
        "━━━━━━━━━━━━━━━━━━\n"
        "⚙️ <b>КАРТОЧКА ДЕТАЛИ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"🔩 <b>Номер детали</b>\n<code>{r['code']}</code>\n\n"
        "📏 <b>ДОПУСК ПО ЗУБОМЕРУ</b>\n"
        f"{val(r['gauge'])}\n\n"
        "📊 <b>ОТКЛОНЕНИЕ ИМР</b>\n"
        f"Верхнее: <b>{val(r['imr_plus'])}</b>\n"
        f"Нижнее: <b>{val(r['imr_minus'])}</b>\n\n"
        "⚙️ <b>ЗА ОБОРОТ</b>\n"
        f"{val(r['per_turn'])}\n\n"
        "🔹 <b>НА 1 ЗУБЕ</b>\n"
        f"{val(r['per_tooth'])}\n"
        "━━━━━━━━━━━━━━━━━━"
    )

def main_keyboard(user_id):
    rows = [
        [KeyboardButton("🔍 Найти деталь"), KeyboardButton("➕ Предложить деталь")],
        [KeyboardButton("⭐ Избранное"), KeyboardButton("🕘 История")]
    ]
    if user_id in ADMIN_IDS:
        rows.append([KeyboardButton("🛠 Панель администратора")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    await update.message.reply_text(
        "⚙️ <b>СПРАВОЧНИК ДЕТАЛЕЙ</b>\n\n"
        "Отправь последние символы номера детали или полный номер.\n"
        "Например: <code>28А</code> или <code>5336-028А</code>.\n\n"
        "Новая деталь отправляется администратору на подтверждение.",
        parse_mode="HTML",
        reply_markup=main_keyboard(uid)
    )

async def search_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.pop("_skip_search", False):
        return
    text = update.message.text.strip()
    if text in {"🔍 Найти деталь", "➕ Предложить деталь", "⭐ Избранное",
                "🕘 История", "🛠 Панель администратора"}:
        if text == "🔍 Найти деталь":
            await update.message.reply_text("Введи номер или последние символы детали.")
        elif text == "➕ Предложить деталь":
            await update.message.reply_text(
                "Чтобы предложить деталь, отправь данные одним сообщением в формате:\n\n"
                "Номер детали: 5336-028А\n"
                "Допуск по зубомеру: 35.00-34.90 мм (34.95 средний)\n"
                "Отклонение ИМР: +0,036 / -0,180\n"
                "За оборот: 0,071\n"
                "На 1 зубе: 0,036"
            )
            context.user_data["await_proposal"] = True
        elif text == "⭐ Избранное":
            await show_favorites(update, context)
        elif text == "🕘 История":
            await show_history(update, context)
        elif text == "🛠 Панель администратора":
            await admin_panel(update, context)
        return

    if context.user_data.pop("await_proposal", False):
        uid = update.effective_user.id
        username = update.effective_user.username or ""
        with db() as c:
            cur = c.execute(
                "INSERT INTO proposals(user_id,username,payload,created_at) VALUES(?,?,?,?)",
                (uid, username, text, datetime.utcnow().isoformat())
            )
            pid = cur.lastrowid
        for aid in ADMIN_IDS:
            try:
                await context.bot.send_message(
                    aid,
                    f"🆕 <b>Новое предложение #{pid}</b>\nОт: {uid} @{username or 'нет'}\n\n"
                    f"<pre>{text}</pre>",
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("✅ Принять", callback_data=f"proposal:accept:{pid}"),
                        InlineKeyboardButton("❌ Отклонить", callback_data=f"proposal:reject:{pid}")
                    ]])
                )
            except Exception:
                log.exception("Could not notify admin %s", aid)
        await update.message.reply_text("✅ Предложение отправлено администратору на проверку.")
        return

    with db() as c:
        c.execute("INSERT INTO searches(user_id,query,created_at) VALUES(?,?,?)",
                  (update.effective_user.id, text, datetime.utcnow().isoformat()))
    matches = get_matches(text)
    if not matches:
        await update.message.reply_text("Ничего не найдено. Проверь номер или предложи добавить деталь.")
    elif len(matches) == 1:
        r = matches[0]
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("⭐ В избранное", callback_data=f"fav:add:{r['id']}")
        ]])
        await update.message.reply_text(card(r), parse_mode="HTML", reply_markup=kb)
    else:
        buttons = [
            [InlineKeyboardButton(r["code"], callback_data=f"detail:{r['id']}")]
            for r in matches[:20]
        ]
        await update.message.reply_text(
            f"Найдено совпадений: {len(matches)}. Выбери нужную деталь:",
            reply_markup=InlineKeyboardMarkup(buttons)
        )

async def callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data.split(":")
    if data[0] == "detail":
        with db() as c:
            r = c.execute("SELECT * FROM details WHERE id=?", (int(data[1]),)).fetchone()
        if r:
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("⭐ В избранное", callback_data=f"fav:add:{r['id']}")
            ]])
            await q.message.reply_text(card(r), parse_mode="HTML", reply_markup=kb)
    elif data[0] == "fav" and data[1] == "add":
        with db() as c:
            c.execute("INSERT OR IGNORE INTO favorites(user_id,detail_id) VALUES(?,?)",
                      (q.from_user.id, int(data[2])))
        await q.message.reply_text("⭐ Добавлено в избранное.")
    elif data[0] == "proposal" and q.from_user.id in ADMIN_IDS:
        pid = int(data[2])
        with db() as c:
            p = c.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
            if not p:
                await q.message.reply_text("Предложение уже обработано или не найдено.")
                return
            if data[1] == "reject":
                c.execute("DELETE FROM proposals WHERE id=?", (pid,))
                await q.message.reply_text(f"Предложение #{pid} отклонено.")
                try:
                    await context.bot.send_message(p["user_id"], "Ваше предложение детали отклонено.")
                except Exception:
                    pass
            else:
                context.user_data["proposal_to_add"] = pid
                await q.message.reply_text(
                    f"Скопируй данные предложения #{pid} и отправь администратору в формате:\n"
                    "НОМЕР | ДОПУСК | ИМР+ | ИМР- | ЗА ОБОРОТ | НА 1 ЗУБЕ"
                )
    elif data[0] == "admin" and q.from_user.id in ADMIN_IDS:
        if data[1] == "add":
            context.user_data["admin_add"] = True
            await q.message.reply_text(
                "Отправь одну строку в формате:\n"
                "<code>5336-028А | 35.00-34.90 мм (34.95 средний) | +0,036 | -0,180 | 0,071 | 0,036</code>",
                parse_mode="HTML"
            )
        elif data[1] == "edit":
            context.user_data["admin_edit"] = True
            await q.message.reply_text("Введи полный номер детали или её окончание.")
        elif data[1] == "delete":
            context.user_data["admin_delete"] = True
            await q.message.reply_text("Введи полный номер детали для удаления.")

async def admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid not in ADMIN_IDS:
        return
    text = update.message.text.strip()
    if context.user_data.pop("admin_add", False):
        context.user_data["_skip_search"] = True
        parts = [x.strip() for x in text.split("|")]
        if len(parts) != 6:
            await update.message.reply_text("Нужно ровно 6 полей, разделённых символом |.")
            return
        now = datetime.utcnow().isoformat()
        with db() as c:
            c.execute("""INSERT INTO details(code,gauge,imr_plus,imr_minus,per_turn,per_tooth,created_at,updated_at)
                         VALUES(?,?,?,?,?,?,?,?)""", (*parts, now, now))
        await update.message.reply_text("✅ Деталь добавлена в справочник.")
    elif context.user_data.pop("admin_edit", False):
        context.user_data["_skip_search"] = True
        matches = get_matches(text)
        if not matches:
            await update.message.reply_text("Деталь не найдена.")
            return
        if len(matches) > 1:
            await update.message.reply_text("Найдено несколько деталей. Уточни номер до полного.")
            return
        r = matches[0]
        context.user_data["edit_id"] = r["id"]
        await update.message.reply_text(
            "Отправь новые значения одной строкой:\n"
            "<code>Допуск | ИМР+ | ИМР- | За оборот | На 1 зубе</code>\n\n"
            f"Текущая карточка:\n{card(r)}", parse_mode="HTML"
        )
        context.user_data["edit_values"] = True
    elif context.user_data.pop("edit_values", False):
        context.user_data["_skip_search"] = True
        parts = [x.strip() for x in text.split("|")]
        if len(parts) != 5:
            await update.message.reply_text("Нужно ровно 5 полей через |.")
            return
        with db() as c:
            c.execute("""UPDATE details SET gauge=?,imr_plus=?,imr_minus=?,per_turn=?,per_tooth=?,updated_at=?
                         WHERE id=?""", (*parts, datetime.utcnow().isoformat(), context.user_data.pop("edit_id")))
        await update.message.reply_text("✅ Параметры обновлены.")
    elif context.user_data.pop("admin_delete", False):
        context.user_data["_skip_search"] = True
        matches = get_matches(text)
        if len(matches) != 1:
            await update.message.reply_text("Найдено 0 или несколько совпадений. Введи полный номер.")
            return
        r = matches[0]
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("Да, удалить", callback_data=f"delete:yes:{r['id']}"),
            InlineKeyboardButton("Отмена", callback_data="delete:no:0")
        ]])
        await update.message.reply_text(f"Удалить деталь {r['code']}?", reply_markup=kb)
    elif context.user_data.pop("proposal_to_add", False):
        await update.message.reply_text("Для принятия предложения используй панель и добавь проверенные значения.")

async def delete_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.from_user.id not in ADMIN_IDS:
        return
    _, action, ident = q.data.split(":")
    if action == "yes":
        with db() as c:
            c.execute("DELETE FROM details WHERE id=?", (int(ident),))
            c.execute("DELETE FROM favorites WHERE detail_id=?", (int(ident),))
        await q.message.reply_text("🗑 Деталь удалена.")
    else:
        await q.message.reply_text("Удаление отменено.")

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        await update.message.reply_text("Нет доступа.")
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Добавить деталь", callback_data="admin:add")],
        [InlineKeyboardButton("✏️ Редактировать параметры", callback_data="admin:edit")],
        [InlineKeyboardButton("🗑 Удалить деталь", callback_data="admin:delete")]
    ])
    await update.message.reply_text("🛠 <b>ПАНЕЛЬ АДМИНИСТРАТОРА</b>", parse_mode="HTML", reply_markup=kb)

async def show_favorites(update, context):
    with db() as c:
        rows = c.execute("""SELECT d.* FROM details d JOIN favorites f ON d.id=f.detail_id
                            WHERE f.user_id=? ORDER BY d.code""",
                         (update.effective_user.id,)).fetchall()
    if not rows:
        await update.message.reply_text("Избранное пока пустое.")
        return
    await update.message.reply_text("⭐ Избранные детали:\n" + "\n".join("• " + r["code"] for r in rows))

async def show_history(update, context):
    with db() as c:
        rows = c.execute("SELECT query FROM searches WHERE user_id=? ORDER BY id DESC LIMIT 10",
                         (update.effective_user.id,)).fetchall()
    if not rows:
        await update.message.reply_text("История пока пустая.")
        return
    await update.message.reply_text("🕘 Последние запросы:\n" + "\n".join("• " + r["query"] for r in rows))

def main():
    if not TOKEN:
        raise RuntimeError("Укажи BOT_TOKEN в переменных окружения.")
    init_db()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(delete_callback, pattern=r"^delete:"))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, admin_text), group=0)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search_text), group=1)
    log.info("Bot started")
    app.run_polling()

if __name__ == "__main__":
    main()
