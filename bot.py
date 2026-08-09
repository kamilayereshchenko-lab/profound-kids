"""
Profound Kids — Telegram bot
Дзеркалить функціонал index.html (вчитель / учень / тест на рівень) і працює
з тією ж Firebase Realtime Database, що й вебдодаток, тож класи й учні
видно і на сайті, і в боті.

Запуск:
    pip install -r requirements.txt
    export BOT_TOKEN="токен від @BotFather"
    export FIREBASE_DB_URL="https://your-project-default-rtdb.region.firebasedatabase.app"
    python bot.py
"""

import asyncio
import hashlib
import logging
import os
import random
import time
from typing import Optional, Union

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
BOT_TOKEN = os.environ["BOT_TOKEN"]
FIREBASE_DB_URL = os.environ.get(
    "FIREBASE_DB_URL",
    "https://profound-kids-default-rtdb.europe-west1.firebasedatabase.app",
)

logging.basicConfig(level=logging.INFO)
router = Router()

# Per-user asyncio task for the level-test question timer.
active_timers: dict[int, asyncio.Task] = {}

Event = Union[Message, CallbackQuery]

# ---------------------------------------------------------------------------
# Helpers (mirror the JS helpers in index.html)
# ---------------------------------------------------------------------------
CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def gen_code() -> str:
    return "".join(random.choice(CODE_CHARS) for _ in range(6))


def uid() -> str:
    return "".join(random.choices("abcdefghijklmnopqrstuvwxyz0123456789", k=8))


def hash_secret(text: str) -> str:
    salted = "pk-salt-" + text
    return hashlib.sha256(salted.encode("utf-8")).hexdigest()


def slugify_id(s: str) -> str:
    s = (s or "").strip().lower()
    return "".join(ch for ch in s if ch.isalnum() or ch == "_")[:40]


def is_not_command(message: Message) -> bool:
    """True for plain text input (not a slash command) — used to keep
    /cancel etc. working while a text-collecting FSM state is active."""
    return bool(message.text) and not message.text.startswith("/")


def uid_of(event: Event) -> int:
    return event.from_user.id


async def reply(event: Event, text: str, kb: Optional[InlineKeyboardMarkup] = None):
    if isinstance(event, CallbackQuery):
        await event.message.answer(text, reply_markup=kb)
    else:
        await event.answer(text, reply_markup=kb)


async def end_flow(state: FSMContext):
    """Clear the current FSM step but keep session context (role/account/
    active class) — equivalent of returning to the dashboard."""
    data = await state.get_data()
    keep = {
        k: data[k]
        for k in ("role", "teacher_username", "class_code", "student_id", "student_name")
        if k in data
    }
    await state.set_data(keep)
    await state.set_state(None)


# ---------------------------------------------------------------------------
# Firebase REST storage (same endpoints/keys as the web app)
# ---------------------------------------------------------------------------
async def storage_get(key: str):
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{FIREBASE_DB_URL}/{key}.json") as resp:
                if resp.status != 200:
                    return None
                return await resp.json()
    except Exception:
        return None


async def storage_set(key: str, value) -> bool:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.put(f"{FIREBASE_DB_URL}/{key}.json", json=value) as resp:
                return resp.status == 200
    except Exception:
        return False


async def storage_delete(key: str) -> bool:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.delete(f"{FIREBASE_DB_URL}/{key}.json") as resp:
                return resp.status == 200
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Level-test data (ported from index.html)
# ---------------------------------------------------------------------------
AGE_GROUPS = [
    {"id": "6-8", "label": "🧸 6-8 років", "seconds": 45},
    {"id": "9-11", "label": "📘 9-11 років", "seconds": 35},
    {"id": "12-14", "label": "🎯 12-14 років", "seconds": 30},
    {"id": "15-17", "label": "🚀 15-17 років", "seconds": 30},
]

