from difflib import SequenceMatcher
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import json
import os
import random
import re
import smtplib
import sys
import time
import requests
from requests.exceptions import RequestException

# Configurable Timeout & Retry Settings
API_TIMEOUT = 180
MAX_RETRIES = 3
COUNTER_FILE = "counter.json"
HISTORY_FILE = "history.json"
MIN_TARGET_WORDS = 1000
MAX_TARGET_WORDS = 1300
EXPAND_THRESHOLD_WORDS = 850

ACTIVE_CATEGORIES = [
    "Technology & Gadgets",
    "Online Earning & Freelancing",
]

# 80% Technology & Gadgets, 20% Online Earning & Freelancing
CATEGORY_WEIGHTS = [80, 20]

# एक ही निश लगातार अधिकतम कितनी बार आ सकती है (2 = लगातार 3वीं बार वही निश नहीं आएगी)
MAX_CONSECUTIVE_SAME_CATEGORY = 2

CATEGORY_IMAGES = {
    "Technology & Gadgets": (
        "https://images.unsplash.com/photo-1518770660439-4636190af475?w=1200&h=630&fit=crop"
    ),
    "Online Earning & Freelancing": (
        "https://images.unsplash.com/photo-1522202176988-66273c2fd55f?w=1200&h=630&fit=crop"
    ),
}


