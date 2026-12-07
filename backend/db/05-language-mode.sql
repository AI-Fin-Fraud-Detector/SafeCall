-- Migration: Chinese (zh-TW) language mode
-- Description:
--   * users.language_mode selects the user-facing language ('en' or 'zh-TW').
--   * messages.content stays English (what the LLM / fraud model reads).
--   * messages.content_zh stores the Traditional Chinese rendering (NULL in en mode).
--   * messages.source_lang records the language the message was originally spoken/typed in.

ALTER TABLE users
ADD COLUMN IF NOT EXISTS language_mode TEXT NOT NULL DEFAULT 'en';

ALTER TABLE users
DROP CONSTRAINT IF EXISTS users_language_mode_check;

ALTER TABLE users
ADD CONSTRAINT users_language_mode_check CHECK (language_mode IN ('en', 'zh-TW'));

ALTER TABLE messages
ADD COLUMN IF NOT EXISTS content_zh TEXT;

ALTER TABLE messages
ADD COLUMN IF NOT EXISTS source_lang TEXT;