LEVEL_BANKS = {
    "6-8": [
        {"q": "The sky is ___.", "options": ["blue", "five", "dog", "run"], "correct": 0},
        {"q": "A dog says ___.", "options": ["Woof", "Meow", "Moo", "Quack"], "correct": 0},
        {"q": "I ___ a cat.", "options": ["have", "has", "is", "are"], "correct": 0},
        {"q": "Two plus two is ___.", "options": ["three", "four", "five", "two"], "correct": 1},
        {"q": "There ___ three apples on the table.", "options": ["is", "are", "am", "be"], "correct": 1},
        {"q": "___ you like ice cream?", "options": ["Do", "Does", "Is", "Are"], "correct": 0},
        {"q": "This is my ___.", "options": ["mother", "run", "blue", "five"], "correct": 0},
        {"q": "I can ___ very well.", "options": ["swim", "house", "five", "blue"], "correct": 0},
        {"q": "The banana is ___.", "options": ["yellow", "run", "house", "five"], "correct": 0},
        {"q": "She ___ happy today.", "options": ["is", "am", "are", "be"], "correct": 0},
        {"q": "We ___ to school every day.", "options": ["go", "goes", "going", "went"], "correct": 0},
        {"q": "How many eyes do you have? I have ___.", "options": ["two", "ten", "five", "one"], "correct": 0},
        {"q": "I have ___ hands.", "options": ["two", "five", "ten", "one"], "correct": 0},
        {"q": "The frog can ___.", "options": ["jump", "house", "five", "blue"], "correct": 0},
        {"q": "___ is your name?", "options": ["What", "Who", "Where", "When"], "correct": 0},
        {"q": "I like ___ apples.", "options": ["red", "run", "five", "blue"], "correct": 0},
        {"q": "The sun is ___.", "options": ["yellow", "cold", "small", "fast"], "correct": 0},
        {"q": "We have ___ cats at home.", "options": ["two", "house", "run", "blue"], "correct": 0},
        {"q": "My favourite colour is ___.", "options": ["green", "run", "five", "house"], "correct": 0},
        {"q": "It is cold. I need my ___.", "options": ["coat", "apple", "dog", "five"], "correct": 0},
    ],
    "9-11": [
        {"q": "I ___ a student.", "options": ["am", "is", "are", "be"], "correct": 0},
        {"q": "She ___ two brothers.", "options": ["have", "has", "having", "had"], "correct": 1},
        {"q": "They ___ football every Sunday.", "options": ["play", "plays", "playing", "played"], "correct": 0},
        {"q": "___ you like pizza?", "options": ["Do", "Does", "Are", "Is"], "correct": 0},
        {"q": "There ___ a cat under the table.", "options": ["is", "are", "be", "am"], "correct": 0},
        {"q": "My mother ___ in a hospital.", "options": ["work", "works", "working", "worked"], "correct": 1},
        {"q": "We ___ to the park now.", "options": ["go", "goes", "are going", "went"], "correct": 2},
        {"q": "My dad ___ a red car.", "options": ["have", "has", "having", "had"], "correct": 1},
        {"q": "___ she like cats?", "options": ["Do", "Does", "Is", "Are"], "correct": 1},
        {"q": "Look! The birds ___ in the sky.", "options": ["fly", "flies", "are flying", "flew"], "correct": 2},
        {"q": "He ___ his teeth every morning.", "options": ["brush", "brushes", "brushing", "brushed"], "correct": 1},
        {"q": "My sister ___ swimming on Saturdays.", "options": ["go", "goes", "going", "went"], "correct": 1},
        {"q": "___ they live in Kyiv?", "options": ["Do", "Does", "Is", "Are"], "correct": 0},
        {"q": "I ___ hungry now.", "options": ["am", "is", "are", "be"], "correct": 0},
        {"q": "There ___ many books on the shelf.", "options": ["is", "are", "be", "am"], "correct": 1},
        {"q": "My friend ___ a new bike.", "options": ["have", "has", "having", "had"], "correct": 1},
        {"q": "We ___ TV every evening.", "options": ["watch", "watches", "watching", "watched"], "correct": 0},
        {"q": "___ your dad drive a car?", "options": ["Do", "Does", "Is", "Are"], "correct": 1},
        {"q": "The children ___ in the garden now.", "options": ["play", "plays", "are playing", "played"], "correct": 2},
        {"q": "I don't ___ coffee.", "options": ["like", "likes", "liking", "liked"], "correct": 0},
    ],
    "12-14": [
        {"q": "I ___ my homework yesterday.", "options": ["do", "did", "does", "doing"], "correct": 1},
        {"q": "She ___ tennis when I called her.", "options": ["play", "played", "was playing", "is playing"], "correct": 2},
        {"q": "There isn't ___ milk in the fridge.", "options": ["some", "any", "a", "many"], "correct": 1},
        {"q": "This cake is ___ than that one.", "options": ["sweet", "sweeter", "sweetest", "more sweet"], "correct": 1},
        {"q": "He ___ in London for five years.", "options": ["lives", "is living", "has lived", "lived"], "correct": 2},
        {"q": "I ___ finished my lunch yet.", "options": ["don't", "haven't", "didn't", "isn't"], "correct": 1},
        {"q": "If it rains, we ___ stay home.", "options": ["will", "would", "are", "did"], "correct": 0},
        {"q": "She is the ___ girl in the class.", "options": ["tall", "taller", "tallest", "more tall"], "correct": 2},
        {"q": "They ___ watching a movie at 8 last night.", "options": ["was", "were", "are", "is"], "correct": 1},
        {"q": "I have ___ visited Paris.", "options": ["ever", "never", "yesterday", "ago"], "correct": 1},
        {"q": "My parents ___ married for twenty years.", "options": ["are", "have been", "were", "had been"], "correct": 1},
        {"q": "She can't come because she ___ busy.", "options": ["is", "was", "be", "been"], "correct": 0},
        {"q": "We ___ to the cinema last Friday.", "options": ["go", "went", "goes", "going"], "correct": 1},
        {"q": "This is the ___ book I've ever read.", "options": ["good", "better", "best", "goodest"], "correct": 2},
        {"q": "He doesn't have ___ pens with him.", "options": ["some", "any", "much", "how"], "correct": 1},
        {"q": "I ___ my keys somewhere in the house.", "options": ["lost", "lose", "losing", "loses"], "correct": 0},
        {"q": "She speaks English ___ than her brother.", "options": ["good", "well", "better", "best"], "correct": 2},
        {"q": "They ___ dinner when the phone rang.", "options": ["cook", "cooked", "were cooking", "cooking"], "correct": 2},
        {"q": "How long ___ you known him?", "options": ["do", "did", "have", "are"], "correct": 2},
        {"q": "This exercise is ___ than the last one.", "options": ["easy", "easier", "easiest", "more easy"], "correct": 1},
    ],
    "15-17": [
        {"q": "She has been studying English ___ three years.", "options": ["since", "for", "from", "at"], "correct": 1},
        {"q": "I wish I ___ a bike.", "options": ["have", "had", "has", "having"], "correct": 1},
        {"q": "The letter ___ by my sister.", "options": ["wrote", "was written", "is write", "writes"], "correct": 1},
        {"q": "He said he ___ tired.", "options": ["is", "was", "be", "being"], "correct": 1},
        {"q": "You ___ finish your homework before dinner.", "options": ["must", "can", "may", "do"], "correct": 0},
        {"q": "We ___ go to the beach if the weather is nice.", "options": ["might", "must", "should", "did"], "correct": 0},
        {"q": "If I ___ more time, I would travel more.", "options": ["have", "had", "has", "will have"], "correct": 1},
        {"q": "By the time we arrived, the film ___ already started.", "options": ["has", "had", "have", "was"], "correct": 1},
        {"q": "This report needs ___ by Friday.", "options": ["finish", "to finish", "finishing", "finished"], "correct": 2},
        {"q": "She's the woman ___ car was stolen.", "options": ["who", "which", "whose", "whom"], "correct": 2},
        {"q": "I'd rather you ___ that right now.", "options": ["don't do", "didn't do", "not do", "won't do"], "correct": 1},
        {"q": "Despite ___ hard, he failed the exam.", "options": ["study", "studying", "studied", "to study"], "correct": 1},
        {"q": "Not only ___ she smart, but also kind.", "options": ["is", "was", "does", "did"], "correct": 0},
        {"q": "The more you practise, the ___ you get.", "options": ["good", "well", "better", "best"], "correct": 2},
        {"q": "I regret ___ him the truth.", "options": ["tell", "telling", "told", "to telling"], "correct": 1},
        {"q": "He denied ___ the money.", "options": ["steal", "stealing", "stole", "to steal"], "correct": 1},
        {"q": "It's high time you ___ your room.", "options": ["clean", "cleaned", "cleaning", "to clean"], "correct": 1},
        {"q": "No sooner ___ we arrived than it started to rain.", "options": ["had", "have", "did", "were"], "correct": 0},
        {"q": "She acted as if she ___ everything.", "options": ["knows", "knew", "known", "knowing"], "correct": 1},
        {"q": "The meeting has been put ___ until next week.", "options": ["off", "up", "on", "out"], "correct": 0},
    ],
}


