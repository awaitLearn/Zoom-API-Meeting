import os
import time
import json
import threading
from datetime import datetime, timedelta
from urllib.parse import quote
from flask import Flask, redirect, request, render_template_string
import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager
import pyttsx3
import gtts
from pydub import AudioSegment
from pydub.playback import play
import tempfile
import logging
import traceback

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    filename='bot.log',
    filemode='w'  # Перезаписывать файл при каждом запуске
)
logger = logging.getLogger(__name__)

app = Flask(__name__)

# Конфигурация (укажиет свои данные в zoom_config.json)
CONFIG_FILE = 'zoom_config.json'
# Убрали фиксированный путь к ChromeDriver - будем использовать webdriver_manager

# Список вопросов для бота
QUESTIONS = [
    "Добрый день! Я голосовой бот. Как вас зовут?",
    "Приятно познакомиться! Какой у вас опыт работы в этой области?",
    "Что вас интересует в нашем продукте?",
    "Есть ли у вас вопросы ко мне?",
    "Спасибо за беседу! Хорошего дня!"
]

# Инициализация синтезатора речи
engine = pyttsx3.init()
engine.setProperty('rate', 150)
engine.setProperty('volume', 1.0)


def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, 'r') as f:
            return json.load(f)
    return {
        "CLIENT_ID": "your_client_id",
        "CLIENT_SECRET": "your_client_secret",
        "REDIRECT_URI": "http://localhost:5000/callback",
        "ZOOM_AUTH_URL": "https://zoom.us/oauth/authorize",
        "ZOOM_TOKEN_URL": "https://zoom.us/oauth/token",
        "tokens": {
            "access_token": None,
            "refresh_token": None,
            "expires_at": None
        }
    }

def save_config():
    with open(CONFIG_FILE, 'w') as f:
        json.dump(config, f)

config = load_config()



def is_participant_present(driver):
    """Точная проверка количества участников в Zoom"""
    try:
        # Основной способ - проверка счетчика участников
        try:
            counter = WebDriverWait(driver, 5).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "span.footer-button__number-counter span")))
            participants_count = int(counter.text)
            logger.info(f"Найдено участников: {participants_count}")
            return participants_count > 1  # Возвращаем True только если участников > 1
        except Exception as e:
            logger.warning(f"Не удалось получить счетчик участников: {str(e)}")
        
        # Резервные способы проверки
        try:
            # Проверка по видео (если видно более 1 видео элемента)
            videos = driver.find_elements(By.CSS_SELECTOR, "video")
            if len(videos) > 1:
                logger.info(f"Обнаружено видео участников: {len(videos)}")
                return True
        except:
            pass
            
        try:
            # Проверка по списку участников
            participants = driver.find_elements(By.CSS_SELECTOR, "div.participants-item:not(.self-view)")
            if len(participants) > 0:
                logger.info(f"Обнаружено участников в списке: {len(participants)}")
                return True
        except:
            pass
            
        try:
            # Проверка по активности микрофона других участников
            active_mics = driver.find_elements(By.CSS_SELECTOR, "div.audio-icon__on:not(.self-view)")
            if len(active_mics) > 0:
                logger.info(f"Обнаружена активность микрофона: {len(active_mics)}")
                return True
        except:
            pass
            
    except Exception as e:
        logger.error(f"Критическая ошибка при проверке участников: {str(e)}")
    
    logger.info("Участники не обнаружены")
    return False

def get_participant_count(driver):
    """Точно получаем количество участников из счетчика Zoom"""
    if not driver:
        return 1
    try:
        # Попробуем несколько способов получения счетчика
        try:
            counter = WebDriverWait(driver, 5).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "span.footer-button__number-counter span"))
                )
            return int(counter.text)
        except:
            # Альтернативный способ через список участников
            participants = driver.find_elements(By.CSS_SELECTOR, "div.participants-item:not(.self-view)")
            return len(participants) + 1  # +1 для себя
            
    except Exception as e:
        logger.error(f"Ошибка получения счетчика участников: {str(e)}")
        return 1  # Возвращаем 1 при ошибке

