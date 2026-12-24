import os
import json
import time
import urllib.error
import urllib.request
import urllib.parse
from difflib import SequenceMatcher

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

TOPICS = [
    "Історія та великі події світу",
    "Географія, країни та рекорди планети",
    "Наука, технології та космос",
    "Кіно, музика, література та культура",
    "Природа, тварини та людина",
    "Спорт, їжа, побут і несподівані факти",
]

USED_FILE = "used_questions.txt"
TOPIC_INDEX_FILE = "topic_index.txt"
SIMILARITY_THRESHOLD = 0.72


def normalize_text(text):
    return " ".join("".join(ch.lower() if ch.isalnum() or ch.isspace() else " " for ch in (text or "")).split())


def load_used_questions():
    if not os.path.exists(USED_FILE):
        return []
    with open(USED_FILE, "r", encoding="utf-8") as f:
        return [normalize_text(line) for line in f if line.strip()]


def save_used_question(question):
    norm = normalize_text(question)
    if not norm:
        return
    with open(USED_FILE, "a", encoding="utf-8") as f:
        f.write(norm + "\n")


def is_duplicate(question, used_list):
    norm = normalize_text(question)
    if not norm:
        return False
    q_tokens = set(norm.split())
    for prev in used_list:
        if norm == prev:
            return True
        p_tokens = set(prev.split())
        if q_tokens and p_tokens:
            overlap = len(q_tokens & p_tokens) / min(len(q_tokens), len(p_tokens))
            if overlap >= 0.75:
                return True
        if SequenceMatcher(None, norm, prev).ratio() >= SIMILARITY_THRESHOLD:
            return True
    return False


def load_topic_index():
    if not os.path.exists(TOPIC_INDEX_FILE):
        return 0
    try:
        with open(TOPIC_INDEX_FILE, "r", encoding="utf-8") as f:
            return int(f.read().strip()) % len(TOPICS)
    except Exception:
        return 0


def save_topic_index(idx):
    with open(TOPIC_INDEX_FILE, "w", encoding="utf-8") as f:
        f.write(str(idx % len(TOPICS)) + "\n")


def generate_quiz(topic, used_list):
    if not GEMINI_API_KEY:
        raise RuntimeError("Не задан GEMINI_API_KEY")

    recent = used_list[-25:]
    avoid_block = "\n".join(f"- {q}" for q in recent) if recent else "Немає"

    prompt = (
        "Ти редактор українського Telegram-каналу вікторин «360» (загальна ерудиція на різні теми).\n"
        f"Створи одне цікаве запитання для вікторини на тему: «{topic}».\n"
        "Вимоги:\n"
        "1. Запитання чітке, цікаве і перевірюване, до 250 символів.\n"
        "2. Рівно 4 варіанти відповіді — кожен короткий (до 80 символів), без нумерації 'А)', '1.' тощо.\n"
        "3. Лише один правильний варіант (correct_option_id від 0 до 3).\n"
        "4. Коротке пояснення (explanation) до 180 символів українською мовою.\n"
        "5. Не повторюй і не перефразовуй ці вже використані запитання:\n"
        f"{avoid_block}\n\n"
        "Відповідай ТІЛЬКИ валідним JSON без markdown-обгорток у такому форматі:\n"
        '{"question":"...","options":["...","...","...","..."],"correct_option_id":0,"explanation":"..."}'
    )

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    )
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.85,
            "maxOutputTokens": 500,
            "responseMimeType": "application/json",
        },
    }).encode("utf-8")

    last_err = None
    data = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                wait_sec = 3 * (attempt + 1)
                print(f"Gemini вернул {e.code}, повтор через {wait_sec} сек...")
                time.sleep(wait_sec)
                continue
            raise

    if data is None:
        raise RuntimeError(f"Не удалось получить ответ от Gemini: {last_err}")

    raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
    quiz = json.loads(raw_text)

    question = str(quiz["question"]).strip()[:300]
    options = [str(opt).strip()[:100] for opt in quiz["options"] if str(opt).strip()][:4]
    correct_id = int(quiz["correct_option_id"])
    explanation = str(quiz.get("explanation") or "").strip()[:200]

    if len(options) != 4 or not (0 <= correct_id <= 3) or not question:
        raise ValueError(f"Некоректний формат вікторини: {quiz}")

    return {
        "question": question,
        "options": options,
        "correct_option_id": correct_id,
        "explanation": explanation,
    }


def send_quiz_poll(quiz):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPoll"
    payload = {
        "chat_id": CHAT_ID,
        "question": quiz["question"],
        "options": json.dumps(quiz["options"], ensure_ascii=False),
        "type": "quiz",
        "correct_option_id": quiz["correct_option_id"],
        "is_anonymous": True,
    }
    if quiz["explanation"]:
        payload["explanation"] = quiz["explanation"]

    encoded = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(url, data=encoded, method="POST")
    with urllib.request.urlopen(req, timeout=20) as resp:
        res = json.loads(resp.read().decode("utf-8"))
        if not res.get("ok"):
            raise RuntimeError(f"Telegram sendPoll error: {res}")


def main():
    used_list = load_used_questions()
    topic_idx = load_topic_index()

    for attempt in range(len(TOPICS)):
        current_idx = (topic_idx + attempt) % len(TOPICS)
        topic = TOPICS[current_idx]
        quiz = generate_quiz(topic, used_list)
        if not is_duplicate(quiz["question"], used_list):
            send_quiz_poll(quiz)
            save_used_question(quiz["question"])
            save_topic_index(current_idx + 1)
            print(f"Опубліковано вікторину [{topic}]: {quiz['question']}")
            return
        print(f"Пропущено дубль питання: {quiz['question']}")

    raise RuntimeError("Не вдалося згенерувати унікальне запитання")


if __name__ == "__main__":
    main()
