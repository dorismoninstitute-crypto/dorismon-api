"""Asignación individual (1-a-1 o varios estudiantes) de tareas y quizzes.

Reutiliza la tabla existente `activity_audience` (V3.9.45). Si una actividad
tiene filas ahí con student_id, esas filas MANDAN (ver app/services/audience.py):
solo esos estudiantes la ven, la reciben como aviso y cuentan en el seguimiento.
"""
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

MAX_ESTUDIANTES = 200


def leer_student_ids(body: dict) -> list[str]:
    """Lee y deduplica `student_ids` del cuerpo. Lista vacía = no es individual."""
    raw = body.get("student_ids")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HTTPException(400, "student_ids debe ser una lista de estudiantes")
    vistos: list[str] = []
    for x in raw:
        if x is None:
            continue
        if not isinstance(x, str):
            raise HTTPException(400, "student_ids debe contener identificadores de estudiantes")
        sid = x.strip()
        if sid and sid not in vistos:
            vistos.append(sid)
    if len(vistos) > MAX_ESTUDIANTES:
        raise HTTPException(400, f"Máximo {MAX_ESTUDIANTES} estudiantes por actividad")
    return vistos


async def validar_estudiantes_asignables(db: AsyncSession, actor_id: str, student_ids: list[str]) -> None:
    """Cada id debe ser un estudiante existente y (si el actor es profesor) suyo."""
    from app.models import Student
    from app.services.teacher_permissions import exigir_estudiante_propio

    if not student_ids:
        return
    existentes = {
        x for (x,) in (await db.execute(
            select(Student.user_id).where(Student.user_id.in_(student_ids))
        )).all()
    }
    faltan = [s for s in student_ids if s not in existentes]
    if faltan:
        raise HTTPException(400, "Uno de los estudiantes seleccionados no existe.")
    for sid in student_ids:
        await exigir_estudiante_propio(db, actor_id, sid)


async def guardar_audiencia_individual(db: AsyncSession, tipo: str, activity_id: int,
                                       student_ids: list[str]) -> None:
    """Inserta una fila por estudiante. `tipo` es "assignment" o "quiz"."""
    from app.models import ActivityAudience
    for sid in student_ids:
        db.add(ActivityAudience(activity_type=tipo, activity_id=activity_id, student_id=sid))
    await db.flush()


def _etiqueta_estudiantes(nombres: list[str]) -> str:
    if len(nombres) == 1:
        return f"Solo para {nombres[0]}"
    return f"Para {len(nombres)} estudiantes"


async def resumen_audiencia(db: AsyncSession, tipo: str, actividades: list) -> dict:
    """{activity_id: {audience_type, audience_students, audience_label, audience_series_name}}.

    audience_type: "students" (individual), "series" (un grupo) o "level".
    """
    from app.models import ActivityAudience, ClassSeries, User

    ids = [a.id for a in actividades]
    if not ids:
        return {}
    filas = (await db.execute(
        select(ActivityAudience, User)
        .outerjoin(User, ActivityAudience.student_id == User.id)
        .where(ActivityAudience.activity_type == tipo, ActivityAudience.activity_id.in_(ids))
        .order_by(ActivityAudience.created_at)
    )).all()
    por_actividad: dict = {}
    for fila, u in filas:
        d = por_actividad.setdefault(fila.activity_id, {"students": [], "series": set()})
        if fila.student_id and not any(s["id"] == fila.student_id for s in d["students"]):
            d["students"].append({
                "id": fila.student_id,
                "full_name": (u.full_name if u else None),
                "email": (u.email if u else None),
            })
        if fila.series_id:
            d["series"].add(fila.series_id)

    series_ids = {getattr(a, "series_id", None) for a in actividades if getattr(a, "series_id", None)}
    nombres_series = {}
    if series_ids:
        nombres_series = {
            sid: nombre for sid, nombre in (await db.execute(
                select(ClassSeries.id, ClassSeries.name).where(ClassSeries.id.in_(series_ids))
            )).all()
        }

    out = {}
    for a in actividades:
        d = por_actividad.get(a.id)
        if d and d["students"]:
            estudiantes = sorted(d["students"], key=lambda s: (s["full_name"] or "").lower())
            out[a.id] = {
                "audience_type": "students",
                "audience_students": estudiantes,
                "audience_series_name": None,
                "audience_label": _etiqueta_estudiantes([s["full_name"] or "estudiante" for s in estudiantes]),
            }
        elif getattr(a, "series_id", None):
            nombre = nombres_series.get(a.series_id)
            out[a.id] = {
                "audience_type": "series",
                "audience_students": [],
                "audience_series_name": nombre,
                "audience_label": f"Grupo {nombre}" if nombre else "Un grupo",
            }
        else:
            out[a.id] = {
                "audience_type": "level",
                "audience_students": [],
                "audience_series_name": None,
                "audience_label": "Todo el nivel",
            }
    return out