def wait_for_participant(driver):
    """Ожидание участника с несколькими методами обнаружения"""
    print("Ожидаем участника...")
    wait = WebDriverWait(driver, 300)  # 5 минут таймаут
    
    try:
        # Способ 1: По счетчику участников
        def participant_count_greater_than_1(driver):
            try:
                counter = driver.find_element(By.CSS_SELECTOR, "span.footer-button__number-counter span")
                return int(counter.text) > 1
            except:
                return False
                
        wait.until(participant_count_greater_than_1)
        return True
        
    except Exception as e:
        print(f"Способ 1 не сработал: {str(e)}")
        try:
            # Способ 2: По наличию видеоэлементов
            wait.until(lambda d: len(d.find_elements(By.CSS_SELECTOR, "video")) > 1)
            return True
        except Exception as e:
            print(f"Способ 2 не сработал: {str(e)}")
            return False

def refresh_access_token():
    # Auto token refresher
    if not config["tokens"]["refresh_token"]:
        raise Exception("No refresh token available")
    
    response = requests.post(
        config["ZOOM_TOKEN_URL"],
        data={
            "grant_type": "refresh_token",
            "refresh_token": config["tokens"]["refresh_token"]
        },
        auth=(config["CLIENT_ID"], config["CLIENT_SECRET"]))
    
    if response.status_code != 200:
        raise Exception(f"Token refresh failed: {response.text}")
    
    update_tokens(response.json())

def update_tokens(token_data):
    config["tokens"]["access_token"] = token_data["access_token"]
    config["tokens"]["refresh_token"] = token_data.get("refresh_token", config["tokens"]["refresh_token"])
    config["tokens"]["expires_at"] = time.time() + token_data["expires_in"] - 60
    save_config()

def check_token_expiry():
    if not config["tokens"]["access_token"] or time.time() >= config["tokens"]["expires_at"]:
        refresh_access_token()

def speak(text):
    # Function for speak AI in room
    print(f"[BOT] {text}")
    
    try:
        # Инициализация движка с таймаутом
        engine = pyttsx3.init()
        
        # Устанавливаем параметры
        engine.setProperty('rate', 180)
        engine.setProperty('volume', 1.0)
        
        # Установка русского голоса
        voices = engine.getProperty('voices')
        for voice in voices:
            if 'ru' in getattr(voice, 'languages', []) or 'russian' in getattr(voice, 'languages', []):
                engine.setProperty('voice', voice.id)
                break
        
        # Запускаем синтез в отдельном потоке с таймаутом
        engine.say(text)
        
        # Флаг для отслеживания завершения
        speech_completed = False
        
        def on_end(name, completed):
            nonlocal speech_completed
            speech_completed = True
        
        engine.connect('finished-utterance', on_end)
        
        # Запускаем с таймаутом
        start_time = time.time()
        engine.startLoop(False)
        
        while not speech_completed:
            if time.time() - start_time > 10:  # 10 секунд таймаут
                print("Speech synthesis timeout reached")
                break
            engine.iterate()
            time.sleep(0.1)
        
        engine.endLoop()
        
    except RuntimeError as e:
        print(f"Runtime error in speech synthesis: {str(e)}")
        # Попробуем использовать gTTS как резервный вариант
        use_gtts_backup(text)
    except Exception as e:
        print(f"Unexpected error in speak(): {str(e)}")
    finally:
        try:
            if 'engine' in locals():
                engine.stop()
                del engine
        except:
            pass
    
    print(f"Finished speaking: {text}")
    print(f"Question delivered: {text}")

def use_gtts_backup(text):
    """Резервный вариант с gTTS"""
    try:
        print("Using gTTS backup")
        with tempfile.NamedTemporaryFile(suffix='.mp3', delete=False) as tmpfile:
            tts = gtts.gTTS(text=text, lang='ru')
            tts.save(tmpfile.name)
            
            sound = AudioSegment.from_mp3(tmpfile.name)
            play(sound)
            
        os.unlink(tmpfile.name)
    except Exception as e:
        print(f"gTTS backup failed: {str(e)}")

