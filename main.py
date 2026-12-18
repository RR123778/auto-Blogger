from difflib import SequenceMatcher
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import html
import json
import os
import random
import re
import smtplib
import sys
import time
import requests
from requests.exceptions import RequestException

API_TIMEOUT = 180
MAX_RETRIES = 3
COUNTER_FILE = "counter.json"
HISTORY_FILE = "history.json"
READY_FILE = "post_ready.html"
MIN_TARGET_WORDS = 1000
MAX_TARGET_WORDS = 1350
EXPAND_THRESHOLD_WORDS = 850
MAX_INTERNAL_LINKS = 3

ACTIVE_CATEGORIES = [
    "Technology & Gadgets",
    "Online Earning & Freelancing",
]
CATEGORY_WEIGHTS = [80, 20]
MAX_CONSECUTIVE_SAME_CATEGORY = 2

CONTENT_FORMATS = [
    "How-To Step-by-Step Guide",
    "Practical Comparison (Option A vs Option B)",
    "Common Mistakes, Fixes & Troubleshooting",
    "Beginner Setup & Buyer Checklist",
]

CATEGORY_IMAGES = {
    "Technology & Gadgets": (
        "https://images.unsplash.com/photo-1518770660439-4636190af475?w=1200&h=630&fit=crop"
    ),
    "Online Earning & Freelancing": (
        "https://images.unsplash.com/photo-1522202176988-66273c2fd55f?w=1200&h=630&fit=crop"
    ),
}

BANNED_EARNING_PHRASES = [
    "100% guarantee",
    "guaranteed income",
    "instant rich",
    "overnight rich",
    "no work money",
    "pakka kamai",
    "पक्की कमाई",
    "गारंटीड इनकम",
    "बिना मेहनत लाखों",
]


def resolve_blogger_feed_url() -> str:
  feed_url = (os.getenv("BLOG_FEED_URL") or "").strip()
  if feed_url:
    return feed_url
  blog_url = (os.getenv("BLOGGER_BLOG_URL") or "").strip().rstrip("/")
  if not blog_url:
    return ""
  if "/feeds/posts/default" in blog_url:
    return blog_url
  return f"{blog_url}/feeds/posts/default?alt=json&max-results=100"


def detect_category_from_labels(labels: list[str]) -> str:
  joined = " ".join(labels).lower()
  if any(k in joined for k in ["earn", "freelance", "income", "कमाई", "job"]):
    return "Online Earning & Freelancing"
  return "Technology & Gadgets"


def sync_blogger_feed_to_history(history_data: dict) -> dict:
  feed_url = resolve_blogger_feed_url()
  if not feed_url:
    print("ℹ️ [FEED] No BLOG_FEED_URL or BLOGGER_BLOG_URL set; skipping.")
    return history_data

  try:
    resp = requests.get(
        feed_url,
        timeout=20,
        headers={"User-Agent": "Mozilla/5.0 (AutoBloggerSync/1.0)"},
    )
    resp.raise_for_status()
    payload = resp.json()
    entries = payload.get("feed", {}).get("entry", [])
    if not isinstance(entries, list):
      return history_data

    posts = history_data.get("posts", [])
    titles = history_data.get("titles", [])
    by_title = {
        p.get("title", "").strip().lower(): p for p in posts if p.get("title")
    }
    by_url = {p.get("url", "").strip(): p for p in posts if p.get("url")}

    synced = 0
    for entry in entries:
      title = str(entry.get("title", {}).get("$t", "")).strip()
      if not title:
        continue

      post_url = ""
      for link in entry.get("link", []):
        if link.get("rel") == "alternate" and link.get("href"):
          post_url = str(link["href"]).strip()
          break

      labels = [
          str(c.get("term", "")).strip()
          for c in entry.get("category", [])
          if isinstance(c, dict) and c.get("term")
      ]
      inferred_cat = detect_category_from_labels(labels)

      key = title.lower()
      if post_url and post_url in by_url:
        by_url[post_url]["title"] = title
        if not by_url[post_url].get("category"):
          by_url[post_url]["category"] = inferred_cat
        synced += 1
      elif key in by_title:
        if post_url:
          by_title[key]["url"] = post_url
        if not by_title[key].get("category"):
          by_title[key]["category"] = inferred_cat
        synced += 1
      else:
        record = {
            "title": title,
            "category": inferred_cat,
            "keyword": "",
            "url": post_url,
        }
        posts.append(record)
        by_title[key] = record
        if post_url:
          by_url[post_url] = record
        synced += 1

      if title not in titles:
        titles.append(title)

    history_data["posts"] = posts[-150:]
    history_data["titles"] = titles[-150:]
    print(f"🔄 [FEED] Synced {synced} live posts from Blogger feed.")
  except Exception as e:
    print(f"⚠️ [FEED] Auto-sync skipped: {e}")

  return history_data


