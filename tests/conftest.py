import os

# Provide dummy values so Settings() can be instantiated without a real .env file.
os.environ.setdefault("BOT_TOKEN", "0:test")
os.environ.setdefault("OPENAI_API_KEY", "sk-test")
