from flask import Flask, request
import requests
import json
import random
import gspread
from oauth2client.service_account import ServiceAccountCredentials
import firebase_admin
from firebase_admin import credentials, db
from datetime import datetime
import logging
import sys
import os
from time import time
from collections import defaultdict

last_processed = defaultdict(float)

app = Flask(__name__)

# Настройка логирования
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# ⬇️ Токен Telegram бота
TOKEN = '7910660843:AAGg2izu3hW11hh2DnfcQXvZBS4qvhXeZx0'
URL = f"https://api.telegram.org/bot{TOKEN}/"

# ⬇️ Инициализация Firebase
try:
    # Определяем путь к JSON-файлу
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    cred_path = os.path.join(BASE_DIR, 'testbot-8785d-firebase-adminsdk-fbsvc-6087501833.json')

    # Инициализация Firebase
    cred = credentials.Certificate(cred_path)
    firebase_admin.initialize_app(cred, {
        'databaseURL': 'https://testbot-8785d-default-rtdb.europe-west1.firebasedatabase.app/'
    })

    # Получаем ссылку на /users в Realtime Database
    db_ref = db.reference('/users')
    logger.info("Firebase initialized successfully")

except Exception as e:
    logger.error(f"Ошибка инициализации Firebase: {e}")
    raise

# Хранение состояний пользователей
user_states = {}

# 🔐 Авторизация и загрузка данных из Google Sheets
def load_questions_from_sheet(sheet_name):
    try:
        scope = ['https://spreadsheets.google.com/feeds', 'https://www.googleapis.com/auth/drive']
        creds = ServiceAccountCredentials.from_json_keyfile_name(
            '/home/vivaklasic/mysite/gen-lang-client-0823918323-da291af19d2e.json', scope)
        client = gspread.authorize(creds)
        sheet = client.open_by_key("1eAeIFJ1dfDcjBALcCJkX2-U8QaeFyqoS1RawaPCjbTg").worksheet(sheet_name)
        data = sheet.get_all_records()
        questions = []
        for row in data:
            if not all(f'option{i+1}' in row for i in range(6)) or 'question' not in row or 'correct' not in row:
                logger.warning(f"Пропущена строка с некорректными данными: {row}")
                continue
            try:
                q_type = 'image' if row['question'].startswith('http') else 'text'
                options = [row[f'option{i+1}'] for i in range(6)]
                valid_options = [opt for opt in options if opt]  # Фильтруем непустые варианты
                if len(valid_options) < 2:  # Требуем минимум 2 варианта ответа
                    logger.warning(f"Недостаточно вариантов ответа в строке: {row}")
                    continue
                correct_index = int(row['correct']) - 1
                if not (0 <= correct_index < len(valid_options)):
                    logger.warning(f"Некорректный индекс правильного ответа: {row}")
                    continue
                questions.append({
                    "type": q_type,
                    "question": row['question'],
                    "options": valid_options,
                    "correct": correct_index,
                    "caption": row.get('caption', ""),
                    "video": row.get('video', None)
                })
            except (ValueError, KeyError) as e:
                logger.warning(f"Ошибка обработки строки {row}: {e}")
                continue
        logger.info(f"Загружено {len(questions)} вопросов для листа {sheet_name}")
        return questions
    except Exception as e:
        logger.error(f"Ошибка при загрузке вопросов: {e}")
        return []
def save_user_state(chat_id):
    try:
        state = user_states.get(chat_id)
        if not state:
            return
        db.reference(f'/user_states/{chat_id}').set(state)
        logger.info(f"Состояние пользователя {chat_id} сохранено в базу.")
    except Exception as e:
        logger.error(f"Ошибка при сохранении состояния: {e}")

# Загрузка всех состояний пользователей при старте
def load_user_states():
    try:
        states = db.reference('/user_states').get()
        if states:
            for chat_id, state in states.items():
                user_states[int(chat_id)] = state
        logger.info(f"Загружено {len(user_states)} пользовательских состояний.")
    except Exception as e:
        logger.error(f"Ошибка при загрузке пользовательских состояний: {e}")