def get_current_serial() -> int:
  """वर्तमान सीरियल नंबर पढ़ता है (बिना बढ़ाए)"""
  if os.path.exists(COUNTER_FILE):
    try:
      with open(COUNTER_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
        return max(1, int(data.get("serial", 1)))
    except Exception as e:
      print(
          f"⚠️ [WARNING] Failed to read {COUNTER_FILE}, defaulting to 1: {e}"
      )
      return 1
  return 1


def save_next_serial(current_serial: int) -> None:
  """सफल रन के बाद अगला सीरियल नंबर सेव करता है"""
  try:
    with open(COUNTER_FILE, "w", encoding="utf-8") as f:
      json.dump({"serial": current_serial + 1}, f, indent=4)
    print(f"💾 [INFO] Updated {COUNTER_FILE} to serial {current_serial + 1}")
  except Exception as e:
    print(f"⚠️ [WARNING] Counter save failed: {e}")


def load_history_data() -> dict:
  """history.json से पिछले टाइटल्स और हाल की श्रेणियाँ पढ़ता है"""
  default_data = {"titles": [], "recent_categories": []}
  if os.path.exists(HISTORY_FILE):
    try:
      with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
        titles = data.get("titles", [])
        categories = data.get("recent_categories", [])
        clean_titles = (
            [str(t).strip() for t in titles if str(t).strip()]
            if isinstance(titles, list)
            else []
        )
        clean_categories = (
            [str(c).strip() for c in categories if str(c).strip()]
            if isinstance(categories, list)
            else []
        )
        return {
            "titles": clean_titles,
            "recent_categories": clean_categories,
        }
    except Exception as e:
      print(f"⚠️ [WARNING] Failed to read {HISTORY_FILE}: {e}")
  return default_data


def save_to_history(new_title: str, category_used: str = "") -> None:
  """सफल पब्लिश के बाद नया टाइटल और श्रेणी history.json में सेव करता है"""
  try:
    history_data = load_history_data()
    titles = history_data["titles"]
    recent_categories = history_data["recent_categories"]

    if new_title not in titles:
      titles.append(new_title)
    if category_used:
      recent_categories.append(category_used)

    # अंतिम 100 टाइटल्स और अंतिम 50 श्रेणियाँ सुरक्षित रखें
    titles = titles[-100:]
    recent_categories = recent_categories[-50:]

    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
      json.dump(
          {
              "titles": titles,
              "recent_categories": recent_categories,
          },
          f,
          ensure_ascii=False,
          indent=2,
      )
    print(f"💾 [INFO] Saved topic to {HISTORY_FILE}: {new_title}")
  except Exception as e:
    print(f"⚠️ [WARNING] History save failed: {e}")


def choose_category_with_anti_streak(recent_categories: list) -> str:
  """अनुपात (weights) के साथ निश चुनता है, लेकिन लगातार दोहराव की सीमा पार होने पर रोकता है"""
  if not ACTIVE_CATEGORIES:
    raise ValueError("ACTIVE_CATEGORIES is empty!")

  if len(ACTIVE_CATEGORIES) == 1:
    return ACTIVE_CATEGORIES[0]

  blocked_category = None
  if (
      MAX_CONSECUTIVE_SAME_CATEGORY > 0
      and len(recent_categories) >= MAX_CONSECUTIVE_SAME_CATEGORY
  ):
    last_n = recent_categories[-MAX_CONSECUTIVE_SAME_CATEGORY:]
    if len(set(last_n)) == 1:
      blocked_category = last_n[0]

  eligible_categories = []
  eligible_weights = []

  for idx, cat in enumerate(ACTIVE_CATEGORIES):
    if cat == blocked_category:
      continue
    eligible_categories.append(cat)
    w = CATEGORY_WEIGHTS[idx] if idx < len(CATEGORY_WEIGHTS) else 1
    eligible_weights.append(max(0, w))

  if not eligible_categories or sum(eligible_weights) <= 0:
    fallback_pool = (
        [c for c in ACTIVE_CATEGORIES if c != blocked_category]
        or ACTIVE_CATEGORIES
    )
    return random.choice(fallback_pool)

  if blocked_category:
    print(
        f"🔁 [ANTI-STREAK] '{blocked_category}' appeared"
        f" {MAX_CONSECUTIVE_SAME_CATEGORY} times in a row. Switching to an"
        " eligible category."
    )

  return random.choices(eligible_categories, weights=eligible_weights, k=1)[0]


def clean_title_for_compare(title: str) -> str:
  """तुलना करने के लिए 'Post #001 - ' जैसा प्रीफिक्स हटाता है"""
  cleaned = re.sub(r"^Post\s*#\d+\s*[-–:]\s*", "", title, flags=re.IGNORECASE)
  return cleaned.strip().lower()


def is_duplicate_topic(
    new_title: str, past_titles: list, threshold: float = 0.65
) -> bool:
  """जांचता है कि नया टाइटल पुराने किसी टाइटल से बहुत अधिक मिलता-जुलता तो नहीं है"""
  new_clean = clean_title_for_compare(new_title)
  if not new_clean:
    return False

  for old in past_titles:
    old_clean = clean_title_for_compare(old)
    if not old_clean:
      continue
    if new_clean == old_clean:
      return True
    similarity = SequenceMatcher(None, new_clean, old_clean).ratio()
    if similarity >= threshold:
      return True
  return False


def count_html_words(html_text: str) -> int:
  """HTML टैग्स हटाकर हिंदी व अंग्रेजी शब्दों की अनुमानित संख्या गिनता है"""
  plain_text = re.sub(r"<[^>]+>", " ", html_text)
  plain_text = re.sub(r"&[a-zA-Z0-9#]+;", " ", plain_text)
  words = re.findall(
      r"[\u0900-\u097F]+|[A-Za-z0-9]+(?:[.,:/-][A-Za-z0-9]+)*", plain_text
  )
  return len(words)


def build_prompt(
    chosen_category: str,
    post_serial: int,
    past_titles: list,
    expand_short: bool = False,
) -> str:
  """1000 से 1300 शब्दों के बीच विस्तृत हिंदी ब्लॉग के लिए प्रॉम्प्ट तैयार करता है"""
  if "Online Earning" in chosen_category:
    domain_rule = (
        "यह ONLINE EARNING & FREELANCING (डिजिटल स्किल्स, फ्रीलांसिंग और वैध ऑनलाइन काम) पर लेख है।\n"
        "शीर्षक या लेख में किसी भी निश्चित कमाई की रकम (जैसे ₹/महीना, दिन की कमाई या आय की गारंटी) का उल्लेख न करें। "
        "'रातोंरात अमीर बनने', संदिग्ध ऐप या आसान कमाई के दावों से बचें। "
        "स्किल सीखने, पोर्टफोलियो बनाने, क्लाइंट/प्लेटफ़ॉर्म की समझ और सुरक्षा पर व्यावहारिक जानकारी दें।\n"
    )
  else:
    domain_rule = (
        "यह TECHNOLOGY & GADGETS (तकनीक, ऐप्स, टूल्स और डिजिटल उपयोग) पर लेख है।\n"
        "व्यावहारिक उपयोग, सेटिंग्स, सुरक्षा और रोज़मर्रा के काम को आसान बनाने वाले तरीकों पर ध्यान दें।\n"
    )

  specific_instructions = (
      domain_rule
      + "लेख की भाषा सरल, व्यावहारिक, विश्वसनीय और SEO के अनुकूल रखें। क्लिकबेट या बढ़ा-चढ़ाकर किए गए दावों से बचें।\n"
      "इन बिंदुओं को विस्तार, उदाहरणों और स्पष्ट व्याख्या के साथ लिखें:\n"
      "1. परिचय (Introduction) - विषय का महत्व (~140 शब्द)\n"
      "2. मुख्य अवधारणा और गहराई से समझ (Core Concept & Detailed Breakdown) (~220 शब्द)\n"
      "3. चरण-दर-चरण तरीका या वास्तविक उदाहरण (Step-by-Step Guide / Real-life Example) (~240 शब्द)\n"
      "4. फायदे, सीमाएं या ध्यान रखने योग्य बातें (Pros, Tips & Things to Watch Out For) (~200 शब्द)\n"
      "5. सामान्य गलतियां और उनसे बचाव (Common Mistakes to Avoid) (~160 शब्द)\n"
      "6. अक्सर पूछे जाने वाले प्रश्न (FAQ - 4 उपयोगी प्रश्न व उत्तर) (~180 शब्द)\n"
      "7. निष्कर्ष (Conclusion) (~100 शब्द)"
  )

  avoid_section = ""
  if past_titles:
    recent_titles = [clean_title_for_compare(t) for t in past_titles[-40:]]
    formatted_list = "\n".join(f"- {t}" for t in recent_titles if t)
    avoid_section = (
        "\nIMPORTANT TOPIC RESTRICTION (डुप्लिकेट टॉपिक से बचें):\n"
        "नीचे दिए गए विषयों पर पहले ही आर्टिकल लिखे जा चुके हैं। इनमें से कोई भी टॉपिक "
        "या इनसे मिलता-जुलता विषय दोबारा न चुनें — बिल्कुल नया और अलग सब-टॉपिक चुनें:\n"
        f"{formatted_list}\n"
    )

  length_rule = (
      "IMPORTANT: पूरा लेख (body_html) strictly 1000 से 1300 शब्दों के बीच होना चाहिए (आदर्श लक्ष्य: ~1150 शब्द)। "
      "संक्षेप में न लिखें; हर सेक्शन में स्पष्ट उदाहरण, व्यावहारिक सलाह और पूरी व्याख्या दें।"
  )
  if expand_short:
    length_rule += (
        " पिछला ड्राफ्ट बहुत छोटा था, इसलिए इस बार हर सेक्शन को और अधिक उदाहरणों, "
        "स्पष्टीकरण और FAQ के साथ विस्तार दें ताकि शब्द संख्या 1000 से 1300 शब्दों के बीच पहुंचे।"
    )

  return (
      f"तुम एक अनुभवी हिंदी SEO ब्लॉगर हो। '{chosen_category}' विषय के अंतर्गत एक नया, उपयोगी और जानकारीपूर्ण "
      f"सब-टॉपिक चुनो और उस पर हिंदी में विस्तृत ब्लॉग पोस्ट लिखो।\n"
      f"{avoid_section}\n"
      f"{length_rule}\n"
      f"{specific_instructions}\n\n"
      "अपना उत्तर STRICTLY एक वैध raw JSON ऑब्जेक्ट के रूप में दो:\n"
      "{{\n"
      f'  "title": "Post #{post_serial:03d} - आकर्षक और SEO फ्रेंडली हिंदी शीर्षक (बिना कमाई के आंकड़ों या ₹ के दावे के)",\n'
      f'  "category": "{chosen_category}",\n'
      '  "body_html": "साफ HTML में 1000-1300 शब्दों का विस्तृत ब्लॉग लेख (<h2>, <h3>, <p>, <ul>, <li>, <strong>, <em> टैग्स का सही उपयोग करें; <h1> टैग न लगाएं)."\n'
      "}}\n\n"
      "नियम:\n"
      "1. केवल raw valid JSON दें।\n"
      "2. ```json या ``` जैसे markdown code fences का उपयोग न करें।\n"
      '3. HTML attributes के अंदर आने वाले quotes को सही तरह escape करें (जैसे \\")।'
  )


def _escape_control_chars_in_strings(text: str) -> str:
  """JSON स्ट्रिंग लिटरल्स के अंदर मौजूद अनएस्केप्ड newlines/tabs को सुरक्षित बनाता है"""
  result = []
  in_string = False
  escape_next = False

  for ch in text:
    if escape_next:
      result.append(ch)
      escape_next = False
      continue
    if ch == "\\":
      result.append(ch)
      escape_next = True
      continue
    if ch == '"':
      in_string = not in_string
      result.append(ch)
      continue
    if in_string and ch == "\n":
      result.append("\\n")
      continue
    if in_string and ch == "\r":
      result.append("\\r")
      continue
    if in_string and ch == "\t":
      result.append("\\t")
      continue
    result.append(ch)

  return "".join(result)


def extract_json_object(raw_text: str) -> dict:
  """रिस्पॉन्स टेक्स्ट से JSON ऑब्जेक्ट निकालकर सुरक्षित रूप से पार्स करता है"""
  cleaned = re.sub(
      r"^\s*```(?:json)?\s*", "", raw_text.strip(), flags=re.IGNORECASE
  )
  cleaned = re.sub(r"\s*```\s*$", "", cleaned).strip()

  start_idx = cleaned.find("{")
  end_idx = cleaned.rfind("}")
  if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
    cleaned = cleaned[start_idx : end_idx + 1]

  try:
    return json.loads(cleaned, strict=False)
  except json.JSONDecodeError:
    sanitized = _escape_control_chars_in_strings(cleaned)
    return json.loads(sanitized, strict=False)


def call_gemini_json(url: str, headers: dict, prompt: str) -> dict:
  """Gemini API को कॉल करके JSON रिस्पॉन्स पार्स करता है"""
  payload = {
      "contents": [{"parts": [{"text": prompt}]}],
      "generationConfig": {
          "temperature": 0.75,
          "maxOutputTokens": 8192,
          "responseMimeType": "application/json",
      },
  }

  response = requests.post(
      url, json=payload, headers=headers, timeout=API_TIMEOUT
  )

  if response.status_code in [400, 401, 403]:
    raise ValueError(
        f"❌ API Client Error ({response.status_code}): {response.text}"
    )

  response.raise_for_status()
  data = response.json()

  candidates = data.get("candidates", [])
  if not candidates:
    raise ValueError(f"No candidates returned by API: {data}")

  parts = candidates[0].get("content", {}).get("parts", [])
  if not parts or "text" not in parts[0]:
    raise ValueError(f"Invalid or empty response structure from API: {data}")

  return extract_json_object(parts[0]["text"])


def generate_blog_content(post_serial: int, history_data: dict):
  gemini_key = os.getenv("GEMINI_KEY")
  if not gemini_key:
    raise ValueError("❌ GEMINI_KEY environment variable missing!")

  past_titles = history_data.get("titles", [])
  recent_categories = history_data.get("recent_categories", [])

  url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gemini_key}"
  headers = {"Content-Type": "application/json"}

  chosen_category = choose_category_with_anti_streak(recent_categories)
  featured_image_url = CATEGORY_IMAGES.get(
      chosen_category,
      "https://images.unsplash.com/photo-1486312338219-ce68d2c6f44d?w=1200&h=630&fit=crop",
  )

  print(
      f"🔍 [DEBUG] Requesting Gemini API for Post #{post_serial:03d} under domain:"
      f" {chosen_category} (Loaded {len(past_titles)} past topics)..."
  )

  for attempt in range(1, MAX_RETRIES + 1):
    try:
      prompt = build_prompt(
          chosen_category, post_serial, past_titles, expand_short=False
      )
      parsed_data = call_gemini_json(url, headers, prompt)

      title = (
          str(
              parsed_data.get(
                  "title", f"Post #{post_serial:03d} - ट्रेंडिंग ब्लॉग पोस्ट"
              )
          ).strip()
          or f"Post #{post_serial:03d} - ट्रेंडिंग ब्लॉग पोस्ट"
      )

      if is_duplicate_topic(title, past_titles):
        raise ValueError(
            f"Duplicate or too-similar topic generated: '{title}'. Retrying for a fresh topic..."
        )

      category_used = (
          str(parsed_data.get("category", chosen_category)).strip()
          or chosen_category
      )
      body_html = str(parsed_data.get("body_html", "")).strip()

      if not body_html:
        raise ValueError("Parsed JSON contains empty 'body_html'")

      word_count = count_html_words(body_html)
      print(f"📝 [INFO] Initial generated word count: ~{word_count} words")

      if word_count < EXPAND_THRESHOLD_WORDS:
        print(
            "⚠️ [INFO] Word count below threshold"
            f" ({EXPAND_THRESHOLD_WORDS}). Requesting an expanded version..."
        )
        expand_prompt = build_prompt(
            chosen_category, post_serial, past_titles, expand_short=True
        )
        expanded_data = call_gemini_json(url, headers, expand_prompt)
        expanded_html = str(expanded_data.get("body_html", "")).strip()
        if expanded_html:
          expanded_words = count_html_words(expanded_html)
          print(f"📝 [INFO] Expanded word count: ~{expanded_words} words")
          if expanded_words > word_count:
            body_html = expanded_html
            expanded_title = str(expanded_data.get("title", "")).strip()
            if expanded_title and not is_duplicate_topic(
                expanded_title, past_titles
            ):
              title = expanded_title
            word_count = expanded_words

      print(
          f"📊 [SUMMARY] Final article length: ~{word_count} words "
          f"(Target: {MIN_TARGET_WORDS}-{MAX_TARGET_WORDS} words)"
      )

      featured_image_html = (
          f'<div style="text-align: center; margin-bottom: 20px;">'
          f'<img src="{featured_image_url}" alt="{title}" '
          f'style="max-width:100%; height:auto; border-radius:8px;" /></div>\n'
      )
      final_html_body = featured_image_html + body_html

      return title, final_html_body, category_used

    except (RequestException, json.JSONDecodeError, ValueError) as e:
      print(f"⚠️ [Attempt {attempt}/{MAX_RETRIES}] Request/Parsing failed: {e}")
      if attempt == MAX_RETRIES:
        print("❌ [ERROR] Max retries reached. Failing process...")
        raise
      sleep_time = 15 * attempt if "503" in str(e) else 5 * attempt
      print(f"🔄 Retrying in {sleep_time} seconds...")
      time.sleep(sleep_time)


