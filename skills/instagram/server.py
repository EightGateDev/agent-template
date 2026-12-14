import asyncio
import os
import sys

# Ensure platforms/ and utils/ imports resolve from this directory
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

import platforms.instagram as ig
import platforms.insights as ins
import platforms.threads as th
import platforms.tiktok as tt
import platforms.facebook as fb
from utils.http import AuthError, RateLimitError, APIError
from utils.media import to_public_url

server = Server("social-media")


def _tool(name: str, description: str, properties: dict, required: list) -> Tool:
    return Tool(
        name=name,
        description=description,
        inputSchema={
            "type": "object",
            "properties": properties,
            "required": required,
        },
    )


@server.list_tools()
async def list_tools():
    return [
        # Instagram
        _tool("instagram_get_auth_url", "Повертає OAuth URL для підключення Instagram акаунту (разом із дозволом на статистику)",
              {"insights": {"type": "boolean", "description": "Просити дозвіл на статистику (default true). false — лише якщо сторінка Instagram відмовила через цей дозвіл"}}, []),
        _tool("instagram_exchange_code", "Обмінює OAuth code на токен і зберігає його",
              {"code": {"type": "string", "description": "code= значення з redirect URL"}}, ["code"]),
        _tool("instagram_post_photo", "Публікує фото в Instagram. Вкажи image_path (локальний файл з image_path в channel) або file_id (Telegram attachment_file_id)",
              {"caption": {"type": "string", "description": "Підпис до фото"},
               "image_path": {"type": "string", "description": "Локальний шлях з image_path атрибуту channel message"},
               "file_id": {"type": "string", "description": "Telegram attachment_file_id"}}, ["caption"]),
        _tool("instagram_post_reel", "Публікує Reel відео в Instagram",
              {"file_path": {"type": "string", "description": "Локальний шлях до відео файлу"},
               "caption": {"type": "string", "description": "Підпис до Reel"}}, ["file_path", "caption"]),
        _tool("instagram_get_conversations", "Отримує список DM розмов в Instagram", {}, []),
        _tool("instagram_get_messages",
              "Отримує повідомлення з конкретної DM розмови (від старих до нових). Фото, відео, "
              "голосові й файли з історії зберігаються файлами — у рядку «📷 фото: <шлях>»; відкривай "
              "шлях через Read, щоб побачити картинку. Внизу «after=…» — курсор для старішої сторінки.",
              {"conversation_id": {"type": "string"},
               "limit": {"type": "integer", "description": "Скільки повідомлень (default 25, max 100)"},
               "after": {"type": "string", "description": "Курсор after=… з попередньої відповіді — старіші"}},
              ["conversation_id"]),
        _tool("instagram_send_dm", "Надсилає DM в Instagram: текст, картинку (прайс, макет) або обидва — "
              "текст першим, картинка окремим повідомленням. recipient_id = IGSID відправника з webhook нотифікації",
              {"recipient_id": {"type": "string", "description": "IGSID відправника з webhook (числовий ID перед першим двокрапкою)"},
               "text": {"type": "string"},
               "image_path": {"type": "string", "description": "Локальний шлях до картинки (JPG/PNG), напр. прайс"},
               "image_url": {"type": "string", "description": "Або публічне https-посилання на картинку"}},
              ["recipient_id"]),
        _tool("instagram_get_my_media", "Список останніх постів акаунту (id, caption, timestamp)",
              {"limit": {"type": "integer", "description": "Скільки постів повернути (default 25)"}}, []),
        _tool("instagram_get_comments", "Список коментарів на конкретний пост",
              {"media_id": {"type": "string", "description": "Instagram media ID (з instagram_get_my_media)"}}, ["media_id"]),
        _tool("instagram_reply_comment", "Відповідає на конкретний коментар Instagram",
              {"comment_id": {"type": "string"}, "text": {"type": "string"}}, ["comment_id", "text"]),
        _tool("instagram_get_account_insights",
              "Статистика підключеного акаунта за період ≤ 30 днів, як у панелі Instagram: охоплення, перегляди, "
              "відвідування профілю, взаємодії (вподобання, коментарі, збереження, поширення), натискання, підписки/відписки, "
              "підписники зараз. Без дат — останні 30 повних днів",
              {"since": {"type": "string", "description": "YYYY-MM-DD, перший день (місцевий час)"},
               "until": {"type": "string", "description": "YYYY-MM-DD, останній день включно"},
               "as_json": {"type": "boolean", "description": "Віддати JSON (для таблиць)"}}, []),
        _tool("instagram_get_media_insights",
              "Статистика публікацій: охоплення, перегляди, вподобання, коментарі, поширення, збереження. "
              "Один пост за media_id або останні limit постів",
              {"media_id": {"type": "string"},
               "limit": {"type": "integer", "description": "Скільки останніх постів (default 10, max 50)"},
               "as_json": {"type": "boolean"}}, []),
        _tool("instagram_post_carousel", "Публікує 2-10 фото одним постом-каруселлю (для товару з кількома фото)",
              {"caption": {"type": "string", "description": "Підпис до поста"},
               "image_paths": {"type": "array", "items": {"type": "string"},
                               "description": "Локальні шляхи до фото"},
               "file_ids": {"type": "array", "items": {"type": "string"},
                            "description": "Telegram attachment_file_id, якщо фото прийшли в чат"}},
              ["caption"]),
        _tool("instagram_delete_media", "Видаляє опублікований пост Instagram. Потребує підключеної Facebook-сторінки. Для каруселі — ID батьківського поста",
              {"media_id": {"type": "string"}}, ["media_id"]),
        _tool("instagram_comment_on_media", "Залишає коментар під СВОЇМ постом. Instagram не дає редагувати підпис — так позначають, наприклад, SOLD",
              {"media_id": {"type": "string"}, "text": {"type": "string"}}, ["media_id", "text"]),
        # Facebook Page
        _tool("facebook_get_auth_url", "Повертає OAuth URL для підключення Facebook-сторінки (дає також видалення постів Instagram)", {}, []),
        _tool("facebook_exchange_code", "Обмінює OAuth code на токен сторінки і привʼязує сторінку",
              {"code": {"type": "string", "description": "code= значення з redirect URL"},
               "page_id": {"type": "string", "description": "Опціонально: яку сторінку брати, якщо їх кілька"}}, ["code"]),
        _tool("facebook_list_pages", "Список Facebook-сторінок, доступних після авторизації", {}, []),
        _tool("facebook_select_page", "Привʼязує конкретну сторінку з facebook_list_pages",
              {"page_id": {"type": "string"}}, ["page_id"]),
        _tool("facebook_status", "Стан підключення: сторінка, привʼязаний Instagram, чи живий токен", {}, []),
        _tool("facebook_post_photos", "Публікує пост із одним або кількома фото на Facebook-сторінці",
              {"message": {"type": "string", "description": "Текст поста"},
               "image_paths": {"type": "array", "items": {"type": "string"}},
               "file_ids": {"type": "array", "items": {"type": "string"},
                            "description": "Telegram attachment_file_id"}}, ["message"]),
        _tool("facebook_post_text", "Публікує текстовий пост на Facebook-сторінці",
              {"message": {"type": "string"}}, ["message"]),
        _tool("facebook_edit_post", "Змінює текст опублікованого поста (Instagram цього не вміє, Facebook — так)",
              {"post_id": {"type": "string"}, "message": {"type": "string"}}, ["post_id", "message"]),
        _tool("facebook_delete_post", "Видаляє пост зі сторінки",
              {"post_id": {"type": "string"}}, ["post_id"]),
        _tool("facebook_get_posts", "Останні пости сторінки (id, дата, початок тексту)",
              {"limit": {"type": "integer"}}, []),
        _tool("facebook_get_comments", "Коментарі під постом сторінки",
              {"post_id": {"type": "string"}}, ["post_id"]),
        _tool("facebook_reply_comment", "Відповідає на коментар під постом",
              {"comment_id": {"type": "string"}, "text": {"type": "string"}}, ["comment_id", "text"]),
        _tool("facebook_comment_on_post", "Додає власний коментар під постом сторінки",
              {"post_id": {"type": "string"}, "text": {"type": "string"}}, ["post_id", "text"]),
        _tool("facebook_hide_comment", "Ховає або показує коментар під постом",
              {"comment_id": {"type": "string"}, "hidden": {"type": "boolean"}}, ["comment_id"]),
        _tool("facebook_send_dm", "Надсилає повідомлення в Messenger. Працює лише в 24-годинному вікні після останнього повідомлення людини",
              {"recipient_id": {"type": "string", "description": "PSID відправника з webhook"},
               "text": {"type": "string"}}, ["recipient_id", "text"]),
        _tool("facebook_get_conversations", "Список розмов Messenger сторінки",
              {"limit": {"type": "integer"}}, []),
        _tool("facebook_get_messages", "Повідомлення конкретної розмови Messenger",
              {"conversation_id": {"type": "string"}, "limit": {"type": "integer"}}, ["conversation_id"]),
        # Threads
        _tool("threads_get_auth_url", "Повертає OAuth URL для підключення Threads акаунту", {}, []),
        _tool("threads_exchange_code", "Обмінює OAuth code на Threads токен",
              {"code": {"type": "string"}}, ["code"]),
        _tool("threads_post", "Публікує текстовий або фото пост в Threads",
              {"text": {"type": "string"},
               "file_id": {"type": "string", "description": "Опціонально: Telegram file_id для фото"}}, ["text"]),
        _tool("threads_reply", "Відповідає на пост в Threads",
              {"post_id": {"type": "string"}, "text": {"type": "string"}}, ["post_id", "text"]),
        _tool("threads_get_comments", "Отримує список коментарів/відповідей на пост",
              {"post_id": {"type": "string"}}, ["post_id"]),
        _tool("threads_reply_comment", "Відповідає на конкретний коментар",
              {"comment_id": {"type": "string"}, "text": {"type": "string"}}, ["comment_id", "text"]),
        # TikTok
        _tool("tiktok_get_auth_url", "Повертає OAuth URL для підключення TikTok акаунту", {}, []),
        _tool("tiktok_exchange_code", "Обмінює OAuth code на TikTok токен",
              {"code": {"type": "string"}}, ["code"]),
        _tool("tiktok_post_video", "Публікує відео в TikTok",
              {"file_path": {"type": "string", "description": "Локальний шлях до відео файлу"},
               "title": {"type": "string", "description": "Назва відео"}}, ["file_path", "title"]),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict):
    try:
        result = _dispatch(name, arguments)
        return [TextContent(type="text", text=result)]
    except AuthError:
        return [TextContent(type="text", text="❌ Токен протермінувався. Потрібна повторна авторизація.")]
    except RateLimitError:
        return [TextContent(type="text", text="⚠️ Rate limit. Спробуй пізніше.")]
    except FileNotFoundError as e:
        return [TextContent(type="text", text=f"❌ Файл не знайдено: {e}. Надішли файл ще раз.")]
    except ValueError as e:
        return [TextContent(type="text", text=f"❌ Помилка: {e}")]
    except TimeoutError as e:
        return [TextContent(type="text", text=f"⏳ {e}")]
    except APIError as e:
        return [TextContent(type="text", text=f"❌ API помилка: {e}")]