def send_message(chat_id, text, reply_markup=None):
    data = {"chat_id": chat_id, "text": text}
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup)
    response = requests.post(URL + "sendMessage", json=data)
    try:
        return response.json()['result']['message_id']
    except (KeyError, ValueError) as e:
        logger.error(f"Ошибка при получении message_id: {e}")
        return None

def send_photo(chat_id, photo_url, caption=None, reply_markup=None):
    data = {"chat_id": chat_id, "photo": photo_url}
    if caption:
        data["caption"] = caption
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup)
    response = requests.post(URL + "sendPhoto", json=data)
    try:
        return response.json()['result']['message_id']
    except (KeyError, ValueError) as e:
        logger.error(f"Ошибка при получении message_id: {e}")
        return None

def send_video(chat_id, video_url, caption=None, reply_markup=None):
    data = {
        "chat_id": chat_id,
        "video": video_url
    }
    if caption:
        data["caption"] = caption
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup)
    response = requests.post(URL + "sendVideo", json=data)
    try:
        return response.json()['result']['message_id']
    except (KeyError, ValueError) as e:
        logger.error(f"Ошибка при получении message_id: {e}")
        return None

def send_test_start_button(chat_id, test_name):
    keyboard = {
        "inline_keyboard": [[
            {"text": "Начать тест", "callback_data": f"start_{test_name}"}
        ]]
    }
    message_id = send_message(chat_id, f"Готовы начать тест «{test_name}»?", keyboard)
    if message_id and chat_id in user_states:
        user_states[chat_id].setdefault('message_ids', []).append(message_id)

# ⬇️ Функция для скрытия кнопок у старых сообщений
def hide_old_buttons(chat_id):
    if chat_id not in user_states or 'message_ids' not in user_states[chat_id]:
        return
    for message_id in user_states[chat_id]['message_ids']:
        try:
            response = requests.post(URL + "editMessageReplyMarkup", json={
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": json.dumps({"inline_keyboard": []})
            })
            if response.status_code != 200:
                resp_json = response.json()
                if resp_json.get("description") == "Bad Request: message is not modified":
                    logger.warning(f"Попытка скрыть уже скрытые кнопки в message_id {message_id}")
                else:
                    logger.error(f"Ошибка при скрытии кнопок: {resp_json}")
        except Exception as e:
            logger.error(f"Ошибка при скрытии кнопок для message_id {message_id}: {e}")
    user_states[chat_id]['message_ids'] = []


# ⬇️ Функция для сохранения результатов в Firebase
def save_test_result(chat_id, sheet_name, score, total_questions, username=""):
    try:
        percentage = (score / total_questions) * 100 if total_questions > 0 else 0
        user_ref = db_ref.child(str(chat_id))
        user_ref.update({
            'username': username
        })
        test_ref = user_ref.child('tests').child(sheet_name).child('attempts')
        test_ref.push({
            'score': score,
            'total_questions': total_questions,
            'percentage': round(percentage, 1),
            'timestamp': datetime.now().isoformat()
        })
        logger.info(f"Результат теста сохранён для {chat_id}, тест: {sheet_name}")
    except Exception as e:
        logger.error(f"Ошибка при сохранении результата: {e}")

def save_user_answer(chat_id, sheet_name, question_index, question_text, selected_option, correct_option, is_correct):
    try:
        user_ref = db_ref.child(str(chat_id)).child("tests").child(sheet_name).child("answers")
        user_ref.push({
            "question_index": question_index,
            "question": question_text,
            "selected": selected_option,
            "correct": correct_option,
            "is_correct": is_correct,
            "timestamp": datetime.now().isoformat()
        })
        logger.info(f"Ответ сохранён: user={chat_id}, q_index={question_index}, selected={selected_option}, correct={correct_option}, is_correct={is_correct}")
    except Exception as e:
        logger.error(f"Ошибка при сохранении ответа: {e}")

