"""Автозаполнение профиля клиента из VK/MAX при первом контакте.

Заполняем только ПУСТЫЕ поля — не перезаписываем то, что админ уже ввёл.
"""
import logging
from datetime import datetime

from core import max_client as mx
from core.avatars import fetch_and_store_avatar
from core.channels import vk as vk_channel
from storage.db import (
    get_client, get_client_identities, upsert_client,
)

log = logging.getLogger(__name__)

_VK_SEX = {1: "female", 2: "male"}


def _row_get(row, key, default=None):
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


async def autofill_vk_profile(vk_uid: str, bot, internal_uid: str = None,
                              org_id: int = None) -> None:
    """Заполняет пустые поля VK-клиента через users.get + скачивает аватар."""
    if internal_uid is None:
        internal_uid = f"vk:{vk_uid}"
    try:
        client = get_client(internal_uid)
        if not client:
            return
        token = _row_get(bot, "token") if bot else None
        if not token:
            return

        need_name = not ((_row_get(client, "first_name", "") or "") and (_row_get(client, "last_name", "") or ""))
        need_extra = not (_row_get(client, "birth_date", "") or "") or not (_row_get(client, "gender", "") or "")
        need_photo = not _row_get(client, "photo_upload_id", None)
        if not (need_name or need_extra or need_photo):
            return

        fields = "sex,bdate"
        if need_photo:
            fields += ",photo_200,photo_max_orig"
        users = await vk_channel.api_call(
            "users.get",
            {"user_ids": str(vk_uid), "fields": fields},
            token=token,
        )
        item = (users or [None])[0]
        if not isinstance(item, dict) or item.get("deactivated"):
            return

        updates = {}
        if not (_row_get(client, "first_name", "") or "") and item.get("first_name"):
            updates["first_name"] = str(item["first_name"])
        if not (_row_get(client, "last_name", "") or "") and item.get("last_name"):
            updates["last_name"] = str(item["last_name"])
        if not (_row_get(client, "gender", "") or "") and item.get("sex") in _VK_SEX:
            updates["gender"] = _VK_SEX[item["sex"]]
        if not (_row_get(client, "birth_date", "") or "") and item.get("bdate"):
            try:
                d = datetime.strptime(str(item["bdate"]), "%d.%m.%Y")
                updates["birth_date"] = d.strftime("%Y-%m-%d")
            except ValueError:
                pass

        if updates:
            upsert_client(internal_uid, **updates)
            log.info("VK профиль %s дополнен: %s", internal_uid, ", ".join(updates))

        if need_photo and org_id:
            photo_url = item.get("photo_max_orig") or item.get("photo_200")
            if photo_url:
                await fetch_and_store_avatar(internal_uid, org_id, photo_url)
    except Exception as e:
        log.warning("VK autofill failed for %s: %s", vk_uid, e)


async def autofill_max_profile(internal_uid: str, user_info: dict,
                               org_id: int = None) -> None:
    """Заполняет пустые поля MAX-клиента из user_info вебхука + /users/{id}.

    Из вебхука — только ФИО. Из API — пробуем ДР/пол/аватар (если MAX отдаёт).
    Если /users/{id} не поддерживается — просто пропускаем.
    """
    try:
        client = get_client(internal_uid)
        if not client:
            return

        if org_id is None:
            org_id = _row_get(client, "org_id")

        updates = {}
        if not (_row_get(client, "first_name", "") or "") and user_info.get("first_name"):
            updates["first_name"] = str(user_info["first_name"])
        if not (_row_get(client, "last_name", "") or "") and user_info.get("last_name"):
            updates["last_name"] = str(user_info["last_name"])

        need_bd = not (_row_get(client, "birth_date", "") or "")
        need_gender = not (_row_get(client, "gender", "") or "")
        need_photo = not _row_get(client, "photo_upload_id", None)

        # В вебхуке MAX аватар не приходит (sender — это User без фото).
        # Запрашиваем Chat через API, если известен chat_id.
        if need_photo and org_id:
            chat_id = user_info.get("chat_id")
            if chat_id:
                try:
                    chat = await mx.get_chat(int(chat_id))
                    if chat:
                        photo_url = chat.get("full_avatar_url") or chat.get("avatar_url")
                        log.info("MAX autofill: chat_id=%s avatar_url=%r", chat_id, photo_url)
                        if photo_url:
                            await fetch_and_store_avatar(internal_uid, org_id, photo_url)
                            need_photo = False
                except Exception as e:
                    log.warning("MAX autofill: get_chat(%s) failed: %s", chat_id, e)

        if need_bd or need_gender or need_photo:
            max_uid = _max_platform_uid(internal_uid)
            if max_uid:
                profile = await mx.get_user(int(max_uid))
                if profile:
                    bd = profile.get("birth_date") or profile.get("birthday")
                    if bd and need_bd:
                        for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
                            try:
                                d = datetime.strptime(str(bd), fmt)
                                updates["birth_date"] = d.strftime("%Y-%m-%d")
                                break
                            except ValueError:
                                continue
                    g_raw = profile.get("gender") or profile.get("sex")
                    if g_raw and need_gender:
                        g = str(g_raw).lower()
                        if g in ("male", "m", "1", "мужской"):
                            updates["gender"] = "male"
                        elif g in ("female", "f", "2", "женский"):
                            updates["gender"] = "female"
                    photo_url = (
                        profile.get("avatar_url")
                        or profile.get("photo_url")
                        or profile.get("photo_200")
                        or profile.get("photo")
                    )
                    if isinstance(photo_url, dict):
                        photo_url = photo_url.get("url") or photo_url.get("token")
                    if photo_url and need_photo and org_id:
                        await fetch_and_store_avatar(
                            internal_uid, org_id, str(photo_url)
                        )
                    log.info("MAX /users/%s keys=%s", max_uid, sorted(profile.keys()))

        if updates:
            upsert_client(internal_uid, **updates)
            log.info("MAX профиль %s дополнен: %s", internal_uid, ", ".join(updates))
    except Exception as e:
        log.warning("MAX autofill failed for %s: %s", internal_uid, e)


def _max_platform_uid(internal_uid: str) -> str | None:
    """platform_uid в MAX для клиента (по identity)."""
    try:
        for ident in get_client_identities(internal_uid) or []:
            if _row_get(ident, "platform") == "max":
                return str(_row_get(ident, "platform_uid"))
        uid = str(internal_uid)
        if not uid.startswith(("vk:", "phone:")):
            return uid
    except Exception:
        pass
    return None