def _dispatch(name: str, args: dict) -> str:
    match name:
        case "instagram_get_auth_url":
            return ig.get_auth_url(args.get("insights", True) is not False)
        case "instagram_get_account_insights":
            return ins.account_insights(args.get("since", ""), args.get("until", ""), bool(args.get("as_json")))
        case "instagram_get_media_insights":
            return ins.media_insights(args.get("media_id", ""), args.get("limit", 10), bool(args.get("as_json")))
        case "instagram_exchange_code":
            return ig.exchange_code(args["code"])
        case "instagram_post_photo":
            return ig.post_photo(args["caption"], args.get("file_id", ""), args.get("image_path", ""))
        case "instagram_post_reel":
            return ig.post_reel(args["file_path"], args["caption"])
        case "instagram_get_conversations":
            return ig.get_conversations()
        case "instagram_get_messages":
            return ig.get_messages(args["conversation_id"], args.get("limit", 25), args.get("after", ""))
        case "instagram_send_dm":
            return ig.send_dm(args["recipient_id"], args.get("text", ""),
                              args.get("image_path", ""), args.get("image_url", ""))
        case "instagram_get_my_media":
            return ig.get_my_media(args.get("limit", 25))
        case "instagram_get_comments":
            return ig.get_comments(args["media_id"])
        case "instagram_reply_comment":
            return ig.reply_comment(args["comment_id"], args["text"])
        case "instagram_post_carousel":
            return ig.post_carousel(args["caption"], args.get("image_paths"), args.get("file_ids"))
        case "instagram_delete_media":
            return ig.delete_media(args["media_id"])
        case "instagram_comment_on_media":
            return ig.comment_on_media(args["media_id"], args["text"])
        case "facebook_get_auth_url":
            return fb.get_auth_url()
        case "facebook_exchange_code":
            return fb.exchange_code(args["code"], args.get("page_id", ""))
        case "facebook_list_pages":
            pages = fb.list_pages()
            return "\n".join(f"{p['id']} — {p.get('name', '?')}" for p in pages) or "Сторінок немає"
        case "facebook_select_page":
            return fb.select_page(args["page_id"])
        case "facebook_status":
            return fb.status()
        case "facebook_post_photos":
            urls = [to_public_url(image_path=p) for p in (args.get("image_paths") or [])]
            urls += [to_public_url(file_id=f) for f in (args.get("file_ids") or [])]
            return fb.post_photos(args["message"], urls)
        case "facebook_post_text":
            return fb.post_text(args["message"])
        case "facebook_edit_post":
            return fb.edit_post(args["post_id"], args["message"])
        case "facebook_delete_post":
            return fb.delete_post(args["post_id"])
        case "facebook_get_posts":
            return fb.get_posts(args.get("limit", 25))
        case "facebook_get_comments":
            return fb.get_comments(args["post_id"])
        case "facebook_reply_comment":
            return fb.reply_comment(args["comment_id"], args["text"])
        case "facebook_comment_on_post":
            return fb.comment_on_post(args["post_id"], args["text"])
        case "facebook_hide_comment":
            return fb.hide_comment(args["comment_id"], args.get("hidden", True))
        case "facebook_send_dm":
            return fb.send_dm(args["recipient_id"], args["text"])
        case "facebook_get_conversations":
            return fb.get_conversations(args.get("limit", 20))
        case "facebook_get_messages":
            return fb.get_messages(args["conversation_id"], args.get("limit", 25))
        case "threads_get_auth_url":
            return th.get_auth_url()
        case "threads_exchange_code":
            return th.exchange_code(args["code"])
        case "threads_post":
            return th.post(args["text"], args.get("file_id"))
        case "threads_reply":
            return th.reply(args["post_id"], args["text"])
        case "threads_get_comments":
            return th.get_comments(args["post_id"])
        case "threads_reply_comment":
            return th.reply_comment(args["comment_id"], args["text"])
        case "tiktok_get_auth_url":
            return tt.get_auth_url()
        case "tiktok_exchange_code":
            return tt.exchange_code(args["code"])
        case "tiktok_post_video":
            return tt.post_video(args["file_path"], args["title"])
        case _:
            raise ValueError(f"Unknown tool: {name}")


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
