"""Subida directa de archivos en Materiales (profesores y Dirección).

El profesor puede subir un PDF, una imagen, un documento de Office, un .txt
o un audio desde su PC o celular, en vez de tener que pegar un enlace.
El archivo se guarda en Cloudinary (carpeta `dorismon/materials`) igual que
las entregas de tareas y las fotos de perfil, y la URL que devuelve se
guarda en la MISMA columna `materials.url` que usan los enlaces. Así los
materiales por enlace siguen funcionando exactamente igual y no hace falta
ninguna migración destructiva.

El nombre original del archivo y su tamaño viajan dentro de la propia URL
(como fragmento `#dm_name=...&dm_size=...`). El fragmento nunca se envía al
servidor de Cloudinary, así que el enlace abre igual, y el navegador lo lee
para mostrar "Guía verbo to be.pdf · 1,2 MB" y ofrecer la descarga.
"""
from __future__ import annotations

import os
import re
import uuid
from urllib.parse import quote, unquote

MAX_MATERIAL_BYTES = 20 * 1024 * 1024  # 20 MB, igual que las entregas de tareas
CARPETA_MATERIALES = "dorismon/materials"

# extensión -> (tipo de material, resource_type de Cloudinary)
TIPOS_PERMITIDOS: dict[str, tuple[str, str]] = {
    "pdf": ("pdf", "auto"),
    "jpg": ("image", "image"),
    "jpeg": ("image", "image"),
    "png": ("image", "image"),
    "webp": ("image", "image"),
    "gif": ("image", "image"),
    "doc": ("document", "raw"),
    "docx": ("document", "raw"),
    "ppt": ("document", "raw"),
    "pptx": ("document", "raw"),
    "xls": ("document", "raw"),
    "xlsx": ("document", "raw"),
    "txt": ("document", "raw"),
    "mp3": ("audio", "video"),
    "m4a": ("audio", "video"),
    "wav": ("audio", "video"),
}

EXTENSIONES_LEGIBLES = "PDF, imágenes (JPG, PNG, WEBP, GIF), Word, PowerPoint, Excel, TXT o audio (MP3, M4A, WAV)"

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


def extension_de(nombre: str | None) -> str:
    nombre = (nombre or "").strip().lower()
    if "." not in nombre:
        return ""
    return nombre.rsplit(".", 1)[1]


def nombre_limpio(nombre: str | None) -> str:
    """Nombre original sin rutas ni caracteres raros, máximo 120."""
    base = os.path.basename((nombre or "").replace("\\", "/"))
    base = re.sub(r"[\x00-\x1f\x7f]", "", base).strip()
    return (base or "material")[:120]


def contenido_coincide(ext: str, datos: bytes) -> bool:
    """Revisa la 'firma' del archivo para que no se suba, por ejemplo, un
    ejecutable renombrado a .pdf."""
    if ext == "pdf":
        return b"%PDF-" in datos[:1024]
    if ext in ("jpg", "jpeg"):
        return datos.startswith(b"\xff\xd8\xff")
    if ext == "png":
        return datos.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == "gif":
        return datos.startswith((b"GIF87a", b"GIF89a"))
    if ext == "webp":
        return datos[:4] == b"RIFF" and datos[8:12] == b"WEBP"
    if ext in ("docx", "pptx", "xlsx"):
        return datos.startswith(_ZIP)
    if ext in ("doc", "ppt", "xls"):
        # Office antiguo (OLE) o, a veces, un archivo moderno renombrado
        return datos.startswith(_OLE) or datos.startswith(_ZIP)
    if ext == "txt":
        if b"\x00" in datos[:4096]:
            return False
        try:
            datos[:4096].decode("utf-8")
        except UnicodeDecodeError:
            try:
                datos[:4096].decode("latin-1")
            except UnicodeDecodeError:
                return False
        return True
    if ext == "mp3":
        return datos.startswith(b"ID3") or (
            len(datos) > 1 and datos[0] == 0xFF and (datos[1] & 0xE0) == 0xE0
        )
    if ext == "wav":
        return datos[:4] == b"RIFF" and datos[8:12] == b"WAVE"
    if ext == "m4a":
        return datos[4:8] == b"ftyp"
    return False


def url_con_metadatos(url: str, nombre: str, tamano: int) -> str:
    return f"{url}#dm_name={quote(nombre, safe='')}&dm_size={int(tamano)}"


def leer_metadatos(url: str | None) -> dict:
    """Devuelve {file_name, file_size, is_upload} a partir de la URL guardada."""
    if not url or "#dm_name=" not in url:
        return {"file_name": None, "file_size": None, "is_upload": False}
    frag = url.split("#", 1)[1]
    datos = {}
    for parte in frag.split("&"):
        if "=" in parte:
            k, v = parte.split("=", 1)
            datos[k] = v
    try:
        tam = int(datos.get("dm_size") or 0) or None
    except ValueError:
        tam = None
    return {
        "file_name": unquote(datos.get("dm_name") or "") or None,
        "file_size": tam,
        "is_upload": True,
    }


def public_id_para(nombre: str, ext: str) -> str:
    base = nombre_limpio(nombre).rsplit(".", 1)[0]
    base = re.sub(r"[^A-Za-z0-9_-]+", "_", base).strip("_")[:60] or "material"
    sufijo = uuid.uuid4().hex[:10]
    # En 'raw' Cloudinary incluye la extensión en la URL; en imagen/video no hace falta.
    if TIPOS_PERMITIDOS[ext][1] == "raw":
        return f"{base}_{sufijo}.{ext}"
    return f"{base}_{sufijo}"


def subir_material_sync(datos: bytes, public_id: str, resource_type: str) -> dict:
    """Sube el archivo a Cloudinary. Mismo patrón que entregas/avatares."""
    import cloudinary.uploader
    from app.services.cloudinary_service import _ensure_config

    _ensure_config()
    res = cloudinary.uploader.upload(
        datos,
        public_id=public_id,
        folder=CARPETA_MATERIALES,
        overwrite=False,
        resource_type=resource_type,
    )
    return {"url": res.get("secure_url"), "public_id": res.get("public_id")}
