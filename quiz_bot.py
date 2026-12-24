import io
import os
import json
import time
import textwrap
import urllib.error
import urllib.request
import urllib.parse
from difflib import SequenceMatcher
from PIL import Image, ImageDraw, ImageFont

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

TOPIC_PALETTES = [
    ((22, 33, 58), (64, 156, 255)),
    ((18, 52, 46), (46, 204, 113)),
    ((32, 24, 62), (155, 89, 255)),
    ((64, 24, 42), (255, 107, 129)),
    ((24, 54, 34), (130, 201, 30)),
    ((62, 40, 20), (255, 169, 77)),
]

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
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


def get_font(size):
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def render_quiz_card(topic, topic_idx, question):
    width, height = 1080, 608
    bg_color, accent = TOPIC_PALETTES[topic_idx % len(TOPIC_PALETTES)]

    img = Image.new("RGB", (width, height), bg_color)
    draw = ImageDraw.Draw(img)

    # Декоративные акценты по краям
    draw.rounded_rectangle([32, 32, width - 32, height - 32], radius=28, outline=accent, width=3)
    draw.rectangle([72, 76, 84, 118], fill=accent)

    badge_font = get_font(26)
    title_font = get_font(28)
    question_font = get_font(40)
    footer_font = get_font(24)

    draw.text((104, 80), "ВІКТОРИНА ІНФО 360°", font=badge_font, fill=accent)

    topic_lines = textwrap.wrap(topic.upper(), width=46)[:2]
    draw.text((72, 142), " / ".join(topic_lines), font=title_font, fill=(215, 222, 235))

    wrapped_q = textwrap.wrap(question, width=34)[:5]
    y = 215
    for line in wrapped_q:
        draw.text((72, y), line, font=question_font, fill=(255, 255, 255))
        y += 54

    draw.line([(72, height - 92), (width - 72, height - 92)], fill=(70, 82, 105), width=2)
    draw.text((72, height - 70), "@viktorina_info360", font=footer_font, fill=(180, 190, 210))
    draw.text((width - 280, height - 70), "Обери відповідь нижче", font=footer_font, fill=accent)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def send_photo_message(img_bytes, caption=""):
    boundary = "----QuizBotBoundary7MA4YWxkTrZu0gW"
    parts = [
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="chat_id"\r\n\r\n'
            f"{CHAT_ID}\r\n"
        ).encode("utf-8")
    ]
    if caption:
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="caption"\r\n\r\n'
                f"{caption[:1024]}\r\n"
            ).encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="photo"; filename="quiz_card.png"\r\n'
            f"Content-Type: image/png\r\n\r\n"
        ).encode("utf-8")
        + img_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
    req = urllib.request.Request(
        url,
        data=b"".join(parts),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        res = json.loads(resp.read().decode("utf-8"))
        if not res.get("ok"):
            raise RuntimeError(f"Telegram sendPhoto error: {res}")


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
    with_photo = (len(used_list) % 2 == 1)

    for attempt in range(len(TOPICS)):
        current_idx = (topic_idx + attempt) % len(TOPICS)
        topic = TOPICS[current_idx]
        quiz = generate_quiz(topic, used_list)
        if not is_duplicate(quiz["question"], used_list):
            if with_photo:
                card_bytes = render_quiz_card(topic, current_idx, quiz["question"])
                send_photo_message(card_bytes)
            send_quiz_poll(quiz)
            save_used_question(quiz["question"])
            save_topic_index(current_idx + 1)
            print(f"Опубліковано вікторину [{topic}] (card={with_photo}): {quiz['question']}")
            return
        print(f"Пропущено дубль питання: {quiz['question']}")

    raise RuntimeError("Не вдалося згенерувати унікальне запитання")


if __name__ == "__main__":
    main()