def level_from_score(pct: int) -> str:
    if pct <= 25:
        return "A0"
    if pct <= 50:
        return "A1"
    if pct <= 75:
        return "A2"
    return "B1"


def seed_assignment() -> dict:
    return {
        "id": uid(),
        "title": "Present Simple vs Present Continuous",
        "createdAt": int(time.time() * 1000),
        "questions": [
            {
                "id": uid(), "type": "mc",
                "prompt": "Look! It ___ right now.",
                "options": ["rains", "is raining", "rain", "rained"], "correct": 1,
                "fbEn": "Use Present Continuous for an action happening right now.",
            },
            {
                "id": uid(), "type": "mc",
                "prompt": "She usually ___ tea in the morning.",
                "options": ["drink", "drinks", "is drinking", "drank"], "correct": 1,
                "fbEn": "'Usually' signals a routine — Present Simple, add -s for 'she'.",
            },
        ],
    }


# ---------------------------------------------------------------------------
# FSM states
# ---------------------------------------------------------------------------
class TeacherAuth(StatesGroup):
    username = State()
    password = State()


class TeacherNewClass(StatesGroup):
    name = State()


class TeacherAddClass(StatesGroup):
    code = State()


class NewHomework(StatesGroup):
    title = State()
    menu = State()
    prompt = State()
    options = State()
    correct = State()
    fill_answer = State()
    feedback = State()


class StudentJoin(StatesGroup):
    name = State()
    code = State()
    pin = State()


class StudentRecover(StatesGroup):
    name = State()
    code = State()
    pin = State()


class DoHomework(StatesGroup):
    answering = State()


class LevelTest(StatesGroup):
    name = State()
    answering = State()


# ---------------------------------------------------------------------------
# /start, /help, /cancel
# ---------------------------------------------------------------------------
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🧑‍🏫 Я вчитель", callback_data="role_teacher")],
        [InlineKeyboardButton(text="🎒 Я учень", callback_data="role_student")],
        [InlineKeyboardButton(text="📊 Тест на рівень (без класу)", callback_data="role_level")],
    ])
    await message.answer(
        "Привіт! Це бот Profound Kids 🎓\n"
        "Обери, хто ти, або скористайся /help для списку всіх команд.",
        reply_markup=kb,
    )


HELP_TEXT = (
    "<b>Вчитель</b>\n"
    "/teacher — увійти / зареєструватися\n"
    "/newclass — створити клас\n"
    "/myclasses — мої класи\n"
    "/addclass — додати клас за кодом\n"
    "/switchclass — перемкнути активний клас\n"
    "/deleteclass — видалити активний клас\n"
    "/newhomework — створити домашнє завдання\n"
    "/homework — завдання активного класу\n"
    "/deletehomework — видалити завдання\n"
    "/students — учні активного класу\n"
    "/signout — вийти з акаунта\n\n"
    "<b>Учень</b>\n"
    "/join — приєднатися до класу\n"
    "/recover — увійти повторно (новий пристрій)\n"
    "/leaveclass — покинути клас\n"
    "/level — тест на рівень англійської\n"
    "/results — мої результати\n\n"
    "<b>Загальне</b>\n"
    "/cancel — скасувати поточну дію\n"
    "/help — цей список"
)


@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(HELP_TEXT, parse_mode="HTML")


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    cur = await state.get_state()
    for uidn, task in list(active_timers.items()):
        if uidn == message.from_user.id:
            task.cancel()
            active_timers.pop(uidn, None)
    if cur is None:
        await message.answer("Немає активної дії для скасування.")
        return
    await end_flow(state)
    await message.answer("Скасовано.")


# ---------------------------------------------------------------------------
# Teacher: auth
# ---------------------------------------------------------------------------
async def teacher_entry(event: Event, state: FSMContext):
    tg_id = str(uid_of(event))
    linked = await storage_get(f"tg-teachers/{tg_id}")
    if linked:
        await state.update_data(role="teacher", teacher_username=linked)
        await state.set_state(None)
        await show_teacher_classes(event, state)
    else:
        await state.set_state(TeacherAuth.username)
        await reply(event, "Введіть ім'я користувача (логін) вчителя:")


@router.message(Command("teacher"))
async def cmd_teacher(message: Message, state: FSMContext):
    await teacher_entry(message, state)


