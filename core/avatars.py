"""Скачивание и сохранение аватарок клиентов из VK/MAX.

Вынесено отдельно, чтобы VK и MAX использовали одну функцию.
Новые аватарки сохраняются в `{UPLOADS_DIR}/{org_id}/avatars/`.
"""
import logging
import uuid as _uuid
from pathlib import Path as _Path

import httpx

import config
from core.uploads import _process_upload_image
from storage.db import (
    get_client, save_uploaded_image_full, set_client_photo,
)

log = logging.getLogger(__name__)

MAX_AVATAR_SIZE = 10 * 1024 * 1024  # 10 MB

def _row_get(row, key, default=None):
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


async def fetch_and_store_avatar(user_id, org_id, photo_url) -> int | None:
    """Скачивает URL, ресайзит, сохраняет в uploaded_images, привязывает к клиенту.

    Возвращает upload_id или None (не критично — логируем и идём дальше).
    """
    if not photo_url or not org_id:
        return None
    try:
        client = get_client(user_id)
        if client and _row_get(client, "photo_upload_id", None):
            # Уже есть фото — не перезаписываем автоматически.
            return None

        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as c:
            r = await c.get(photo_url)
        if r.status_code != 200:
            log.info("avatar fetch %s: HTTP %s", photo_url[:80], r.status_code)
            return None
        raw = r.content
        if not raw:
            return None
        if len(raw) > MAX_AVATAR_SIZE:
            log.warning("avatar too large for %s: %d bytes", user_id, len(raw))
            return None

        mime = (r.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
        if not mime.startswith("image/"):
            mime = "image/jpeg"

        content, mime, ext = _process_upload_image(raw, mime)

        filename = f"{_uuid.uuid4().hex}.{ext}"
        rel_dir = f"{org_id}/avatars"
        abs_dir = _Path(config.UPLOADS_DIR) / rel_dir
        abs_dir.mkdir(parents=True, exist_ok=True)
        abs_path = abs_dir / filename
        abs_path.write_bytes(content)
        rel_path = f"{rel_dir}/{filename}"

        upload_id, _ = save_uploaded_image_full(
            token=None,
            file_path=rel_path,
            mime_type=mime,
            original_filename=filename,
            file_size=len(content),
            org_id=org_id,
            uploaded_by=None,
        )
        set_client_photo(user_id, upload_id)
        log.info("avatar stored for %s: upload_id=%s (%d KB)",
                 user_id, upload_id, len(content) // 1024)
        return upload_id
    except Exception as e:
        log.warning("avatar fetch/store error for %s: %s", user_id, e)
        return None