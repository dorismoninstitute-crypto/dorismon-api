"""Catálogo académico — cursos, niveles, módulos, lecciones (públicos para vistas)."""
from datetime import datetime, timezone as tz
from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_current_user, CurrentUser
from app.core.db import get_db
from app.models import Course, Level, Module, Lesson, LessonProgress, Material

router = APIRouter(tags=["catalog"])


@router.get("/courses")
async def list_courses(db: AsyncSession = Depends(get_db)):
    courses = (await db.execute(
        select(Course).where(Course.is_active.is_(True)).order_by(Course.order_index)
    )).scalars().all()
    return [{
        "id": c.id, "code": c.code, "name": c.name,
        "description": c.description, "image_url": c.image_url,
        "color": c.color,
    } for c in courses]


@router.get("/courses/{course_id}")
async def get_course(course_id: int, db: AsyncSession = Depends(get_db)):
    course = await db.get(Course, course_id)
    if not course or not course.is_active:
        raise HTTPException(404, "Curso no encontrado")
    levels = (await db.execute(
        select(Level).where(Level.course_id == course_id).order_by(Level.order_index)
    )).scalars().all()
    return {
        "id": course.id, "code": course.code, "name": course.name,
        "description": course.description, "image_url": course.image_url,
        "color": course.color,
        "levels": [{
            "id": l.id, "code": l.code, "name": l.name,
            "description": l.description, "hours_required": l.hours_required,
        } for l in levels],
    }


@router.get("/levels/{level_id}/modules")
async def level_modules(level_id: int, db: AsyncSession = Depends(get_db)):
    modules = (await db.execute(
        select(Module).where(Module.level_id == level_id).order_by(Module.order_index)
    )).scalars().all()
    out = []
    for m in modules:
        lessons = (await db.execute(
            select(Lesson).where(Lesson.module_id == m.id, Lesson.is_published.is_(True))
            .order_by(Lesson.order_index)
        )).scalars().all()
        out.append({
            "id": m.id, "name": m.name, "description": m.description,
            "lessons": [{
                "id": l.id, "title": l.title, "duration_min": l.duration_min,
                "can_do": l.can_do, "has_video": bool(l.video_url),
                "has_pdf": bool(l.pdf_url), "has_audio": bool(l.audio_url),
            } for l in lessons],
        })
    return out