# ⬇️ Функция для получения и вывода статистики
def get_user_stats(chat_id):
    try:
        user_ref = db_ref.child(str(chat_id))
        user_data = user_ref.get()
        if not user_data or 'tests' not in user_data:
            return "Вы ещё не проходили тесты."

        stats = f"📊 Ваша статистика:\n"
        for sheet_name, test_data in user_data['tests'].items():
            stats += f"Тест «{sheet_name}»:\n"
            if 'attempts' in test_data:
                for attempt_id, attempt in test_data['attempts'].items():
                    stats += (f"  Попытка ({attempt['timestamp']}):\n"
                              f"    Результат: {attempt['score']} из {attempt['total_questions']} "
                              f"({attempt['percentage']}%)\n")
            else:
                stats += "  Тест не завершен.\n"
        return stats
    except Exception as e:
        logger.error(f"Ошибка при получении статистики: {e}")
        return "Ошибка при загрузке статистики."

@app.route('/', methods=['GET'])
def index():
    return 'Bot is running!', 200


@app.route('/', methods=['POST'])
def webhook():
    try:
        logger.info("Получен запрос на вебхук")
        data = request.get_json()
        logger.info(f"Данные запроса: {data}")

        if 'message' in data:
            message = data['message']
            chat_id = message['chat']['id']
            text = message.get('text', '')
            logger.info(f"Сообщение от {chat_id}: {text}")

            if text == '/start':
                user_states[chat_id] = user_states.get(chat_id, {})
                user_states[chat_id]['message_ids'] = user_states[chat_id].get('message_ids', [])

                username = message['chat'].get('username', '')
                stats = get_user_stats(chat_id)
                message_id = send_message(chat_id, f"Добро пожаловать, {username or 'пользователь'}!\n{stats}")

                if message_id:
                    user_states[chat_id]['message_ids'].append(message_id)

                # Сообщение выбрать тест
                message_id = send_message(chat_id, "Выберите тест.🎯")

                if message_id:
                    user_states[chat_id]['message_ids'].append(message_id)

                # ВАЖНО: сразу определяем список тестов здесь
                tests = [
                    {
                        "name": "Тест:UA:1",
                        "desc": "🔍Українська мова. 55 запитань з різних тем.",
                        "sheet": "Українська мова",
                        "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/UaMova2.mp4"
                    },
                    {
                        "name": "Тест:ПДРУ:1",
                        "desc": "💡 Правила дорожнього руху. ЗАГАЛЬНІ ПОЛОЖЕННЯ. 79 запитань.",
                        "sheet": "2025ПДР1",
                        "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/PDR.mp4"
                    },
                    {
                        "name": "Тест:ПДРУ:2",
                        "desc": "💡 Правила дорожнього руху. ОБОВ'ЯЗКИ І ПРАВА ВОДІЇВ МЕХАНІЧНИХ ТРАНСПОРТНИХ ЗАСОБІВ. 37 запитань.",
                        "sheet": "2025ПДР2",
                        "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/PDR2.mp4"
                    },
                    {
                        "name": "Тест:ПДРУ:3",
                        "desc": "💡 Правила дорожнього руху. РУХ ТРАНСПОРТНИХ ЗАСОБІВ ІЗ СПЕЦІАЛЬНИМИ СИГНАЛАМИ. 16 запитань.",
                        "sheet": "2025ПДР3",
                        "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/pdr3.mp4"
                    },
                    {
                        "name": "Тест:История:1",
                        "desc": "⚔️ Всемирная история. Первая мировая. 30 вопросов.",
                        "sheet": "1WW",
                        "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/1Mirovaja1_small.mp4"
                    },
                    {
                        "name": "Тест:Физика:1",
                        "desc": "🧲 Физика. Общий. 30 вопросов.",
                        "sheet": "Physics1",
                        "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/Ph.mp4"
                    }
                ]

                # Теперь отправляем все тесты
                for test in tests:
                    keyboard = {
                        "inline_keyboard": [[
                            {"text": "Пройти тест🤗", "callback_data": f"test_{test['sheet']}"}
                        ]]
                    }
                    if test['gif'].endswith('.mp4'):
                        message_id = send_video(chat_id, test['gif'], caption=f"{test['name']}\n{test['desc']}", reply_markup=keyboard)
                    else:
                        message_id = send_photo(chat_id, test['gif'], caption=f"{test['name']}\n{test['desc']}", reply_markup=keyboard)
                    if message_id:
                        user_states[chat_id]['message_ids'].append(message_id)

                # После всех тестов — проверяем незавершённый тест
                state = user_states.get(chat_id)
                if state and state.get('stage') == 'in_test':
                    total_questions = len(state['questions'])
                    current_index = state.get('index', 0)
                    sheet_name = state.get('sheet_name', 'Без названия')

                    keyboard = {
                        "inline_keyboard": [[
                            {"text": "Продолжить тест 🤓", "callback_data": f"continue_{sheet_name}"}
                        ]]
                    }
                    message_id = send_message(chat_id,
                        f"🔄 Вы не завершили тест «{sheet_name}».\n"
                        f"📖 Пройдено {current_index} из {total_questions} вопросов.\n"
                        "Хотите продолжить?",
                        reply_markup=keyboard
                    )
                    if message_id:
                        user_states[chat_id]['message_ids'].append(message_id)

                save_user_state(chat_id)


            elif text == '/menu':
                # Создаем клавиатуру с обычными кнопками (markup keyboard)
                keyboard = {
                    "keyboard": [
                        [{"text": "Українська мова, Укранська література, Українська історія"}],
                        [{"text": "Іспит ПДР 2025"}],
                        [{"text": "Всемирное искусство, наука и прочее"}],
                        [{"text": "🌞Студия 2D/3D анимации🌞", "web_app": {"url": "https://letomaneteo.github.io/myweb/page1bot.html"}}]
                    ],
                    "resize_keyboard": True,
                    "one_time_keyboard": False
                }

                # Отправляем сообщение с обычными кнопками
                send_message(chat_id, "Выберите группу тестов:", reply_markup=keyboard)

            # Обработка выбора обычных кнопок
            elif text == "Українська мова, Укранська література, Українська історія":
                # Показываем тест по украинскому языку
                test = {
                    "name": "Тест:UA:1",
                    "desc": "🔍Українська мова. 55 запитань з різних тем.",
                    "sheet": "Українська мова",
                    "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/UaMova2.mp4"
                }

                keyboard = {
                    "inline_keyboard": [[
                        {"text": "Пройти тест🤗", "callback_data": f"test_{test['sheet']}"}
                    ]]
                }

                if test['gif'].endswith('.mp4'):
                    message_id = send_video(chat_id, test['gif'], caption=f"{test['name']}\n{test['desc']}", reply_markup=keyboard)
                else:
                    message_id = send_photo(chat_id, test['gif'], caption=f"{test['name']}\n{test['desc']}", reply_markup=keyboard)

                if message_id:
                    user_states[chat_id] = user_states.get(chat_id, {})
                    user_states[chat_id]['message_ids'] = user_states[chat_id].get('message_ids', [])
                    user_states[chat_id]['message_ids'].append(message_id)
                    save_user_state(chat_id)

            elif text == "Іспит ПДР 2025":
                # Показываем тест ПДР
                tests = [
                    {
                        "name": "Тест:ПДРУ:1",
                        "desc": "💡 Правила дорожнього руху. ЗАГАЛЬНІ ПОЛОЖЕННЯ. 79 запитань.",
                        "sheet": "2025ПДР1",
                        "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/PDR.mp4"
                    },
                    {
                        "name": "Тест:ПДРУ:2",
                        "desc": "💡 Правила дорожнього руху. ОБОВ'ЯЗКИ І ПРАВА ВОДІЇВ МЕХАНІЧНИХ ТРАНСПОРТНИХ ЗАСОБІВ. 37 запитань.",
                        "sheet": "2025ПДР2",
                        "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/PDR2.mp4"
                    },
                    {
                         "name": "Тест:ПДРУ:3",
                         "desc": "💡 Правила дорожнього руху. РУХ ТРАНСПОРТНИХ ЗАСОБІВ ІЗ СПЕЦІАЛЬНИМИ СИГНАЛАМИ. 16 запитань.",
                         "sheet": "2025ПДР3",
                         "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/pdr3.mp4"
                    }
                ]

                user_states[chat_id] = user_states.get(chat_id, {})
                user_states[chat_id]['message_ids'] = user_states[chat_id].get('message_ids', [])

                for test in tests:
                    keyboard = {
                        "inline_keyboard": [[
                            {"text": "Пройти тест🤗", "callback_data": f"test_{test['sheet']}"}
                        ]]
                    }
                    if test['gif'].endswith('.mp4'):
                        message_id = send_video(chat_id, test['gif'], caption=f"{test['name']}\n{test['desc']}", reply_markup=keyboard)
                    else:
                        message_id = send_photo(chat_id, test['gif'], caption=f"{test['name']}\n{test['desc']}", reply_markup=keyboard)

                    if message_id:
                        user_states[chat_id]['message_ids'].append(message_id)


            elif text == "Всемирное искусство, наука и прочее":
                # Показываем тесты логики и визуального восприятия
                tests = [
                    {
                        "name": "Тест:История:1",
                        "desc": "⚔️ Всемирная история. Первая мировая. 30 вопросов.",
                        "sheet": "1WW",
                        "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/1Mirovaja1_small.mp4"
                    },
                    {
                        "name": "Тест:Физика:1",
                        "desc": "🧲 Физика. Общий. 30 вопросов.",
                        "sheet": "Physics1",
                        "gif": "https://raw.githubusercontent.com/letomaneteo/myweb/main/Ph.mp4"
                    }
                ]

                user_states[chat_id] = user_states.get(chat_id, {})
                user_states[chat_id]['message_ids'] = user_states[chat_id].get('message_ids', [])

                for test in tests:
                    keyboard = {
                        "inline_keyboard": [[
                            {"text": "Пройти тест🤗", "callback_data": f"test_{test['sheet']}"}
                        ]]
                    }
                    if test['gif'].endswith('.mp4'):
                        message_id = send_video(chat_id, test['gif'], caption=f"{test['name']}\n{test['desc']}", reply_markup=keyboard)
                    else:
                        message_id = send_photo(chat_id, test['gif'], caption=f"{test['name']}\n{test['desc']}", reply_markup=keyboard)
                    if message_id:
                        user_states[chat_id]['message_ids'].append(message_id)

        elif 'callback_query' in data:
            query = data['callback_query']
            chat_id = query['message']['chat']['id']
            data_str = query['data']
            logger.info(f"Callback от {chat_id}: {data_str}")

            now = time()
            if now - last_processed[chat_id] < 0.3:
                logger.info(f"Игнорируем callback для {chat_id}: слишком частый")
                return 'ok'
            last_processed[chat_id] = now

            if data_str.startswith("test_"):
                test_sheet = data_str.split("_")[1]
                send_test_start_button(chat_id, test_sheet)

            elif data_str.startswith("continue_"):
                sheet_name = data_str.split("_", 1)[1]
                hide_old_buttons(chat_id)
                send_next_question(chat_id)  # Продолжаем с того же места!

            elif data_str.startswith("start_"):
                sheet_name = data_str.split("_")[1]
                questions = load_questions_from_sheet(sheet_name)
                hide_old_buttons(chat_id)
                user_states[chat_id] = {
                    "stage": "in_test",
                    "questions": random.sample(questions, len(questions)),
                    "index": 0,
                    "correct_answers": 0,
                    "sheet_name": sheet_name,
                    "message_ids": [],
                    "current_question_id": None,
                    "answered_questions": set()
                }
                save_user_state(chat_id)
                requests.post(URL + "editMessageReplyMarkup", json={
                    "chat_id": chat_id,
                    "message_id": query['message']['message_id'],
                    "reply_markup": json.dumps({"inline_keyboard": []})
                })
                send_next_question(chat_id)

            elif data_str.startswith("opt_"):
                handle_answer(chat_id, data_str)

        logger.info("Запрос обработан успешно")
        return 'ok'
    except Exception as e:
        logger.error(f"Ошибка в вебхуке: {e}")
        return 'error', 500