def setup_driver():
    """Настройка драйвера с автоматической загрузкой правильной версии"""
    try:
        chrome_options = Options()
        chrome_options.add_argument("--start-maximized")
        chrome_options.add_argument("--use-fake-ui-for-media-stream")
        chrome_options.add_argument("--disable-notifications")
        chrome_options.add_argument("--mute-audio")
        chrome_options.add_argument("--disable-gpu")
        chrome_options.add_argument("--disable-renderer-backgrounding")
        chrome_options.add_argument("--disable-background-timer-throttling")
        chrome_options.add_argument("--no-sandbox")
        chrome_options.add_argument("--disable-dev-shm-usage")
        chrome_options.add_experimental_option("excludeSwitches", ["enable-automation"])
        chrome_options.add_experimental_option('useAutomationExtension', False)
        chrome_options.add_experimental_option("prefs", {
            "profile.default_content_setting_values.media_stream_mic": 2,
            "profile.default_content_setting_values.media_stream_camera": 2,
            "profile.default_content_setting_values.geolocation": 2,
            "profile.default_content_setting_values.notifications": 2
        })

        # Используем webdriver_manager для автоматической загрузки правильной версии ChromeDriver
        service = Service(ChromeDriverManager().install())
        driver = webdriver.Chrome(service=service, options=chrome_options)
        
        return driver
    except Exception as e:
        logger.error(f"Ошибка при настройке драйвера: {str(e)}")
        raise

def join_meeting_with_selenium(meeting_url):
    """Присоединяется к конференции через веб-интерфейс"""
    driver = None
    try:
        driver = setup_driver()
        
        # Извлекаем пароль из URL если есть
        password = ""
        if "pwd=" in meeting_url:
            password = meeting_url.split("pwd=")[1].split("&")[0]
        
        # Форсируем веб-версию с паролем
        forced_web_url = meeting_url.replace("zoom.us/j/", "zoom.us/wc/join/") + f"&uname=HR-AI"
        driver.get(forced_web_url)
        print("Открываем веб-версию Zoom")

        # Обрабатываем экран ввода пароля (если появился)
        try:
            password_field = WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "input[type='password']")))
            password_field.send_keys(password)
            join_button = WebDriverWait(driver, 10).until(
                EC.element_to_be_clickable((By.CSS_SELECTOR, "button.preview-join-button")))
            join_button.click()
            print("Успешно ввели пароль")
        except Exception as e:
            print(f"Поле для пароля не найдено: {str(e)}")

        # Вводим имя если требуется
        try:
            name_field = WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.ID, "input-for-name")))
            name_field.send_keys("HR-AI")
            print("Ввели имя")
        except:
            print("Поле для имени не найдено")

        # Нажимаем кнопку присоединения
        try:
            join_button = WebDriverWait(driver, 10).until(
                EC.element_to_be_clickable((By.CSS_SELECTOR, "button.preview-join-button")))
            join_button.click()
            print("Успешно присоединились")
        except Exception as e:
            print(f"Ошибка при нажатии кнопки: {str(e)}")

        # Ждем участника и задаем вопросы
        logger.info("Ожидаем участника...")
        start_time = time.time()
        while True:
            current_count = get_participant_count(driver)
            
            if current_count > 1:
                print(f"Участник присоединился! Всего участников: {current_count}")
                break
                
            if time.time() - start_time > 300:  # 5 минут таймаут
                print("Таймаут ожидания участника")
                return
                
            time.sleep(5)

        # Основной цикл вопросов
        for i, question in enumerate(QUESTIONS):
            # Проверяем наличие участников перед каждым вопросом
            current_count = get_participant_count(driver)
            if current_count <= 1:
                print("Нет участников, завершаем диалог")
                break  # Выходим из цикла если участник вышел

            # Задаем вопрос
            print(f"Задаем вопрос {i+1}/{len(QUESTIONS)}")
            print(f"Starting question {i+1}: {question}")
            speak(question)
            print(f"Question {i+1} delivered")
            
            # Если это не последний вопрос - ждем перед следующим
            if i < len(QUESTIONS) - 1:
                print("Ожидаем 15 секунд перед следующим вопросом...")
                wait_start = time.time()
                
                while time.time() - wait_start < 15:
                    try:
                        current_count = get_participant_count(driver)
                        if current_count <= 1:
                            print("Участник вышел во время ожидания!")
                            break
                        
                        time.sleep(1)  # Проверяем каждую секунду
                    except Exception as e:
                        print(f"Ошибка при проверке участников: {str(e)}")
                        break

        print("Диалог завершен")

    except Exception as e:
        print(f"Критическая ошибка: {str(e)}")
        print(f"Подробности: {traceback.format_exc()}")
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception as e:
                print(f"Ошибка при закрытии драйвера: {str(e)}")


