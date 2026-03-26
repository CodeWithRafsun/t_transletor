import asyncio
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from gtts import gTTS
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)
from deep_translator import GoogleTranslator

# Load environment variables
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("No BOT_TOKEN found in .env file")

# ---------- Supported languages (from deep_translator) ----------
translator = GoogleTranslator()
# Get all supported languages as {name: code}
ALL_LANGUAGES = translator.get_supported_languages(as_dict=True)
# Also create a case‑insensitive name lookup
LANGUAGE_NAMES = {name.lower(): name for name in ALL_LANGUAGES.keys()}
LANGUAGE_CODES = {code.lower(): code for code in ALL_LANGUAGES.values()}
# For langlist – a sorted list of language names
SUPPORTED_LANGUAGES_LIST = sorted(ALL_LANGUAGES.keys())

# ---------- Persistent user data ----------
DATA_FILE = Path("history.json")

class UserData:
    def __init__(self):
        self.data = self._load()

    def _load(self):
        # If file doesn't exist or is empty, return empty dict
        if not DATA_FILE.exists():
            return {}
        # Check if file is empty
        if DATA_FILE.stat().st_size == 0:
            return {}
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except json.JSONDecodeError:
            # File is corrupted, return empty dict (will overwrite on save)
            return {}

    def _save(self):
        # Write atomically: write to temp file then replace
        temp_file = DATA_FILE.with_suffix(".tmp")
        try:
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, ensure_ascii=False)
            temp_file.replace(DATA_FILE)
        except Exception as e:
            print(f"Error saving data: {e}")

    def get_user(self, user_id):
        user_id = str(user_id)
        if user_id not in self.data:
            self.data[user_id] = {
                "lang": "English",          # default target language
                "lang_code": "en",          # corresponding code
                "mode": "translate",        # translate or tts
                "history": []
            }
            self._save()
        return self.data[user_id]

    def set_lang(self, user_id, lang_name, lang_code):
        user = self.get_user(user_id)
        user["lang"] = lang_name
        user["lang_code"] = lang_code
        self._save()

    def set_mode(self, user_id, mode):
        user = self.get_user(user_id)
        user["mode"] = mode
        self._save()

    def add_history(self, user_id, entry_type, input_text, output_text):
        user = self.get_user(user_id)
        user["history"].append({
            "timestamp": datetime.now().isoformat(),
            "type": entry_type,   # "translation" or "tts"
            "input": input_text,
            "output": output_text
        })
        # Keep only the last 100 entries to avoid bloating the file
        if len(user["history"]) > 100:
            user["history"] = user["history"][-100:]
        self._save()

    def clear_history(self, user_id):
        user = self.get_user(user_id)
        user["history"] = []
        self._save()

user_data = UserData()

# ---------- Helper functions ----------
async def send_typing_action(update: Update):
    """Show typing indicator while processing."""
    await update.effective_chat.send_action(action=ChatAction.TYPING)

async def translate_text(text, target_lang_code):
    """Translate text using deep_translator (run in thread)."""
    def _translate():
        return GoogleTranslator(source="auto", target=target_lang_code).translate(text)
    return await asyncio.to_thread(_translate)

async def text_to_speech(text, lang_code):
    """Generate voice file using gTTS (run in thread)."""
    def _tts():
        tts = gTTS(text=text, lang=lang_code, slow=False)
        with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmp:
            tts.save(tmp.name)
            return tmp.name
    return await asyncio.to_thread(_tts)

def get_language_code(lang_name):
    """Convert language name to code (case‑insensitive)."""
    name_lower = lang_name.lower()
    if name_lower in LANGUAGE_NAMES:
        return ALL_LANGUAGES[LANGUAGE_NAMES[name_lower]]
    # Try direct code lookup (e.g., "en")
    if name_lower in LANGUAGE_CODES:
        return LANGUAGE_CODES[name_lower]
    return None

# ---------- Command handlers ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Welcome message with feature explanation."""
    await update.message.reply_text(
        "🌟 *Welcome to t‑transletor!*\n\n"
        "I can help you with:\n"
        "• **Translation** – auto‑detect and translate into your preferred language.\n"
        "• **Text‑to‑Voice** – convert any text to an audio message.\n"
        "• **History** – keep track of your past translations and conversions.\n\n"
        "Use /lang <language> to set your target language.\n"
        "Use /langlist to see all supported languages.\n"
        "Use /cvc to switch to text‑to‑voice mode.\n"
        "Use /history to view your history.\n"
        "Use /dehistory to clear your history.\n\n"
        "Just send me any text to start!",
        parse_mode="Markdown"
    )