def send_next_question(chat_id):
    state = user_states[chat_id]
    index = state["index"]
    questions = state["questions"]

    if index >= len(questions):
        correct_answers = state["correct_answers"]
        total_questions = len(questions)
        percentage = (correct_answers / total_questions) * 100
        sheet_name = state["sheet_name"]

        username = user_states.get(chat_id, {}).get('username', '')
        save_test_result(chat_id, sheet_name, correct_answers, total_questions, username)

        hide_old_buttons(chat_id)
        message_id = send_message(
            chat_id,
            f"Тест завершён! 🏅\n🏆Ваш результат: {correct_answers} из {total_questions} ({percentage:.1f}%)\nСпасибо за участие в тесте!💪"
        )
        user_states[chat_id] = {'message_ids': [message_id] if message_id else []}
        save_user_state(chat_id)
        return

    hide_old_buttons(chat_id)

    q = questions[index]
    keyboard = build_keyboard(q["options"])
    message_id = None

    # Если есть видео — отправляем его
    if q.get("video"):
        message_id = send_video(chat_id, q["video"], caption=q.get("caption", "Выберите правильный ответ🤔:"), reply_markup=keyboard)

    # Если видео нет, но есть картинка — отправляем картинку
    elif q["type"] == "image":
        base_caption = q.get("caption", "")
        full_caption = f"{base_caption}\n\nВыберите правильный ответ🤔:" if base_caption else "Выберите правильный ответ🤔:"
        message_id = send_photo(chat_id, q["question"], caption=full_caption, reply_markup=keyboard)

    # Если просто текстовый вопрос
    elif q["type"] == "text":
        base_text = q.get("question", "")
        full_text = f"{base_text}\n\nВыберите правильный ответ🤔:" if base_text else "Выберите правильный ответ🤔:"
        message_id = send_message(chat_id, full_text, keyboard)


    if message_id:
        state['message_ids'].append(message_id)
        state['current_question_id'] = message_id