def get_current_serial() -> int:
  if os.path.exists(COUNTER_FILE):
    try:
      with open(COUNTER_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
        return max(1, int(data.get("serial", 1)))
    except Exception as e:
      print(f"⚠️ [WARNING] Failed to read {COUNTER_FILE}: {e}")
  return 1


def save_next_serial(current_serial: int) -> None:
  try:
    with open(COUNTER_FILE, "w", encoding="utf-8") as f:
      json.dump({"serial": current_serial + 1}, f, indent=4)
    print(f"💾 [INFO] Updated {COUNTER_FILE} to serial {current_serial + 1}")
  except Exception as e:
    print(f"⚠️ [WARNING] Counter save failed: {e}")


def load_history_data() -> dict:
  default_data = {
      "titles": [],
      "keywords": [],
      "recent_categories": [],
      "posts": [],
  }
  if os.path.exists(HISTORY_FILE):
    try:
      with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
        clean_posts = []
        for p in data.get("posts", []):
          if isinstance(p, dict) and str(p.get("title", "")).strip():
            clean_posts.append({
                "title": str(p.get("title", "")).strip(),
                "category": str(p.get("category", "")).strip(),
                "keyword": str(p.get("keyword", "")).strip().lower(),
                "url": str(p.get("url", "")).strip(),
            })
        return {
            "titles": [
                str(t).strip() for t in data.get("titles", []) if str(t).strip()
            ],
            "keywords": [
                str(k).strip().lower()
                for k in data.get("keywords", [])
                if str(k).strip()
            ],
            "recent_categories": [
                str(c).strip()
                for c in data.get("recent_categories", [])
                if str(c).strip()
            ],
            "posts": clean_posts,
        }
    except Exception as e:
      print(f"⚠️ [WARNING] Failed to read {HISTORY_FILE}: {e}")
  return default_data


def save_history_snapshot(history_data: dict) -> None:
  try:
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
      json.dump(
          {
              "titles": history_data.get("titles", [])[-150:],
              "keywords": history_data.get("keywords", [])[-150:],
              "recent_categories": history_data.get("recent_categories", [])[-60:],
              "posts": history_data.get("posts", [])[-150:],
          },
          f,
          ensure_ascii=False,
          indent=2,
      )
  except Exception as e:
    print(f"⚠️ [WARNING] History save failed: {e}")


def save_to_history(
    history_data: dict,
    new_title: str,
    category_used: str = "",
    primary_keyword: str = "",
    post_url: str = "",
) -> None:
  titles = history_data.get("titles", [])
  keywords = history_data.get("keywords", [])
  recent_categories = history_data.get("recent_categories", [])
  posts = history_data.get("posts", [])

  if new_title and new_title not in titles:
    titles.append(new_title)
  if primary_keyword and primary_keyword.lower() not in keywords:
    keywords.append(primary_keyword.lower())
  if category_used:
    recent_categories.append(category_used)

  if new_title and new_title not in {p["title"] for p in posts}:
    posts.append({
        "title": new_title,
        "category": category_used,
        "keyword": primary_keyword.lower(),
        "url": post_url.strip(),
    })

  history_data["titles"] = titles
  history_data["keywords"] = keywords
  history_data["recent_categories"] = recent_categories
  history_data["posts"] = posts
  save_history_snapshot(history_data)
  print(f"💾 [INFO] Saved topic to {HISTORY_FILE}: {new_title}")


def clean_display_title(title: str) -> str:
  return re.sub(r"^Post\s*#\d+\s*[-–:]\s*", "", title, flags=re.IGNORECASE).strip()


def select_internal_links(
    posts: list, current_category: str, limit: int = MAX_INTERNAL_LINKS
) -> list:
  linked_posts = [
      p
      for p in posts
      if p.get("url", "").startswith(("http://", "https://"))
      and p.get("title")
  ]
  if not linked_posts:
    return []
  same_cat = [
      p for p in reversed(linked_posts) if p.get("category") == current_category
  ]
  other_cat = [
      p for p in reversed(linked_posts) if p.get("category") != current_category
  ]
  return (same_cat + other_cat)[:limit]


def build_related_posts_html(internal_links: list) -> str:
  if not internal_links:
    return ""
  items = []
  for post in internal_links:
    safe_url = html.escape(post["url"], quote=True)
    safe_title = html.escape(clean_display_title(post["title"]))
    items.append(
        f'<li style="margin-bottom:8px;">'
        f'<a href="{safe_url}" style="color:#0b57d0;text-decoration:none;font-weight:600;">'
        f"{safe_title}</a></li>"
    )
  return (
      '\n<div style="margin-top:28px;padding:16px 20px;border:1px solid #e0e0e0;'
      'border-radius:8px;background:#f9fafb;">'
      '<h3 style="margin-top:0;margin-bottom:10px;">यह भी पढ़ें (Related Guides)</h3>'
      f'<ul style="margin:0;padding-left:20px;">{"".join(items)}</ul>'
      "</div>\n"
  )


def choose_category_with_anti_streak(recent_categories: list) -> str:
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

  eligible_categories, eligible_weights = [], []
  for idx, cat in enumerate(ACTIVE_CATEGORIES):
    if cat == blocked_category:
      continue
    eligible_categories.append(cat)
    w = CATEGORY_WEIGHTS[idx] if idx < len(CATEGORY_WEIGHTS) else 1
    eligible_weights.append(max(0, w))

  if not eligible_categories or sum(eligible_weights) <= 0:
    fallback = [
        c for c in ACTIVE_CATEGORIES if c != blocked_category
    ] or ACTIVE_CATEGORIES
    return random.choice(fallback)

  if blocked_category:
    print(
        f"🔁 [ANTI-STREAK] Switching away from '{blocked_category}' after "
        f"{MAX_CONSECUTIVE_SAME_CATEGORY} consecutive posts."
    )
  return random.choices(eligible_categories, weights=eligible_weights, k=1)[0]


def clean_title_for_compare(title: str) -> str:
  cleaned = re.sub(r"^Post\s*#\d+\s*[-–:]\s*", "", title, flags=re.IGNORECASE)
  cleaned = re.sub(r"[^\w\s\u0900-\u097F]", " ", cleaned.lower())
  return re.sub(r"\s+", " ", cleaned).strip()


def token_jaccard_similarity(a: str, b: str) -> float:
  tokens_a, tokens_b = set(a.split()), set(b.split())
  if not tokens_a or not tokens_b:
    return 0.0
  return len(tokens_a & tokens_b) / len(tokens_a | tokens_b)


def is_duplicate_topic(
    new_title: str,
    past_titles: list,
    primary_keyword: str = "",
    past_keywords: list | None = None,
    threshold: float = 0.62,
) -> bool:
  new_clean = clean_title_for_compare(new_title)
  if not new_clean:
    return False

  kw_clean = clean_title_for_compare(primary_keyword)
  if kw_clean and past_keywords:
    for old_kw in past_keywords:
      old_kw_clean = clean_title_for_compare(old_kw)
      if old_kw_clean and (
          kw_clean == old_kw_clean
          or token_jaccard_similarity(kw_clean, old_kw_clean) >= 0.75
      ):
        return True

  for old in past_titles:
    old_clean = clean_title_for_compare(old)
    if not old_clean:
      continue
    if (
        SequenceMatcher(None, new_clean, old_clean).ratio() >= threshold
        or token_jaccard_similarity(new_clean, old_clean) >= 0.55
    ):
      return True
  return False


def count_html_words(html_text: str) -> int:
  plain_text = re.sub(r"<[^>]+>", " ", html_text)
  plain_text = re.sub(r"&[a-zA-Z0-9#]+;", " ", plain_text)
  words = re.findall(
      r"[\u0900-\u097F]+|[A-Za-z0-9]+(?:[.,:/-][A-Za-z0-9]+)*", plain_text
  )
  return len(words)


def validate_seo_quality(
    title: str,
    meta_description: str,
    body_html: str,
    category_used: str,
    word_count: int,
) -> list[str]:
  issues = []
  if len(title.strip()) < 25:
    issues.append("Title too short")
  if not (90 <= len(meta_description.strip()) <= 185):
    issues.append("Meta description length out of range")
  if word_count < EXPAND_THRESHOLD_WORDS:
    issues.append(f"Word count low ({word_count})")
  if "<h2" not in body_html.lower():
    issues.append("Missing H2")
  if "<table" not in body_html.lower():
    issues.append("Missing HTML table")
  if "<h1" in body_html.lower():
    issues.append("Body contains H1")

  plain_lower = re.sub(r"<[^>]+>", " ", body_html).lower()
  if "Online Earning" in category_used:
    for phrase in BANNED_EARNING_PHRASES:
      if phrase in plain_lower:
        issues.append(f"Disallowed earning claim: {phrase}")
  return issues


def build_prompt(
    chosen_category: str,
    content_format: str,
    post_serial: int,
    past_titles: list,
    past_keywords: list,
    internal_links: list | None = None,
    locked_topic: dict | None = None,
    expand_short: bool = False,
) -> str:
  if "Online Earning" in chosen_category:
    domain_rule = (
        "यह ONLINE EARNING & FREELANCING पर लेख है। निश्चित कमाई (₹/महीना, गारंटीड आय) का दावा न करें। "
        "स्किल, पोर्टफोलियो, नीति और जोखिम स्पष्ट बताएं।\n"
    )
  else:
    domain_rule = (
        "यह TECHNOLOGY & GADGETS पर लेख है। व्यावहारिक उपयोग, privacy/security settings, "
        "trade-offs और real-world scenarios पर ध्यान दें।\n"
    )

  avoid_titles = "\n".join(
      f"- {clean_title_for_compare(t)}" for t in past_titles[-45:] if t
  )
  avoid_keywords = ", ".join(past_keywords[-45:])

  internal_link_section = ""
  if internal_links:
    formatted_links = "\n".join(
        f'- "{clean_display_title(p["title"])}" -> {p["url"]}'
        for p in internal_links
    )
    internal_link_section = (
        "\nINTERNAL LINKING (जहाँ स्वाभाविक लगे, लेख में 1-2 links जोड़ें):\n"
        f"{formatted_links}\n"
        'केवल दिए गए exact URLs का उपयोग <a href="...">anchor text</a> में करें।\n'
    )

  lock_section = ""
  if locked_topic:
    lock_section = (
        "\nLOCKED TOPIC (यही विषय और keyword रखें, सिर्फ गहराई बढ़ाएं):\n"
        f"- Primary Keyword: {locked_topic.get('primary_keyword', '')}\n"
        f"- Title: {locked_topic.get('title', '')}\n"
    )

  length_rule = (
      "पूरा लेख (body_html) strictly 1050 से 1300 शब्दों के बीच रखें।"
      + (
          " पिछला ड्राफ्ट अधूरा था; table, step-by-step details और 4 FAQ जोड़ें।"
          if expand_short
          else ""
      )
  )

  return (
      f"तुम एक अनुभवी हिंदी SEO ब्लॉगर हो। '{chosen_category}' के अंतर्गत '{content_format}' "
      f"फ़ॉर्मेट में एक high-intent हिंदी ब्लॉग पोस्ट लिखो।\n"
      f"{domain_rule}{lock_section}{internal_link_section}\n"
      f"DUPLICATE AVOIDANCE:\nइन विषयों से बचें:\n{avoid_titles}\n"
      f"इन keywords को न दोहराएं: {avoid_keywords}\n\n{length_rule}\n\n"
      "STRUCTURE: TL;DR बॉक्स, H2/H3, short paragraphs, कम से कम एक HTML <table>, "
      "आम गलतियां, 4 FAQ, निष्कर्ष और छोटा disclaimer।\n"
      "केवल valid raw JSON लौटाएं:\n"
      "{\n"
      f'  "title": "Post #{post_serial:03d} - SEO हिंदी शीर्षक",\n'
      '  "primary_keyword": "short high-intent query",\n'
      '  "meta_description": "135-160 characters summary",\n'
      '  "labels": ["label1", "label2", "label3"],\n'
      f'  "category": "{chosen_category}",\n'
      '  "body_html": "Clean HTML without <h1>"\n'
      "}"
  )


def _escape_control_chars_in_strings(text: str) -> str:
  result, in_string, escape_next = [], False, False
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
    elif in_string and ch == "\r":
      result.append("\\r")
    elif in_string and ch == "\t":
      result.append("\\t")
    else:
      result.append(ch)
  return "".join(result)


def extract_json_object(raw_text: str) -> dict:
  cleaned = re.sub(
      r"^\s*```(?:json)?\s*", "", raw_text.strip(), flags=re.IGNORECASE
  )
  cleaned = re.sub(r"\s*```\s*$", "", cleaned).strip()
  start_idx, end_idx = cleaned.find("{"), cleaned.rfind("}")
  if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
    cleaned = cleaned[start_idx : end_idx + 1]
  try:
    return json.loads(cleaned, strict=False)
  except json.JSONDecodeError:
    return json.loads(_escape_control_chars_in_strings(cleaned), strict=False)


def call_gemini_json(url: str, headers: dict, prompt: str) -> dict:
  payload = {
      "contents": [{"parts": [{"text": prompt}]}],
      "generationConfig": {
          "temperature": 0.65,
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
    raise ValueError(f"Invalid response structure: {data}")
  return extract_json_object(parts[0]["text"])


def generate_blog_content(post_serial: int, history_data: dict) -> dict:
  gemini_key = os.getenv("GEMINI_KEY")
  if not gemini_key:
    raise ValueError("❌ GEMINI_KEY environment variable missing!")

  past_titles = history_data.get("titles", [])
  past_keywords = history_data.get("keywords", [])
  recent_categories = history_data.get("recent_categories", [])
  past_posts = history_data.get("posts", [])

  url = (
      "https://generativelanguage.googleapis.com/v1beta/models/"
      f"gemini-2.5-flash:generateContent?key={gemini_key}"
  )
  headers = {"Content-Type": "application/json"}

  chosen_category = choose_category_with_anti_streak(recent_categories)
  content_format = random.choice(CONTENT_FORMATS)
  internal_links = select_internal_links(past_posts, chosen_category)
  featured_image_url = CATEGORY_IMAGES.get(
      chosen_category,
      "https://images.unsplash.com/photo-1486312338219-ce68d2c6f44d?w=1200&h=630&fit=crop",
  )

  for attempt in range(1, MAX_RETRIES + 1):
    try:
      prompt = build_prompt(
          chosen_category,
          content_format,
          post_serial,
          past_titles,
          past_keywords,
          internal_links=internal_links,
      )
      parsed = call_gemini_json(url, headers, prompt)

      title = str(parsed.get("title", "")).strip()
      primary_keyword = str(parsed.get("primary_keyword", "")).strip()
      meta_description = str(parsed.get("meta_description", "")).strip()
      labels = [
          str(x).strip() for x in parsed.get("labels", []) if str(x).strip()
      ]
      category_used = (
          str(parsed.get("category", chosen_category)).strip()
          or chosen_category
      )
      body_html = str(parsed.get("body_html", "")).strip()

      if not title or not body_html:
        raise ValueError("Missing title or body_html")
      if is_duplicate_topic(title, past_titles, primary_keyword, past_keywords):
        raise ValueError(f"Duplicate topic/keyword: '{title}'")

      word_count = count_html_words(body_html)
      issues = validate_seo_quality(
          title, meta_description, body_html, category_used, word_count
      )

      if issues:
        print(f"⚠️ [QUALITY GATE] Retrying revision for: {issues}")
        locked = {"title": title, "primary_keyword": primary_keyword}
        revise_prompt = build_prompt(
            category_used,
            content_format,
            post_serial,
            past_titles,
            past_keywords,
            internal_links=internal_links,
            locked_topic=locked,
            expand_short=True,
        )
        revised = call_gemini_json(url, headers, revise_prompt)
        revised_html = str(revised.get("body_html", "")).strip()
        revised_meta = str(
            revised.get("meta_description", meta_description)
        ).strip()
        if revised_html:
          body_html, meta_description = revised_html, revised_meta
          word_count = count_html_words(body_html)
        remaining_issues = validate_seo_quality(
            title, meta_description, body_html, category_used, word_count
        )
        if any("Disallowed earning claim" in i for i in remaining_issues):
          raise ValueError(f"Policy check failed after revision: {remaining_issues}")

      safe_alt = html.escape(title, quote=True)
      featured_image_html = (
          '<div style="text-align:center;margin-bottom:20px;">'
          f'<img src="{featured_image_url}" alt="{safe_alt}" '
          'style="max-width:100%;height:auto;border-radius:8px;" /></div>\n'
      )
      meta_comment = (
          f"<!-- SEO Meta Description: {html.escape(meta_description)} -->\n"
      )
      related_box_html = build_related_posts_html(internal_links)
      final_html_body = (
          meta_comment + featured_image_html + body_html + related_box_html
      )

      print(f"📊 [SUMMARY] Words: ~{word_count} | Keyword: {primary_keyword or 'N/A'}")
      return {
          "title": title,
          "body_html": final_html_body,
          "category": category_used,
          "keyword": primary_keyword,
          "meta_description": meta_description,
          "labels": labels,
      }
    except (RequestException, json.JSONDecodeError, ValueError) as e:
      print(f"⚠️ [Attempt {attempt}/{MAX_RETRIES}] Failed: {e}")
      if attempt == MAX_RETRIES:
        raise
      time.sleep(15 * attempt if "503" in str(e) else 5 * attempt)


def write_copy_paste_bundle(post: dict) -> None:
  labels_text = ", ".join(post.get("labels", []))
  bundle = (
      f"<!-- TITLE:\n{post['title']}\n-->\n"
      f"<!-- META DESCRIPTION:\n{post.get('meta_description', '')}\n-->\n"
      f"<!-- LABELS:\n{labels_text}\n-->\n\n{post['body_html']}"
  )
  with open(READY_FILE, "w", encoding="utf-8") as f:
    f.write(bundle)
  print(f"📋 [READY] Saved {READY_FILE}")


def publish_via_email(title: str, content_html: str) -> bool:
  gmail_user = os.getenv("GMAIL_USER")
  gmail_pass = os.getenv("GMAIL_PASS")
  blogger_email = os.getenv("BLOGGER_EMAIL")
  if not all([gmail_user, gmail_pass, blogger_email]):
    print("⚠️ [SKIP] Email credentials incomplete.")
    return False

  msg = MIMEMultipart()
  msg["From"] = gmail_user
  msg["To"] = blogger_email
  msg["Subject"] = title
  msg.attach(MIMEText(content_html, "html", "utf-8"))

  try:
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:
      server.starttls()
      server.login(gmail_user, gmail_pass)
      server.send_message(msg)
    print("🎉 [SUCCESS] Post published to Blogger via Email!")
    return True
  except Exception as e:
    print(f"❌ [ERROR] Failed to send email: {e}")
    return False


def main():
  print("🚀 [System] Starting Auto SEO Blog Publisher...")
  try:
    post_serial = get_current_serial()
    history_data = load_history_data()
    history_data = sync_blogger_feed_to_history(history_data)
    save_history_snapshot(history_data)

    post = generate_blog_content(post_serial, history_data)
    write_copy_paste_bundle(post)

    draft_mode = os.getenv("DRAFT_MODE", "false").lower() == "true"
    advance_on_draft = os.getenv("ADVANCE_ON_DRAFT", "false").lower() == "true"

    if draft_mode:
      print("📝 [DRAFT_MODE] SMTP skipped; preview saved to post_ready.html.")
      if advance_on_draft:
        save_next_serial(post_serial)
        save_to_history(
            history_data, post["title"], post["category"], post["keyword"]
        )
      return

    if publish_via_email(post["title"], post["body_html"]):
      save_next_serial(post_serial)
      save_to_history(
          history_data, post["title"], post["category"], post["keyword"]
      )
    else:
      sys.exit(1)
  except Exception as e:
    print(f"❌ Execution failed: {e}")
    sys.exit(1)


if __name__ == "__main__":
  main()