@router.callback_query(F.data == "role_teacher")
async def cb_role_teacher(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await teacher_entry(callback, state)


@router.message(TeacherAuth.username, is_not_command)
async def teacher_username_entered(message: Message, state: FSMContext):
    await state.update_data(login_user=message.text.strip())
    await state.set_state(TeacherAuth.password)
    await message.answer("Введіть пароль:")


@router.message(TeacherAuth.password, is_not_command)
async def teacher_password_entered(message: Message, state: FSMContext):
    data = await state.get_data()
    u = slugify_id(data.get("login_user", ""))
    if not u:
        await message.answer("Некоректне ім'я користувача. Спробуйте ще раз: /teacher")
        await state.clear()
        return
    pass_hash = hash_secret(message.text)
    rec = await storage_get(f"pk-teachers/{u}")
    if rec:
        if rec.get("passwordHash") != pass_hash:
            await message.answer("Невірний пароль. Спробуйте ще раз: /teacher")
            await state.clear()
            return
    else:
        rec = {"username": u, "displayName": data["login_user"].strip(), "passwordHash": pass_hash, "classes": []}
        await storage_set(f"pk-teachers/{u}", rec)
    await storage_set(f"tg-teachers/{message.from_user.id}", u)
    await state.update_data(role="teacher", teacher_username=u)
    await end_flow(state)
    await message.answer(f"Вхід виконано як {u}.")
    await show_teacher_classes(message, state)


@router.message(Command("signout"))
async def cmd_signout(message: Message, state: FSMContext):
    await storage_delete(f"tg-teachers/{message.from_user.id}")
    await state.clear()
    await message.answer("Вихід виконано.")


# ---------------------------------------------------------------------------
# Teacher: classes
# ---------------------------------------------------------------------------
async def show_teacher_classes(event: Event, state: FSMContext):
    data = await state.get_data()
    u = data.get("teacher_username")
    rec = await storage_get(f"pk-teachers/{u}") or {}
    classes = rec.get("classes", [])
    rows = [
        [InlineKeyboardButton(text=f"{c['className']} ({c['code']})", callback_data=f"tsw_{c['code']}")]
        for c in classes
    ]
    rows.append([InlineKeyboardButton(text="➕ Новий клас", callback_data="newclass")])
    rows.append([InlineKeyboardButton(text="🔑 Додати за кодом", callback_data="addclass")])
    text = "Мої класи:" if classes else "У вас ще немає класів. Створіть перший 👇"
    await reply(event, text, InlineKeyboardMarkup(inline_keyboard=rows))


@router.message(Command("myclasses"))
@router.message(Command("switchclass"))
async def cmd_myclasses(message: Message, state: FSMContext):
    data = await state.get_data()
    if data.get("role") == "student":
        await show_student_classes(message, state)
    elif data.get("role") == "teacher":
        await show_teacher_classes(message, state)
    else:
        await message.answer("Спершу оберіть роль: /teacher або /join")


@router.message(Command("newclass"))
async def cmd_newclass(message: Message, state: FSMContext):
    data = await state.get_data()
    if data.get("role") != "teacher":
        await message.answer("Спочатку увійдіть як вчитель: /teacher")
        return
    await state.set_state(TeacherNewClass.name)
    await message.answer("Введіть назву нового класу:")


@router.callback_query(F.data == "newclass")
async def cb_newclass(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await cmd_newclass(callback.message, state)


@router.message(TeacherNewClass.name, is_not_command)
async def nc_name(message: Message, state: FSMContext):
    name = message.text.strip()
    if not name:
        await message.answer("Введіть назву класу:")
        return
    data = await state.get_data()
    u = data["teacher_username"]
    code = gen_code()
    cdata = {
        "className": name, "teacherName": u, "createdAt": int(time.time() * 1000),
        "assignments": [seed_assignment()], "students": {},
    }
    await storage_set(f"pk-class-{code}", cdata)
    rec = await storage_get(f"pk-teachers/{u}") or {"username": u, "classes": []}
    rec.setdefault("classes", []).append({"code": code, "className": name})
    await storage_set(f"pk-teachers/{u}", rec)
    await state.update_data(class_code=code)
    await end_flow(state)
    await message.answer(f"Клас «{name}» створено! ✅\nКод для учнів: <b>{code}</b>", parse_mode="HTML")


@router.message(Command("addclass"))
async def cmd_addclass(message: Message, state: FSMContext):
    data = await state.get_data()
    if data.get("role") != "teacher":
        await message.answer("Спочатку увійдіть як вчитель: /teacher")
        return
    await state.set_state(TeacherAddClass.code)
    await message.answer("Введіть код класу:")


@router.callback_query(F.data == "addclass")
async def cb_addclass(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await cmd_addclass(callback.message, state)


@router.message(TeacherAddClass.code, is_not_command)
async def ac_code(message: Message, state: FSMContext):
    code = message.text.strip().upper()
    cdata = await storage_get(f"pk-class-{code}")
    if not cdata:
        await message.answer("Клас з таким кодом не знайдено. Спробуйте ще раз, або /cancel.")
        return
    data = await state.get_data()
    u = data["teacher_username"]
    rec = await storage_get(f"pk-teachers/{u}") or {"username": u, "classes": []}
    if any(c["code"] == code for c in rec.get("classes", [])):
        await message.answer("Цей клас вже є у вашому списку.")
        await end_flow(state)
        return
    rec.setdefault("classes", []).append({"code": code, "className": cdata["className"]})
    await storage_set(f"pk-teachers/{u}", rec)
    await state.update_data(class_code=code)
    await end_flow(state)
    await message.answer(f"Клас «{cdata['className']}» додано. ✅")


@router.callback_query(F.data.startswith("tsw_"))
async def cb_teacher_switch(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    code = callback.data.split("_", 1)[1]
    cdata = await storage_get(f"pk-class-{code}")
    if not cdata:
        await callback.message.answer("Клас не знайдено.")
        return
    await state.update_data(class_code=code)
    await callback.message.answer(
        f"Активний клас: «{cdata['className']}» ({code})\n"
        "Команди: /homework /newhomework /students /deleteclass"
    )


@router.message(Command("deleteclass"))
async def cmd_deleteclass(message: Message, state: FSMContext):
    data = await state.get_data()
    if data.get("role") != "teacher" or not data.get("class_code"):
        await message.answer("Спочатку оберіть клас: /myclasses")
        return
    code = data["class_code"]
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Так, видалити", callback_data=f"delclass_{code}")],
        [InlineKeyboardButton(text="Скасувати", callback_data="delclass_no")],
    ])
    await message.answer(
        f"Видалити клас {code}? Це видалить усіх учнів і завдання. Дію не можна скасувати.",
        reply_markup=kb,
    )


@router.callback_query(F.data.startswith("delclass_"))
async def cb_deleteclass(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    payload = callback.data.split("_", 1)[1]
    if payload == "no":
        await callback.message.answer("Скасовано.")
        return
    code = payload
    data = await state.get_data()
    u = data.get("teacher_username")
    await storage_delete(f"pk-class-{code}")
    rec = await storage_get(f"pk-teachers/{u}") or {}
    rec["classes"] = [c for c in rec.get("classes", []) if c["code"] != code]
    await storage_set(f"pk-teachers/{u}", rec)
    await state.update_data(class_code=None)
    await end_flow(state)
    await callback.message.answer("Клас видалено.")


# ---------------------------------------------------------------------------
# Teacher: homework creation wizard
# ---------------------------------------------------------------------------
@router.message(Command("newhomework"))
async def cmd_newhomework(message: Message, state: FSMContext):
    data = await state.get_data()
    if data.get("role") != "teacher" or not data.get("class_code"):
        await message.answer("Спочатку оберіть клас: /myclasses")
        return
    await state.update_data(draft_title=None, draft_questions=[])
    await state.set_state(NewHomework.title)
    await message.answer("Введіть назву завдання:")


@router.message(NewHomework.title, is_not_command)
async def nh_title(message: Message, state: FSMContext):
    await state.update_data(draft_title=message.text.strip())
    await state.set_state(NewHomework.menu)
    await show_nh_menu(message, state)


async def show_nh_menu(event: Event, state: FSMContext):
    data = await state.get_data()
    n = len(data.get("draft_questions", []))
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Варіанти відповіді", callback_data="qtype_mc")],
        [InlineKeyboardButton(text="➕ Заповнити пропуск", callback_data="qtype_fill")],
        [InlineKeyboardButton(text=f"✅ Опублікувати ({n} питань)", callback_data="qdone")],
        [InlineKeyboardButton(text="❌ Скасувати", callback_data="qcancel")],
    ])
    await reply(event, f"«{data.get('draft_title')}» — додано питань: {n}", kb)


@router.callback_query(NewHomework.menu, F.data == "qtype_mc")
async def nh_qtype_mc(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.update_data(draft_qtype="mc")
    await state.set_state(NewHomework.prompt)
    await callback.message.answer("Текст питання:")


@router.callback_query(NewHomework.menu, F.data == "qtype_fill")
async def nh_qtype_fill(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.update_data(draft_qtype="fill")
    await state.set_state(NewHomework.prompt)
    await callback.message.answer("Текст питання (з пропуском, напр. 'She ___ tea.'):")


@router.message(NewHomework.prompt, is_not_command)
async def nh_prompt(message: Message, state: FSMContext):
    await state.update_data(draft_prompt=message.text.strip())
    data = await state.get_data()
    if data["draft_qtype"] == "mc":
        await state.set_state(NewHomework.options)
        await message.answer("Введіть варіанти через ' | ' (наприклад: cat | dog | bird | fish):")
    else:
        await state.set_state(NewHomework.fill_answer)
        await message.answer("Правильна відповідь:")


@router.message(NewHomework.options, is_not_command)
async def nh_options(message: Message, state: FSMContext):
    options = [o.strip() for o in message.text.split("|") if o.strip()]
    if len(options) < 2:
        await message.answer("Потрібно щонайменше 2 варіанти, розділені ' | '. Спробуйте ще раз:")
        return
    await state.update_data(draft_options=options)
    await state.set_state(NewHomework.correct)
    numbered = "\n".join(f"{i + 1}. {o}" for i, o in enumerate(options))
    await message.answer(f"Який варіант правильний? Введіть номер:\n{numbered}")


@router.message(NewHomework.correct, is_not_command)
async def nh_correct(message: Message, state: FSMContext):
    data = await state.get_data()
    options = data["draft_options"]
    try:
        n = int(message.text.strip())
        assert 1 <= n <= len(options)
    except Exception:
        await message.answer(f"Введіть число від 1 до {len(options)}:")
        return
    await state.update_data(draft_correct=n - 1)
    await state.set_state(NewHomework.feedback)
    await message.answer("Підказка/пояснення для учня (або напишіть '-' щоб пропустити):")


@router.message(NewHomework.fill_answer, is_not_command)
async def nh_fill_answer(message: Message, state: FSMContext):
    await state.update_data(draft_accept=[message.text.strip()])
    await state.set_state(NewHomework.feedback)
    await message.answer("Підказка/пояснення для учня (або напишіть '-' щоб пропустити):")


@router.message(NewHomework.feedback, is_not_command)
async def nh_feedback(message: Message, state: FSMContext):
    fb = "" if message.text.strip() == "-" else message.text.strip()
    data = await state.get_data()
    q = {"id": uid(), "type": data["draft_qtype"], "prompt": data["draft_prompt"], "fbEn": fb}
    if data["draft_qtype"] == "mc":
        q["options"] = data["draft_options"]
        q["correct"] = data["draft_correct"]
    else:
        q["accept"] = data["draft_accept"]
    questions = data.get("draft_questions", [])
    questions.append(q)
    await state.update_data(draft_questions=questions)
    await state.set_state(NewHomework.menu)
    await show_nh_menu(message, state)


@router.callback_query(NewHomework.menu, F.data == "qdone")
async def nh_done(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    data = await state.get_data()
    questions = data.get("draft_questions", [])
    if not questions:
        await callback.message.answer("Додайте хоча б одне питання перед публікацією.")
        return
    code = data["class_code"]
    cdata = await storage_get(f"pk-class-{code}")
    assignment = {"id": uid(), "title": data["draft_title"], "createdAt": int(time.time() * 1000), "questions": questions}
    cdata.setdefault("assignments", []).append(assignment)
    await storage_set(f"pk-class-{code}", cdata)
    await end_flow(state)
    await callback.message.answer(f"Опубліковано «{assignment['title']}» ({len(questions)} питань). ✅")


@router.callback_query(NewHomework.menu, F.data == "qcancel")
async def nh_cancel(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await end_flow(state)
    await callback.message.answer("Створення завдання скасовано.")


# ---------------------------------------------------------------------------
# Homework list / management / doing (shared command, branches by role)
# ---------------------------------------------------------------------------
@router.message(Command("homework"))
async def cmd_homework(message: Message, state: FSMContext):
    data = await state.get_data()
    if not data.get("class_code"):
        await message.answer("Спочатку оберіть клас: /myclasses")
        return
    cdata = await storage_get(f"pk-class-{data['class_code']}")
    assignments = cdata.get("assignments", [])
    if data.get("role") == "teacher":
        if not assignments:
            await message.answer("У класі ще немає завдань. /newhomework")
            return
        students = cdata.get("students", {})
        rows = []
        for a in assignments:
            done = sum(1 for s in students.values() if a["id"] in (s.get("submissions") or {}))
            rows.append([InlineKeyboardButton(text=f"{a['title']} ({done}/{len(students)})", callback_data=f"hw_{a['id']}")])
        await message.answer("Завдання класу:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    else:
        student = cdata.get("students", {}).get(data.get("student_id"))
        if not assignments:
            await message.answer("У класі поки немає домашніх завдань.")
            return
        rows = []
        for a in assignments:
            done = bool(student and a["id"] in (student.get("submissions") or {}))
            mark = "✅ " if done else ""
            rows.append([InlineKeyboardButton(text=f"{mark}{a['title']}", callback_data=f"dohw_{a['id']}")])
        await message.answer("Ваші домашні завдання:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.message(Command("deletehomework"))
async def cmd_deletehomework(message: Message, state: FSMContext):
    await message.answer("Відкрийте /homework, оберіть завдання і натисніть «🗑 Видалити».")


@router.callback_query(F.data.startswith("hw_"))
async def cb_hw_detail(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    aid = callback.data.split("_", 1)[1]
    data = await state.get_data()
    cdata = await storage_get(f"pk-class-{data['class_code']}")
    a = next((x for x in cdata.get("assignments", []) if x["id"] == aid), None)
    if not a:
        await callback.message.answer("Завдання не знайдено.")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🗑 Видалити", callback_data=f"delhw_{aid}")]])
    await callback.message.answer(f"«{a['title']}»\nПитань: {len(a['questions'])}", reply_markup=kb)


@router.callback_query(F.data.startswith("delhw_"))
async def cb_hw_delete(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    aid = callback.data.split("_", 1)[1]
    data = await state.get_data()
    code = data["class_code"]
    cdata = await storage_get(f"pk-class-{code}")
    cdata["assignments"] = [a for a in cdata.get("assignments", []) if a["id"] != aid]
    for s in cdata.get("students", {}).values():
        (s.get("submissions") or {}).pop(aid, None)
    await storage_set(f"pk-class-{code}", cdata)
    await callback.message.answer("Завдання видалено.")


@router.callback_query(F.data.startswith("dohw_"))
async def cb_dohw_start(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    aid = callback.data.split("_", 1)[1]
    data = await state.get_data()
    cdata = await storage_get(f"pk-class-{data['class_code']}")
    a = next((x for x in cdata.get("assignments", []) if x["id"] == aid), None)
    if not a:
        await callback.message.answer("Завдання не знайдено.")
        return
    await state.update_data(hw_assignment=a, hw_idx=0, hw_answers={})
    await state.set_state(DoHomework.answering)
    await ask_hw_question(callback, state)


async def ask_hw_question(event: Event, state: FSMContext):
    data = await state.get_data()
    a = data["hw_assignment"]
    idx = data["hw_idx"]
    if idx >= len(a["questions"]):
        await submit_homework(event, state)
        return
    q = a["questions"][idx]
    text = f"Питання {idx + 1}/{len(a['questions'])}\n\n{q['prompt']}"
    if q["type"] == "mc":
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=opt, callback_data=f"hwans_{i}")] for i, opt in enumerate(q["options"])
        ])
        await reply(event, text, kb)
    else:
        await reply(event, text + "\n\n(Введіть відповідь текстом)")


@router.callback_query(DoHomework.answering, F.data.startswith("hwans_"))
async def hw_mc_answer(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    i = int(callback.data.split("_")[1])
    data = await state.get_data()
    a = data["hw_assignment"]
    idx = data["hw_idx"]
    q = a["questions"][idx]
    answers = data["hw_answers"]
    answers[q["id"]] = i
    await state.update_data(hw_answers=answers, hw_idx=idx + 1)
    await ask_hw_question(callback, state)


@router.message(DoHomework.answering, is_not_command)
async def hw_fill_answer(message: Message, state: FSMContext):
    data = await state.get_data()
    a = data["hw_assignment"]
    idx = data["hw_idx"]
    q = a["questions"][idx]
    if q["type"] != "fill":
        return
    answers = data["hw_answers"]
    answers[q["id"]] = message.text.strip()
    await state.update_data(hw_answers=answers, hw_idx=idx + 1)
    await ask_hw_question(message, state)


async def submit_homework(event: Event, state: FSMContext):
    data = await state.get_data()
    a = data["hw_assignment"]
    answers = data["hw_answers"]
    correct_count = 0
    for q in a["questions"]:
        if q["type"] == "mc":
            ok = answers.get(q["id"]) == q["correct"]
        else:
            given = str(answers.get(q["id"], "")).strip().lower()
            ok = any(acc.strip().lower() == given for acc in q["accept"])
        if ok:
            correct_count += 1
    pct = round(correct_count / len(a["questions"]) * 100) if a["questions"] else None
    code = data["class_code"]
    sid = data["student_id"]
    cdata = await storage_get(f"pk-class-{code}")
    student = cdata["students"][sid]
    student.setdefault("submissions", {})[a["id"]] = {"pct": pct, "completedAt": int(time.time() * 1000)}
    await storage_set(f"pk-class-{code}", cdata)
    await end_flow(state)
    await reply(event, f"Завдання здано! 🎉 Результат: {pct if pct is not None else '—'}%")


# ---------------------------------------------------------------------------
# Teacher: students
# ---------------------------------------------------------------------------
@router.message(Command("students"))
async def cmd_students(message: Message, state: FSMContext):
    data = await state.get_data()
    if data.get("role") != "teacher" or not data.get("class_code"):
        await message.answer("Спочатку оберіть клас: /myclasses")
        return
    cdata = await storage_get(f"pk-class-{data['class_code']}")
    students = cdata.get("students", {})
    if not students:
        await message.answer(f"Ще ніхто не приєднався за кодом {data['class_code']}.")
        return
    lines = []
    for s in students.values():
        subs = list((s.get("submissions") or {}).values())
        graded = [x["pct"] for x in subs if x.get("pct") is not None]
        avg = round(sum(graded) / len(graded)) if graded else None
        lvl = (s.get("levelTest") or {}).get("level")
        line = f"• {s['name']} — здано: {len(subs)}"
        if avg is not None:
            line += f", середній бал: {avg}%"
        if lvl:
            line += f", рівень: {lvl}"
        lines.append(line)
    await message.answer("\n".join(lines))


# ---------------------------------------------------------------------------
# Student: join / recover / classes / leave
# ---------------------------------------------------------------------------
async def show_student_classes(event: Event, state: FSMContext):
    uidn = uid_of(event)
    lst = await storage_get(f"tg-students/{uidn}") or []
    rows = [
        [InlineKeyboardButton(text=f"{j['className']} ({j['studentName']})", callback_data=f"ssw_{j['code']}_{j['studentId']}")]
        for j in lst
    ]
    rows.append([InlineKeyboardButton(text="➕ Приєднатися за кодом", callback_data="joinnew")])
    text = "Мої класи:" if lst else "Ви ще не приєдналися до жодного класу."
    await reply(event, text, InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data == "role_student")
async def cb_role_student(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🆕 Приєднатися до класу", callback_data="joinnew")],
        [InlineKeyboardButton(text="🔁 Увійти повторно (інший пристрій)", callback_data="recovernew")],
    ])
    await callback.message.answer("Оберіть дію:", reply_markup=kb)


@router.message(Command("join"))
async def cmd_join(message: Message, state: FSMContext):
    await state.set_state(StudentJoin.name)
    await message.answer("Введіть ваше ім'я:")


@router.callback_query(F.data == "joinnew")
async def cb_joinnew(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await cmd_join(callback.message, state)


@router.message(StudentJoin.name, is_not_command)
async def sj_name(message: Message, state: FSMContext):
    await state.update_data(join_name=message.text.strip())
    await state.set_state(StudentJoin.code)
    await message.answer("Введіть код класу:")


@router.message(StudentJoin.code, is_not_command)
async def sj_code(message: Message, state: FSMContext):
    code = message.text.strip().upper()
    cdata = await storage_get(f"pk-class-{code}")
    if not cdata:
        await message.answer("Клас не знайдено. Спробуйте ще раз, або /cancel.")
        return
    await state.update_data(join_code=code)
    await state.set_state(StudentJoin.pin)
    await message.answer("Придумайте PIN-код (мінімум 4 символи) — знадобиться для входу з іншого пристрою:")


@router.message(StudentJoin.pin, is_not_command)
async def sj_pin(message: Message, state: FSMContext):
    pin = message.text.strip()
    if len(pin) < 4:
        await message.answer("PIN має містити щонайменше 4 символи:")
        return
    data = await state.get_data()
    code = data["join_code"]
    name = data["join_name"]
    cdata = await storage_get(f"pk-class-{code}")
    sid = uid()
    cdata.setdefault("students", {})[sid] = {"id": sid, "name": name, "pinHash": hash_secret(pin), "submissions": {}}
    await storage_set(f"pk-class-{code}", cdata)
    uidn = message.from_user.id
    lst = await storage_get(f"tg-students/{uidn}") or []
    lst.append({"code": code, "studentId": sid, "studentName": name, "className": cdata["className"]})
    await storage_set(f"tg-students/{uidn}", lst)
    await state.update_data(role="student", class_code=code, student_id=sid, student_name=name)
    await end_flow(state)
    await message.answer(f"Ви приєдналися до «{cdata['className']}»! ✅\nКоманди: /homework /level /results")


@router.message(Command("recover"))
async def cmd_recover(message: Message, state: FSMContext):
    await state.set_state(StudentRecover.name)
    await message.answer("Введіть ваше ім'я (те саме, що при приєднанні):")


@router.callback_query(F.data == "recovernew")
async def cb_recovernew(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await cmd_recover(callback.message, state)


@router.message(StudentRecover.name, is_not_command)
async def sr_name(message: Message, state: FSMContext):
    await state.update_data(rec_name=message.text.strip())
    await state.set_state(StudentRecover.code)
    await message.answer("Введіть код класу:")


@router.message(StudentRecover.code, is_not_command)
async def sr_code(message: Message, state: FSMContext):
    await state.update_data(rec_code=message.text.strip().upper())
    await state.set_state(StudentRecover.pin)
    await message.answer("Введіть ваш PIN:")


@router.message(StudentRecover.pin, is_not_command)
async def sr_pin(message: Message, state: FSMContext):
    data = await state.get_data()
    code = data["rec_code"]
    name = data["rec_name"]
    cdata = await storage_get(f"pk-class-{code}")
    if not cdata:
        await message.answer("Клас не знайдено.")
        await state.clear()
        return
    pin_hash = hash_secret(message.text.strip())
    match = next(
        (s for s in cdata.get("students", {}).values()
         if s["name"].strip().lower() == name.lower() and s.get("pinHash") == pin_hash),
        None,
    )
    if not match:
        await message.answer("Не знайдено збігу. Перевірте ім'я, PIN і код класу, або /cancel.")
        return
    sid = match["id"]
    uidn = message.from_user.id
    lst = await storage_get(f"tg-students/{uidn}") or []
    if not any(j["code"] == code and j["studentId"] == sid for j in lst):
        lst.append({"code": code, "studentId": sid, "studentName": match["name"], "className": cdata["className"]})
        await storage_set(f"tg-students/{uidn}", lst)
    await state.update_data(role="student", class_code=code, student_id=sid, student_name=match["name"])
    await end_flow(state)
    await message.answer(f"Вхід виконано у «{cdata['className']}» як {match['name']}. ✅")


@router.callback_query(F.data.startswith("ssw_"))
async def cb_student_switch(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    _, code, sid = callback.data.split("_", 2)
    cdata = await storage_get(f"pk-class-{code}")
    student = (cdata or {}).get("students", {}).get(sid)
    if not student:
        await callback.message.answer("Учня не знайдено в цьому класі.")
        return
    await state.update_data(role="student", class_code=code, student_id=sid, student_name=student["name"])
    await callback.message.answer(
        f"Активний клас: «{cdata['className']}» ({code})\nВи увійшли як {student['name']}.\n"
        "Команди: /homework /level /results"
    )


@router.message(Command("leaveclass"))
async def cmd_leaveclass(message: Message, state: FSMContext):
    data = await state.get_data()
    if data.get("role") != "student" or not data.get("class_code"):
        await message.answer("Спочатку оберіть клас: /myclasses")
        return
    code = data["class_code"]
    sid = data["student_id"]
    cdata = await storage_get(f"pk-class-{code}")
    if cdata and sid in cdata.get("students", {}):
        del cdata["students"][sid]
        await storage_set(f"pk-class-{code}", cdata)
    uidn = message.from_user.id
    lst = await storage_get(f"tg-students/{uidn}") or []
    lst = [j for j in lst if not (j["code"] == code and j["studentId"] == sid)]
    await storage_set(f"tg-students/{uidn}", lst)
    await state.update_data(class_code=None, student_id=None, student_name=None)
    await end_flow(state)
    await message.answer("Ви покинули клас.")


@router.message(Command("results"))
async def cmd_results(message: Message, state: FSMContext):
    data = await state.get_data()
    if data.get("role") != "student" or not data.get("class_code"):
        await message.answer("Спочатку оберіть клас: /myclasses")
        return
    cdata = await storage_get(f"pk-class-{data['class_code']}")
    student = cdata.get("students", {}).get(data["student_id"])
    if not student:
        await message.answer("Дані не знайдено.")
        return
    subs = student.get("submissions", {})
    if not subs:
        lines = ["Ви ще не здавали завдань."]
    else:
        assignments = {a["id"]: a["title"] for a in cdata.get("assignments", [])}
        lines = []
        for aid, sub in subs.items():
            title = assignments.get(aid, "Видалене завдання")
            pct = sub.get("pct")
            lines.append(f"• {title}: {pct if pct is not None else '—'}%")
    lvl = student.get("levelTest")
    if lvl:
        lines.append(f"\nРівень англійської: {lvl['level']} ({lvl['pct']}%)")
    await message.answer("\n".join(lines))


# ---------------------------------------------------------------------------
# Level test (standalone or tied to an active student session)
# ---------------------------------------------------------------------------
@router.message(Command("level"))
async def cmd_level(message: Message, state: FSMContext):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=g["label"], callback_data=f"age_{g['id']}")] for g in AGE_GROUPS
    ])
    await message.answer("Оберіть вікову категорію:", reply_markup=kb)


@router.callback_query(F.data == "role_level")
async def cb_role_level(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await cmd_level(callback.message, state)


@router.callback_query(F.data.startswith("age_"))
async def cb_age(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    age_id = callback.data.split("_", 1)[1]
    data = await state.get_data()
    if data.get("role") == "student" and data.get("student_id"):
        ctx = (data.get("class_code"), data.get("student_id"))
        await start_level_test(callback, state, age_id, data.get("student_name"), student_context=ctx)
    else:
        await state.update_data(pending_age=age_id)
        await state.set_state(LevelTest.name)
        await callback.message.answer("Введіть ім'я дитини:")


@router.message(LevelTest.name, is_not_command)
async def level_name_entered(message: Message, state: FSMContext):
    data = await state.get_data()
    age_id = data.get("pending_age")
    await start_level_test(message, state, age_id, message.text.strip(), student_context=None)


async def start_level_test(event: Event, state: FSMContext, age_id: str, name: str, student_context):
    group = next(g for g in AGE_GROUPS if g["id"] == age_id)
    bank = list(LEVEL_BANKS[age_id])
    random.shuffle(bank)
    await state.update_data(
        level_bank=bank, level_idx=0, level_correct=0,
        level_seconds=group["seconds"], level_name=name, level_age=age_id,
        level_ctx=student_context,
    )
    await state.set_state(LevelTest.answering)
    await ask_level_question(event, state)


async def ask_level_question(event: Event, state: FSMContext):
    data = await state.get_data()
    idx = data["level_idx"]
    bank = data["level_bank"]
    if idx >= len(bank):
        await finish_level_test(event, state)
        return
    q = bank[idx]
    opts = list(enumerate(q["options"]))
    random.shuffle(opts)
    correct_pos = next(i for i, (orig_i, _) in enumerate(opts) if orig_i == q["correct"])
    await state.update_data(level_correct_pos=correct_pos)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=opt_text, callback_data=f"lans_{i}")] for i, (_, opt_text) in enumerate(opts)
    ])
    text = f"Питання {idx + 1}/{len(bank)} ({data['level_seconds']} сек)\n\n{q['q']}"
    await reply(event, text, kb)

    uidn = uid_of(event)
    old = active_timers.pop(uidn, None)
    if old:
        old.cancel()
    active_timers[uidn] = asyncio.create_task(level_timeout(uidn, event, state, data["level_seconds"]))


async def level_timeout(user_id: int, event: Event, state: FSMContext, seconds: int):
    try:
        await asyncio.sleep(seconds)
    except asyncio.CancelledError:
        return
    cur = await state.get_state()
    if cur != LevelTest.answering.state:
        return
    await reply(event, "⏱ Час вийшов, наступне питання.")
    await advance_level(event, state, correct=False)


@router.callback_query(LevelTest.answering, F.data.startswith("lans_"))
async def level_answer(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    uidn = uid_of(callback)
    t = active_timers.pop(uidn, None)
    if t:
        t.cancel()
    chosen = int(callback.data.split("_")[1])
    data = await state.get_data()
    is_correct = chosen == data["level_correct_pos"]
    await advance_level(callback, state, correct=is_correct)


async def advance_level(event: Event, state: FSMContext, correct: bool):
    data = await state.get_data()
    correct_count = data["level_correct"] + (1 if correct else 0)
    idx = data["level_idx"] + 1
    await state.update_data(level_correct=correct_count, level_idx=idx)
    await ask_level_question(event, state)


async def finish_level_test(event: Event, state: FSMContext):
    data = await state.get_data()
    bank = data["level_bank"]
    pct = round(data["level_correct"] / len(bank) * 100) if bank else 0
    level = level_from_score(pct)
    ctx = data.get("level_ctx")
    if ctx:
        code, sid = ctx
        cdata = await storage_get(f"pk-class-{code}")
        if cdata and sid in cdata.get("students", {}):
            cdata["students"][sid]["levelTest"] = {
                "pct": pct, "level": level, "ageGroup": data["level_age"], "at": int(time.time() * 1000),
            }
            await storage_set(f"pk-class-{code}", cdata)
    name = data.get("level_name")
    text = f"Результат{(' — ' + name) if name else ''}:\nРівень: <b>{level}</b>\nПравильних відповідей: {pct}%"
    await end_flow(state)
    if isinstance(event, CallbackQuery):
        await event.message.answer(text, parse_mode="HTML")
    else:
        await event.answer(text, parse_mode="HTML")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
async def main():
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    print("Profound Kids bot запущено. Ctrl+C для зупинки.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