def build_keyboard(options):
    return {
        "inline_keyboard": [[
            {"text": opt, "callback_data": f"opt_{i}"}
        ] for i, opt in enumerate(options)]
    }

def handle_answer(chat_id, answer):
    if chat_id not in user_states or user_states[chat_id].get("stage") != "in_test":
        send_message(chat_id, "Тест не запущен.⚠️Нажмите в Меню /start, чтобы начать.")
        return

    state = user_states[chat_id]
    if state.get("answering"):
        logger.info(f"Повторное нажатие заблокировано для пользователя {chat_id}")
        return

    state["answering"] = True
    index = state["index"]
    current_msg_id = state.get("current_question_id")
    if not current_msg_id:
        state["answering"] = False
        return

    if 'answered_questions' not in state:
        state['answered_questions'] = set()

    if current_msg_id in state['answered_questions']:
        logger.info(f"Пользователь {chat_id} уже ответил на message_id {current_msg_id}")
        state["answering"] = False
        return

    state['answered_questions'].add(current_msg_id)

    def process_answer():
        try:
            question = state["questions"][index]
            try:
                selected_index = int(answer.split("_")[1])
            except (IndexError, ValueError):
                send_message(chat_id, "Ошибка при обработке ответа. Попробуйте снова.")
                state["answering"] = False
                return

            correct_index = question["correct"]
            selected_option = question["options"][selected_index]
            correct_option = question["options"][correct_index]
            question_text = question.get("question", "")
            is_correct = selected_index == correct_index

            # Сохраняем ответ в Firebase
            save_user_answer(
                chat_id,
                state["sheet_name"],
                index,
                question_text,
                selected_option,
                correct_option,
                is_correct
            )

            if is_correct:
                send_message(chat_id, "Верно!✅")
                state["correct_answers"] += 1
            else:
                send_message(chat_id, f"Неверно!❌ Правильный ответ: {correct_option}")

            # Скрываем кнопки
            requests.post(URL + "editMessageReplyMarkup", json={
                "chat_id": chat_id,
                "message_id": current_msg_id,
                "reply_markup": json.dumps({"inline_keyboard": []})
            })

            state["index"] += 1
            state["answering"] = False
            save_user_state(chat_id)
            send_next_question(chat_id)

        except Exception as e:
            logger.error(f"Ошибка в обработке ответа: {e}")
            state["answering"] = False

    import threading
    threading.Thread(target=process_answer, daemon=True).start()

# Запуск бота
if __name__ == "__main__":
    load_user_states()
    import time

    WEBHOOK_URL = 'https://vivaklasic.pythonanywhere.com/'
    r = requests.get(f"https://api.telegram.org/bot{TOKEN}/setWebhook?url={WEBHOOK_URL}")
    logger.info("Webhook set: %s", r.json())