def publish_via_email(title, content_html) -> bool:
  """Publish blog post using Blogger's Mail-to-Blogger feature via Gmail SMTP"""
  gmail_user = os.getenv("GMAIL_USER")
  gmail_pass = os.getenv("GMAIL_PASS")
  blogger_email = os.getenv("BLOGGER_EMAIL")

  if not all([gmail_user, gmail_pass, blogger_email]):
    print(
        "⚠️ [SKIP] Email credentials incomplete. Cannot auto-publish via Email."
    )
    return False

  print("📧 [System] Sending post to Blogger via Email...")

  msg = MIMEMultipart()
  msg["From"] = gmail_user
  msg["To"] = blogger_email
  msg["Subject"] = title
  msg.attach(MIMEText(content_html, "html", "utf-8"))

  try:
    server = smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
    server.starttls()
    server.login(gmail_user, gmail_pass)
    server.send_message(msg)
    server.quit()
    print("🎉 [SUCCESS] Post successfully published to Blogger via Email!")
    return True
  except Exception as e:
    print(f"❌ [ERROR] Failed to send email to Blogger: {e}")
    return False


def main():
  print("==========================================")
  print("🔍 [DEBUG] Step 1: Checking Environment Variables...")
  print(f"👉 GEMINI_KEY Present: {bool(os.getenv('GEMINI_KEY'))}")
  print(f"👉 GMAIL_USER: {os.getenv('GMAIL_USER')}")
  print(f"👉 GMAIL_PASS Present: {bool(os.getenv('GMAIL_PASS'))}")
  print(f"👉 BLOGGER_EMAIL: {os.getenv('BLOGGER_EMAIL')}")
  print("==========================================")
  print("🚀 [System] Starting Auto SEO Blog Publisher...")

  try:
    post_serial = get_current_serial()
    history_data = load_history_data()
    title, body_html, category_used = generate_blog_content(
        post_serial, history_data
    )
    print("✅ Content generated successfully!")
    print(f"📌 Serial Number: #{post_serial:03d}")
    print(f"📌 Generated Title: {title}")
    print(f"📂 Category Used: {category_used}")

    sent = publish_via_email(title, body_html)
    if sent:
      save_next_serial(post_serial)
      save_to_history(title, category_used)
    else:
      print(
          "⚠️ [INFO] Post was not sent; counter.json and history.json were not"
          " updated."
      )
      sys.exit(1)

  except Exception as e:
    print(f"❌ Execution failed: {e}")
    sys.exit(1)


if __name__ == "__main__":
  main()
