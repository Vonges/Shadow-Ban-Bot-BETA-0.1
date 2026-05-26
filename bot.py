import asyncio
import logging
import os
import sys
from dotenv import load_dotenv

import aiosqlite
from aiogram import Bot, Dispatcher, BaseMiddleware
from aiogram.enums import ParseMode, ChatMemberStatus, ChatType
from aiogram.filters import Command
from aiogram.types import Message
from aiogram.client.default import DefaultBotProperties

# Загружаем переменные из .env файла
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")

dp = Dispatcher()
DB_NAME = "shadowbans.db"

# In-memory кэш для мгновенной проверки без запросов к диску на каждое сообщение (O(1))
shadowbanned_users = set()

async def init_db():
    """Создает БД и загружает список забаненных в оперативную память."""
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS shadowbanned (
                user_id INTEGER PRIMARY KEY,
                chat_id INTEGER
            )
        ''')
        await db.commit()

        # Загружаем все ID в кэш при старте
        async with db.execute('SELECT user_id FROM shadowbanned') as cursor:
            async for row in cursor:
                shadowbanned_users.add(row[0])

class ShadowbanMiddleware(BaseMiddleware):
    """
    Промежуточный слой (Middleware).
    Обрабатывает сообщения ДО ТОГО, как они попадут к обработчикам команд.
    Это блокирует возможность забаненного юзера спамить системными командами
    или обходить бан, вызывая срабатывание фильтров.
    """
    async def __call__(self, handler, event: Message, data: dict):
        # Если событие не является сообщением, пропускаем (например, CallbackQuery)
        if not isinstance(event, Message):
            return await handler(event, data)

        # Проверяем, что сообщение из группы
        if event.chat.type in [ChatType.GROUP, ChatType.SUPERGROUP]:
            # O(1) проверка по кэшу (мгновенно, без участия SQLite)
            if event.from_user.id in shadowbanned_users:
                try:
                    await event.delete()
                except Exception as e:
                    logging.error(f"Не удалось удалить сообщение {event.from_user.id}: {e}")
                # Возвращаем None (останавливаем дальнейшую обработку сообщения)
                return
        
        # Если юзер не в бане, передаем сообщение на обработку дальше роутерам
        return await handler(event, data)


async def is_admin(message: Message, bot: Bot) -> bool:
    """Проверяет, является ли отправитель сообщения администратором или создателем."""
    if message.chat.type not in [ChatType.GROUP, ChatType.SUPERGROUP]:
        await message.reply("Эта команда работает только в группах.")
        return False
    
    member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    return member.status in [ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR]


@dp.message(Command("shadowban", "sb"))
async def cmd_shadowban(message: Message, bot: Bot):
    if not await is_admin(message, bot):
        return

    if not message.reply_to_message:
        await message.reply("Пожалуйста, ответьте на сообщение пользователя, которого нужно отправить в теневой бан.")
        return

    target_user = message.reply_to_message.from_user
    
    if target_user.is_bot:
        await message.reply("Нельзя забанить бота.")
        return

    try:
        # Сохраняем в БД
        async with aiosqlite.connect(DB_NAME) as db:
            await db.execute(
                'INSERT OR IGNORE INTO shadowbanned (user_id, chat_id) VALUES (?, ?)', 
                (target_user.id, message.chat.id)
            )
            await db.commit()
        
        # Добавляем в кэш
        shadowbanned_users.add(target_user.id)

        # Удаляем сообщение нарушителя
        await bot.delete_message(message.chat.id, message.reply_to_message.message_id)
        
        await message.reply(f"Пользователь {target_user.full_name} отправлен в теневой бан. Все его последующие сообщения будут удаляться.")
    
    except Exception as e:
        logging.error(f"Ошибка при бане пользователя {target_user.id}: {e}")
        await message.reply("Произошла ошибка при попытке бана. Убедитесь, что у бота есть права на удаление сообщений.")


@dp.message(Command("unshadowban", "unsb"))
async def cmd_unshadowban(message: Message, bot: Bot):
    if not await is_admin(message, bot):
        return

    target_id = None
    
    # Сценарий 1: Реплай на сообщение
    if message.reply_to_message:
        target_id = message.reply_to_message.from_user.id
    else:
        # Сценарий 2: Аргумент команды (защита от краша при обращении к пустому message.text)
        text = message.text or message.caption or ""
        args = text.split()
        if len(args) == 2 and args[1].isdigit():
            target_id = int(args[1])
        else:
            await message.reply("Пожалуйста, ответьте на сообщение пользователя или укажите его ID (например: `/unsb 123456789`)")
            return

    try:
        # Удаляем из БД
        async with aiosqlite.connect(DB_NAME) as db:
            await db.execute('DELETE FROM shadowbanned WHERE user_id = ?', (target_id,))
            await db.commit()
        
        # Удаляем из кэша
        shadowbanned_users.discard(target_id)
        await message.reply("Теневой бан успешно снят.")
        
    except Exception as e:
        logging.error(f"Ошибка при снятии бана: {e}")
        await message.reply("Произошла ошибка при снятии бана.")


async def main():
    if not BOT_TOKEN:
        logging.error("Не найден BOT_TOKEN в переменных окружения. Убедитесь, что вы создали файл .env")
        sys.exit(1)
        
    await init_db()
    
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    
    # Регистрируем Middleware
    dp.message.middleware(ShadowbanMiddleware())
    
    logging.info("Бот успешно запущен и готов к работе.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    asyncio.run(main())
