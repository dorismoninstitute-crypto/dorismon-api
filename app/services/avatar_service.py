"""Foto de perfil (avatar) — lógica compartida por todos los roles.

Usada por:
  POST/DELETE /student/profile/avatar  (solo estudiantes, compatibilidad)
  POST/DELETE /auth/me/avatar          (cualquier usuario autenticado)

La foto se guarda en Cloudinary (carpeta dorismon/avatars), recortada en
cuadrado 512x512 centrado en la cara, y la URL queda en users.avatar_url.
"""
import re

from fastapi import HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.services.audit import log_action

AVATAR_MAX_BYTES = 5 * 1024 * 1024
AVATAR_TIPOS = {"image/jpeg", "image/jpg", "image/png", "image/webp"}


def avatar_formato_real(datos: bytes) -> str | None:
    """Detecta el formato por los bytes iniciales (no confía solo en el Content-Type)."""
    if datos.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if datos.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if len(datos) >= 12 and datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "webp"
    return None


def subir_avatar(datos: bytes, user_id: str) -> dict:
    """Sube la foto a Cloudinary (carpeta dorismon/avatars), recortada en
    cuadrado centrado en la cara (512x512)."""
    import time
    import cloudinary.uploader
    from app.services.cloudinary_service import _ensure_config

    _ensure_config()
    res = cloudinary.uploader.upload(
        datos,
        public_id=f"avatar_{user_id}_{int(time.time())}",
        folder="dorismon/avatars",
        overwrite=True,
        invalidate=True,
        resource_type="image",
        transformation=[{"width": 512, "height": 512, "crop": "fill", "gravity": "face"}],
    )
    return {"url": res.get("secure_url"), "public_id": res.get("public_id")}


def avatar_public_id(url: str | None) -> str | None:
    """Saca el public_id (dorismon/avatars/...) de una URL de Cloudinary."""
    if not url or "/upload/" not in url or "dorismon/avatars/" not in url:
        return None
    tail = url.split("/upload/", 1)[1]
    partes = tail.split("/")
    # Quitar transformaciones y versión (v123456)
    while partes and ("," in partes[0] or re.fullmatch(r"v\d+", partes[0])):
        partes.pop(0)
    pid = "/".join(partes)
    pid = re.sub(r"\.[A-Za-z0-9]+$", "", pid)
    return pid if pid.startswith("dorismon/avatars/") else None


async def guardar_avatar_usuario(db: AsyncSession, user_id: str, file: UploadFile,
                                 subir, modulo_log: str) -> dict:
    """Valida, sube y guarda la foto de perfil de `user_id` (cualquier rol)."""
    from starlette.concurrency import run_in_threadpool
    from app.services.cloudinary_service import cloudinary_ready, delete_image_sync

    u = await db.get(User, user_id)
    if not u:
        raise HTTPException(404, "Usuario no encontrado")

    tipo = (file.content_type or "").lower()
    if tipo not in AVATAR_TIPOS:
        raise HTTPException(400, "Solo se admiten fotos JPG, PNG o WEBP.")

    datos = await file.read(AVATAR_MAX_BYTES + 1)
    if not datos:
        raise HTTPException(400, "La foto llegó vacía")
    if len(datos) > AVATAR_MAX_BYTES:
        raise HTTPException(400, "La foto es muy pesada. El máximo son 5 MB.")
    if not avatar_formato_real(datos):
        raise HTTPException(400, "El archivo no es una imagen válida (JPG, PNG o WEBP).")

    if not cloudinary_ready():
        raise HTTPException(
            503,
            "La subida de fotos no está disponible en este momento. Inténtalo más tarde.",
        )

    anterior = u.avatar_url
    try:
        res = await run_in_threadpool(subir, datos, u.id)
    except Exception as e:
        raise HTTPException(502, f"No se pudo subir la foto: {e}")
    if not res.get("url"):
        raise HTTPException(502, "No se pudo subir la foto")

    u.avatar_url = res["url"]
    await log_action(db, user_id, "update_avatar", modulo_log, target_id=user_id)
    await db.commit()

    # Limpiar la foto anterior (si era nuestra) sin bloquear la respuesta
    viejo = avatar_public_id(anterior)
    if viejo and viejo != res.get("public_id"):
        try:
            await run_in_threadpool(delete_image_sync, viejo)
        except Exception:
            pass
    return {"ok": True, "avatar_url": u.avatar_url}


async def quitar_avatar_usuario(db: AsyncSession, user_id: str, modulo_log: str) -> dict:
    """Quita la foto de perfil de `user_id`: vuelve a mostrar las iniciales."""
    from starlette.concurrency import run_in_threadpool
    from app.services.cloudinary_service import cloudinary_ready, delete_image_sync

    u = await db.get(User, user_id)
    if not u:
        raise HTTPException(404, "Usuario no encontrado")

    anterior = u.avatar_url
    u.avatar_url = None
    await log_action(db, user_id, "delete_avatar", modulo_log, target_id=user_id)
    await db.commit()

    pid = avatar_public_id(anterior)
    if pid and cloudinary_ready():
        try:
            await run_in_threadpool(delete_image_sync, pid)
        except Exception:
            pass
    return {"ok": True, "avatar_url": None}