async def lang(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Set target translation language."""
    if not context.args:
        await update.message.reply_text("Please provide a language name.\nExample: `/lang Spanish`", parse_mode="Markdown")
        return

    lang_name = " ".join(context.args).strip()
    lang_code = get_language_code(lang_name)
    if not lang_code:
        await update.message.reply_text(
            f"Language '{lang_name}' is not supported.\n"
            f"Use /langlist to see all available languages."
        )
        return

    user_id = update.effective_user.id
    user_data.set_lang(user_id, lang_name, lang_code)
    await update.message.reply_text(f"✅ Target language set to *{lang_name}*.", parse_mode="Markdown")

async def langlist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show list of supported languages."""
    # Split into chunks to avoid message length limit
    chunk_size = 50
    lines = []
    for i, lang in enumerate(SUPPORTED_LANGUAGES_LIST, 1):
        lines.append(f"{i}. {lang}")
        if i % chunk_size == 0 or i == len(SUPPORTED_LANGUAGES_LIST):
            await update.message.reply_text("\n".join(lines))
            lines = []

async def cvc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Toggle between translate and text‑to‑speech mode."""
    user_id = update.effective_user.id
    user = user_data.get_user(user_id)
    new_mode = "tts" if user["mode"] == "translate" else "translate"
    user_data.set_mode(user_id, new_mode)
    mode_name = "Text‑to‑Voice" if new_mode == "tts" else "Translation"
    await update.message.reply_text(f"🔁 Switched to *{mode_name}* mode.\nSend me a text now.", parse_mode="Markdown")

async def history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show user's history."""
    user_id = update.effective_user.id
    user = user_data.get_user(user_id)
    history = user["history"]

    if not history:
        await update.message.reply_text("📭 Your history is empty.")
        return

    # Format history entries
    lines = []
    for entry in history[-10:]:  # show last 10 entries
        dt = datetime.fromisoformat(entry["timestamp"]).strftime("%Y-%m-%d %H:%M")
        lines.append(f"*{dt}* – {entry['type'].upper()}\n"
                     f"Input: {entry['input'][:50]}\n"
                     f"Output: {entry['output'][:50]}")
    await update.message.reply_text("\n\n".join(lines), parse_mode="Markdown")

async def dehistory(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Clear user's history."""
    user_id = update.effective_user.id
    user_data.clear_history(user_id)
    await update.message.reply_text("🗑️ Your history has been cleared.")

# ---------- Message handler ----------
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Process text messages according to current mode."""
    user_id = update.effective_user.id
    user = user_data.get_user(user_id)
    mode = user["mode"]
    text = update.message.text

    # Show typing animation
    await send_typing_action(update)

    if mode == "translate":
        target_code = user["lang_code"]
        try:
            # Perform translation (with timeout)
            translated = await asyncio.wait_for(
                translate_text(text, target_code),
                timeout=20.0
            )
        except asyncio.TimeoutError:
            await update.message.reply_text("⏳ Translation took too long. Please try again later.")
            return
        except Exception as e:
            await update.message.reply_text(f"❌ Translation error: {e}")
            return

        # Add to history
        user_data.add_history(user_id, "translation", text, translated)

        # Send result
        await update.message.reply_text(
            f"*Translated to {user['lang']}:*\n{translated}",
            parse_mode="Markdown"
        )

    else:  # mode == "tts"
        try:
            voice_file = await asyncio.wait_for(
                text_to_speech(text, user["lang_code"]),
                timeout=15.0
            )
        except asyncio.TimeoutError:
            await update.message.reply_text("⏳ Voice generation took too long. Please try again later.")
            return
        except Exception as e:
            await update.message.reply_text(f"❌ Text‑to‑speech error: {e}")
            return

        # Add to history
        user_data.add_history(user_id, "tts", text, "Voice generated")

        # Send voice file
        with open(voice_file, "rb") as f:
            await update.message.reply_voice(voice=f)

        # Clean up temporary file
        os.unlink(voice_file)

# ---------- Error handler ----------
async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Log errors and notify user."""
    print(f"Update {update} caused error {context.error}")
    if update and update.effective_message:
        await update.effective_message.reply_text("⚠️ An unexpected error occurred. Please try again later.")

# ---------- Main ----------
def main():
    application = Application.builder().token(BOT_TOKEN).build()

    # Command handlers
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("lang", lang))
    application.add_handler(CommandHandler("langlist", langlist))
    application.add_handler(CommandHandler("cvc", cvc))
    application.add_handler(CommandHandler("history", history))
    application.add_handler(CommandHandler("dehistory", dehistory))

    # Message handler for all text messages
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    # Error handler
    application.add_error_handler(error_handler)

    # Start the bot
    print("Bot started...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