@app.route('/')
def home():
    return render_template_string("""
    <!DOCTYPE html>
    <html>
    <head>
        <title>Zoom Bot</title>
    </head>
    <body>
        <h1>Zoom Meeting Bot</h1>
        <a href="/auth">1. Authenticate with Zoom</a><br>
        <form action="/create_meeting" method="post">
            <h2>2. Create Meeting</h2>
            Topic: <input type="text" name="topic" value="Meeting with Bot"><br>
            Duration (min): <input type="number" name="duration" value="30"><br>
            <input type="submit" value="Create Meeting">
        </form>
    </body>
    </html>
    """)

@app.route('/auth')
def auth():
    auth_url = f"{config['ZOOM_AUTH_URL']}?response_type=code&client_id={config['CLIENT_ID']}&redirect_uri={quote(config['REDIRECT_URI'])}"
    return redirect(auth_url)

@app.route('/callback')
def callback():
    code = request.args.get('code')
    if not code:
        return "Error: No authorization code received", 400
    
    response = requests.post(
        config["ZOOM_TOKEN_URL"],
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": config["REDIRECT_URI"]
        },
        auth=(config["CLIENT_ID"], config["CLIENT_SECRET"]))
    
    if response.status_code != 200:
        return f"Error: {response.text}", 400
    
    update_tokens(response.json())
    return redirect("/")

@app.route('/create_meeting', methods=['POST'])
def create_meeting():
    try:
        check_token_expiry()
        
        # Создаем встречу
        meeting_data = {
            "topic": request.form.get("topic", "Meeting with HR-AI"),
            "type": 2,
            "start_time": datetime.now().isoformat(),
            "duration": int(request.form.get("duration", 30)),
            "timezone": "UTC",
            "settings": {
                "host_video": False,
                "participant_video": True,
                "join_before_host": True,
                "waiting_room": False,  # Отключить комнату ожидания
                "meeting_authentication": False,  # Отключить аутентификацию
                "password": ""  # Явно указать пустой пароль
            }
        }
        response = requests.post(
            "https://api.zoom.us/v2/users/me/meetings",
            headers={
                "Authorization": f"Bearer {config['tokens']['access_token']}",
                "Content-Type": "application/json"
            },
            json=meeting_data
        )
        
        if response.status_code != 201:
            return f"Error creating meeting: {response.text}", 400
        
        meeting_info = response.json()
        
        # Запускаем бота
        threading.Thread(
            target=join_meeting_with_selenium,
            args=(meeting_info['join_url'],)
        ).start()
        
        return render_template_string("""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Meeting Created</title>
        </head>
        <body>
            <h2>Meeting Created!</h2>
            <p>Bot is waiting for participants.</p>
            <p><strong>Join URL:</strong> 
            <a href="{{ join_url }}" target="_blank">{{ join_url }}</a></p>
            <a href="/">Back to home</a>
        </body>
        </html>
        """, join_url=meeting_info['join_url'])
    
    except Exception as e:
        return f"Error: {str(e)}", 500

if __name__ == '__main__':
    # Установите webdriver_manager если его нет:
    # pip install webdriver-manager
    
    print("Starting Zoom Bot Server...")
    app.run(host='0.0.0.0', port=5000)