@router.get("/lessons/{lesson_id}")
async def get_lesson(
    lesson_id: int,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    lesson = await db.get(Lesson, lesson_id)
    if not lesson:
        raise HTTPException(404, "Lección no encontrada")
    module = await db.get(Module, lesson.module_id)
    level = await db.get(Level, module.level_id) if module else None
    course = await db.get(Course, level.course_id) if level else None

    # V3.9.56 — El progreso mostrado es el de SU MATRÍCULA activa. Si repite
    # el nivel, no ve marcada la lección que completó la vez anterior.
    from app.models import Enrollment
    _enr_l = None
    if module:
        _enr_l = (await db.execute(
            select(Enrollment).where(
                Enrollment.student_id == user.user_id,
                Enrollment.level_id == module.level_id,
                Enrollment.is_active.is_(True),
            ).order_by(Enrollment.enrolled_at.desc()).limit(1)
        )).scalar_one_or_none()

    progress = (await db.execute(
        select(LessonProgress).where(
            LessonProgress.student_id == user.user_id,
            LessonProgress.lesson_id == lesson_id,
            # V3.9.57 — Solo el progreso de SU matrícula. Si repite el nivel,
            # no ve marcada la lección que completó la vez anterior: esa
            # pertenece a la matrícula pasada.
            LessonProgress.enrollment_id == (_enr_l.id if _enr_l else None),
        ).limit(1)
    )).scalar_one_or_none()

    materials = (await db.execute(
        select(Material).where(Material.lesson_id == lesson_id)
    )).scalars().all()

    return {
        "id": lesson.id, "title": lesson.title, "description": lesson.description,
        "objectives": lesson.objectives, "can_do": lesson.can_do,
        "duration_min": lesson.duration_min,
        "video_url": lesson.video_url, "pdf_url": lesson.pdf_url, "audio_url": lesson.audio_url,
        "module": {"id": module.id, "name": module.name} if module else None,
        "level": {"id": level.id, "code": level.code, "name": level.name} if level else None,
        "course": {"id": course.id, "name": course.name, "color": course.color} if course else None,
        "progress": {
            "is_completed": progress.is_completed if progress else False,
            "progress_pct": progress.progress_pct if progress else 0,
        },
        "materials": [{
            "id": m.id, "title": m.title, "type": m.type.value, "url": m.url,
        } for m in materials],
    }


# V2.5 — Endpoint público para obtener configuración del instituto (logo, nombre, etc.)
@router.get("/institute-settings")
async def get_institute_settings_public(db: AsyncSession = Depends(get_db)):
    """V2.5: Settings públicos del instituto (logo, nombre, colores, contacto).
    Accesible sin auth — usado en landing, login, register, footer, etc.
    """
    from app.models import InstituteSetting
    s = await db.get(InstituteSetting, 1)
    if not s:
        # Defaults si no hay settings configurados
        return {
            "name": "Dorismon Language Institute",
            "logo_url": None,
            "primary_color": "#4361ee",
            "accent_color": "#f4622a",
            "contact_email": None,
            "contact_phone": None,
            "address": None,
        }
    return {
        "name": s.name,
        "logo_url": s.logo_url,
        "primary_color": s.primary_color,
        "accent_color": s.accent_color,
        "contact_email": s.contact_email,
        "contact_phone": s.contact_phone,
        "address": s.address,
    }


# V2.8 — Servir el logo del instituto como icono PWA dinámico
@router.get("/institute-icon/{size}")
async def get_institute_icon(size: int, db: AsyncSession = Depends(get_db)):
    """V2.8: Devuelve el logo del instituto como PNG cuadrado del tamaño pedido.

    Si admin subió logo en settings → lo usa como icono PWA.
    Si no → devuelve un PNG con la "D" azul (fallback).
    """
    from fastapi import Response
    from app.models import InstituteSetting

    # Validar tamaño
    if size not in (72, 96, 128, 144, 152, 180, 192, 384, 512):
        raise HTTPException(400, "Tamaño no soportado")

    s = await db.get(InstituteSetting, 1)
    logo_url = s.logo_url if s and s.logo_url else None

    if logo_url and logo_url.startswith("data:image"):
        # Logo subido en base64 → procesar con Pillow para hacer icono cuadrado
        try:
            import base64
            from io import BytesIO
            from PIL import Image

            # Extraer base64
            _, b64 = logo_url.split(",", 1)
            img_data = base64.b64decode(b64)
            img = Image.open(BytesIO(img_data)).convert("RGBA")

            # Hacer canvas blanco cuadrado del tamaño pedido
            canvas = Image.new("RGBA", (size, size), (255, 255, 255, 255))
            inner_size = int(size * 0.86)

            # Escalar logo manteniendo proporción
            ratio = img.size[0] / img.size[1]
            if ratio > 1:
                new_w = inner_size
                new_h = int(inner_size / ratio)
            else:
                new_h = inner_size
                new_w = int(inner_size * ratio)

            resized = img.resize((new_w, new_h), Image.LANCZOS)
            x = (size - new_w) // 2
            y = (size - new_h) // 2
            canvas.paste(resized, (x, y), resized if resized.mode == "RGBA" else None)

            output = BytesIO()
            canvas.save(output, "PNG", optimize=True)
            return Response(content=output.getvalue(), media_type="image/png",
                           headers={"Cache-Control": "public, max-age=3600"})
        except Exception as e:
            pass

    # Fallback: devolver icono genérico (D azul)
    # Generar simple en runtime
    try:
        from io import BytesIO
        from PIL import Image, ImageDraw, ImageFont
        import os

        canvas = Image.new("RGBA", (size, size), (67, 97, 238, 255))  # #4361ee
        draw = ImageDraw.Draw(canvas)

        # Buscar fuente disponible
        font = None
        for fp in [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]:
            if os.path.exists(fp):
                try:
                    font = ImageFont.truetype(fp, int(size * 0.55))
                    break
                except Exception:
                    pass
        if not font:
            font = ImageFont.load_default()

        text = "D"
        bbox = draw.textbbox((0, 0), text, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        x = (size - text_w) // 2 - bbox[0]
        y = (size - text_h) // 2 - bbox[1]
        draw.text((x, y), text, fill=(255, 255, 255, 255), font=font)

        output = BytesIO()
        canvas.save(output, "PNG", optimize=True)
        return Response(content=output.getvalue(), media_type="image/png",
                       headers={"Cache-Control": "public, max-age=3600"})
    except Exception:
        raise HTTPException(500, "No se pudo generar el icono")


# V2.9.1 — Endpoint PÚBLICO de planes (para checkout del estudiante)
@router.get("/plans")
async def list_public_plans(db: AsyncSession = Depends(get_db)):
    """Lista los planes ACTIVOS con sus features incluidas.

    Público (no requiere admin) para que los estudiantes vean los planes
    en la pantalla de checkout/inscripción.
    """
    from app.models import Plan, PlanFeature
    from app.services.plan_modalities import get_plan_allowed_modalities
    plans = (await db.execute(
        select(Plan).where(Plan.is_active.is_(True)).order_by(Plan.price)
    )).scalars().all()
    out = []
    for p in plans:
        # Features incluidas (para mostrar en la card del plan)
        feats = (await db.execute(
            select(PlanFeature).where(PlanFeature.plan_id == p.id)
            .order_by(PlanFeature.order_index)
        )).scalars().all()
        out.append({
            "id": p.id, "code": p.code, "name": p.name,
            "description": p.description,
            "price": float(p.price), "currency": p.currency,
            "duration_months": p.duration_months,
            "is_active": p.is_active,
            "allowed_modalities": get_plan_allowed_modalities(p, feats),
            "features": [
                {"feature": f.feature, "is_included": f.is_included}
                for f in feats
            ],
        })
    return out


# ============================================================================
# V3.9.23 — CONTENIDO PÚBLICO DE LA LANDING (imágenes y testimonios)
# ============================================================================

@router.get("/site-images")
async def get_site_images_public(db: AsyncSession = Depends(get_db)):
    """Imágenes de la página pública. Devuelve {slot: url}.

    Si un espacio no tiene imagen cargada, simplemente no aparece y la
    landing usa su estado por defecto (no se rompe nada)."""
    from app.models import SiteImage
    from app.services.cloudinary_service import optimized_url, SLOT_MAX_WIDTH
    rows = (await db.execute(select(SiteImage))).scalars().all()
    # V3.9.25: se entrega la versión optimizada, no el archivo original pesado
    return {r.slot: optimized_url(r.url, SLOT_MAX_WIDTH.get(r.slot, 1200)) for r in rows}


@router.get("/testimonials")
async def get_testimonials_public(db: AsyncSession = Depends(get_db)):
    """Testimonios activos para la landing.

    Si la lista vuelve vacía, la landing NO muestra la sección."""
    from app.models import Testimonial
    rows = (await db.execute(
        select(Testimonial)
        .where(Testimonial.is_active.is_(True))
        .order_by(Testimonial.sort_order, Testimonial.created_at)
    )).scalars().all()
    from app.services.cloudinary_service import optimized_url
    return {"items": [{
        "id": t.id, "name": t.name, "role": t.role,
        "text": t.text,
        # V3.9.25: la foto se muestra en un círculo pequeño
        "photo_url": optimized_url(t.photo_url, 200),
        "rating": t.rating,
    } for t in rows]}


@router.post("/lessons/{lesson_id}/complete")
async def complete_lesson(
    lesson_id: int,
    body: dict,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """V3.9.55 — Marcar una lección como vista/completada.

    POR QUÉ HACE FALTA: el estado del módulo ahora exige cobertura del
    contenido, pero **no existía forma de registrar que se cubrió**. Un
    requisito que no se puede cumplir desde ninguna pantalla es un requisito
    imposible.

    El progreso se guarda con la MATRÍCULA activa. Si el estudiante repite el
    nivel, la matrícula nueva empieza sin heredar lo anterior.
    """
    from app.models import Enrollment

    if user.role != "student":
        raise HTTPException(403)

    lesson = await db.get(Lesson, lesson_id)
    if not lesson:
        raise HTTPException(404, "Lección no encontrada")

    module = await db.get(Module, lesson.module_id)
    if not module:
        raise HTTPException(404, "Lección sin módulo")

    # La matrícula activa de ese nivel: el progreso pertenece a ella
    enr = (await db.execute(
        select(Enrollment).where(
            Enrollment.student_id == user.user_id,
            Enrollment.level_id == module.level_id,
            Enrollment.is_active.is_(True),
        ).order_by(Enrollment.enrolled_at.desc()).limit(1)
    )).scalar_one_or_none()

    if not enr:
        raise HTTPException(403, "No estás inscrito en el nivel de esa lección")

    ahora = datetime.now(tz.utc)
    # V3.9.57 — Solo se busca el registro DE ESTA MATRÍCULA.
    #
    # Antes se aceptaba también el legacy NULL y luego se le asignaba la
    # matrícula actual. Eso reescribía un registro de procedencia
    # desconocida —quizá de la vez que cursó B1 el año pasado— y lo
    # convertía en evidencia de la matrícula nueva.
    #
    # Ahora el legacy queda intacto y esta matrícula crea el suyo.
    p = (await db.execute(
        select(LessonProgress).where(
            LessonProgress.student_id == user.user_id,
            LessonProgress.lesson_id == lesson_id,
            LessonProgress.enrollment_id == enr.id,
        ).limit(1)
    )).scalar_one_or_none()

    completada = body.get("completed", True) is not False
    pct = body.get("progress_pct")
    try:
        pct = max(0, min(100, int(pct))) if pct is not None else (100 if completada else 0)
    except (TypeError, ValueError):
        pct = 100 if completada else 0

    if not p:
        p = LessonProgress(
            student_id=user.user_id, lesson_id=lesson_id,
            enrollment_id=enr.id,
            is_completed=completada, progress_pct=pct,
            last_viewed_at=ahora,
            completed_at=ahora if completada else None,
        )
        db.add(p)
    else:
        p.is_completed = completada
        p.progress_pct = pct
        p.last_viewed_at = ahora
        if completada and not p.completed_at:
            p.completed_at = ahora
        elif not completada:
            p.completed_at = None

    await db.commit()
    return {"ok": True, "lesson_id": lesson_id, "is_completed": completada,
            "progress_pct": pct}


# Temas de temporada — lectura pública (landing y panel de estudiantes/profesores)
@router.get("/public/seasonal-theme")
async def get_seasonal_theme_public(db: AsyncSession = Depends(get_db)):
    """Configuración del tema de temporada. Sin login. Si algo falla devuelve
    los valores por defecto para que la página nunca se rompa."""
    from app.services.tema_temporada import leer_tema, DEFAULTS
    try:
        return await leer_tema(db)
    except Exception:
        return dict(DEFAULTS)
