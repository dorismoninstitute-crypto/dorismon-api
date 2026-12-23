import re
"""Student — dashboard, cursos inscritos, tareas, quizzes, expediente, calendario."""
from typing import Annotated
from datetime import datetime, date, timezone as tz, timedelta
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy import select, and_, or_, func, true, false
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_current_user, CurrentUser
from app.core.db import get_db
from app.core.fechas import iso_utc
from app.services.audit import log_action  # V2.2
from app.models import (
    Student, User, Enrollment, Course, Level, Module, Lesson, LessonProgress,
    Assignment, AssignmentSubmission, Quiz, QuizAttempt, QuizQuestion, QuizAnswer,
    ClassSession, SessionAttendance, Certificate, Notification, Material,
    AttendanceState, QuestionType, AbsenceNotice, NotificationType, SessionStatus, UserRole,
    Branch, Classroom, ClassConfirmation, InstituteSetting,
)
from datetime import timezone as _tz, datetime as _dt, timedelta as _td

router = APIRouter(prefix="/student", tags=["student"])


# V3.0.3: Helper — datos de ubicación de una clase presencial/híbrida
async def _build_location(db: AsyncSession, session) -> dict | None:
    """Devuelve sede, aula, dirección y teléfono para clases presenciales/híbridas.

    Para online devuelve None (se usa meeting_url).
    """
    if not session.branch_id and not session.classroom_id:
        return None
    branch = await db.get(Branch, session.branch_id) if session.branch_id else None
    classroom = await db.get(Classroom, session.classroom_id) if session.classroom_id else None
    if not branch and not classroom:
        return None
    # Si el aula tiene sede y no vino branch, resolverla
    if classroom and not branch and classroom.branch_id:
        branch = await db.get(Branch, classroom.branch_id)
    # V3.0.3: link de Google Maps para el botón "Cómo llegar"
    maps_url = None
    if branch and branch.address:
        from urllib.parse import quote
        maps_url = f"https://www.google.com/maps/search/?api=1&query={quote(branch.name + ' ' + branch.address)}"
    return {
        "branch_name": branch.name if branch else None,
        "address": branch.address if branch else None,
        "phone": branch.phone if branch else None,
        "classroom_name": classroom.name if classroom else None,
        "maps_url": maps_url,
    }




def _leer_blanks_est(txt):
    """Lee los ejercicios de completar espacios. Al estudiante NO se le manda
    la respuesta correcta, solo el enunciado con el espacio."""
    if not txt:
        return None
    import json as _json
    try:
        datos = _json.loads(txt)
        return [{"text": b.get("text")} for b in datos if isinstance(b, dict)]
    except Exception:
        return None


def _iso_o_none(dt):
    return dt.isoformat() if dt else None


@router.get("/dashboard")
async def student_dashboard(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    if user.role != "student":
        raise HTTPException(403, "Solo estudiantes")

    u = await db.get(User, user.user_id)
    student = await db.get(Student, user.user_id)
    if not student:
        raise HTTPException(404, "Perfil de estudiante no encontrado")

    now = datetime.now(tz.utc)
    week_ahead = now + timedelta(days=7)

    # Cursos inscritos activos
    enrollments_stmt = (
        select(Enrollment, Course, Level)
        .join(Course, Enrollment.course_id == Course.id)
        .join(Level, Enrollment.level_id == Level.id)
        .where(Enrollment.student_id == user.user_id, Enrollment.is_active.is_(True))
    )
    enrollments_rows = (await db.execute(enrollments_stmt)).all()
    # V3.9.76 — Profesores de todas las matrículas en UNA consulta.
    _ids_profes_matr = {e.teacher_id for e, _, _ in enrollments_rows if e.teacher_id}
    _profes_matr = {
        t.id: t for t in (await db.execute(
            select(User).where(User.id.in_(_ids_profes_matr))
        )).scalars().all()
    } if _ids_profes_matr else {}
    enrollments = []
    for e, c, l in enrollments_rows:
        teacher_name = None
        teacher_id = None
        if e.teacher_id:
            t_user = _profes_matr.get(e.teacher_id)
            # V2.9.1: solo mostrar el profe si sigue ACTIVO
            if t_user and t_user.is_active:
                teacher_name = t_user.full_name
                teacher_id = e.teacher_id
        enrollments.append({
            "id": e.id, "course_id": c.id, "course_name": c.name,
            "level_id": l.id, "level_code": l.code, "level_name": l.name,
            "color": c.color, "enrolled_at": e.enrolled_at.isoformat() if e.enrolled_at else None,
            "final_grade": float(e.final_grade) if e.final_grade else None,
            "teacher_id": teacher_id, "teacher_name": teacher_name,  # V1.5, V2.9.1 solo si activo
        })

    # Próximas clases
    # V1.7: filtrar correctamente:
    #   - Grupales: student_id IS NULL + level_id en enrollments
    #   - Privadas: student_id == este estudiante
    next_sessions_stmt = (
        select(ClassSession)
        .where(
            ClassSession.ends_at_utc > now,  # V1.6.4: hasta fin de clase
            ClassSession.starts_at_utc < week_ahead,
            ClassSession.status == "scheduled",
        )
        .order_by(ClassSession.starts_at_utc)
        .limit(5)
    )
    # ══ V3.9.65 — EL FILTRO CENTRAL SE APLICA SIEMPRE ══
    #
    # ANTES: sin Enrollment activo, este listado se reducía a "solo tus
    # clases privadas". Resultado: a un alumno nuevo, todavía sin grupo, una
    # clase de refuerzo creada expresamente PARA ÉL le quedaba invisible. El
    # backend le habría dejado entrar —la autorización sí miraba
    # SessionAudience— pero no tenía dónde verla.
    #
    # ESTO NO AFLOJA NADA. `filtro_clases_del_estudiante` es el mismo filtro
    # de siempre y sigue exigiendo pertenencia real:
    #   · sus clases privadas;
    #   · clases de los grupos donde está matriculado (lista vacía si no
    #     tiene ninguno);
    #   · clases donde está EXPLÍCITAMENTE en SessionAudience;
    #   · clases sueltas de SU profesor en SU nivel — rama que requiere
    #     `teacher_ids` Y `level_ids`, ambos derivados de sus matrículas, así
    #     que sin Enrollment esa rama sencillamente no aplica.
    #
    # O sea: sin Enrollment y sin estar en la audiencia, no ve nada nuevo.
    # Compartir `level_id` nunca fue suficiente y sigue sin serlo.
    from app.services.audience import (
        contexto_academico as _ctx_fn,
        filtro_clases_del_estudiante as _filtro_clases,
    )
    _ctx_clases = await _ctx_fn(db, user.user_id)
    next_sessions_stmt = next_sessions_stmt.where(
        or_(
            _filtro_clases(_ctx_clases, ClassSession, user.user_id),
            # Privadas para este estudiante
            ClassSession.student_id == user.user_id,
        )
    )

    sessions = (await db.execute(next_sessions_stmt)).scalars().all()
    # V3.9.76 — Profesores de las próximas clases en UNA consulta.
    _ids_profes_cls = {s.teacher_id for s in sessions if s.teacher_id}
    _profes_cls = {
        t.id: t for t in (await db.execute(
            select(User).where(User.id.in_(_ids_profes_cls))
        )).scalars().all()
    } if _ids_profes_cls else {}
    next_classes = []
    for s in sessions:
        teacher_user = _profes_cls.get(s.teacher_id) if s.teacher_id else None
        # V2.9.1: mostrar profe solo si está activo
        t_name = teacher_user.full_name if (teacher_user and teacher_user.is_active) else "—"
        # V3.0.3: ubicación para clases presenciales/híbridas
        location = await _build_location(db, s)
        next_classes.append({
            "id": s.id, "title": s.title, "modality": s.modality.value,
            "starts_at_utc": s.starts_at_utc.isoformat(),
            "ends_at_utc": s.ends_at_utc.isoformat() if s.ends_at_utc else None,
            "meeting_url": s.meeting_url,
            "teacher_name": t_name,
            "is_private": s.student_id is not None,  # V1.7
            "location": location,  # V3.0.3
            # GATE 3 — Para reutilizar el MISMO botón de entrada en la lista.
            "video_provider": getattr(s, "video_provider", "meet") or "meet",
            "status": s.status.value if s.status else "scheduled",
        })

    # Tareas pendientes
    # V3.9.46 P1 — Las tareas pendientes del panel también por audiencia.
    # Antes se contaban las de todo el nivel: el número no coincidía con lo
    # que el estudiante veía al entrar a Tareas.
    from app.services.audience import (
        filtro_actividades_del_estudiante as _filtro_dash,
    )
    # V3.9.76 — El contexto académico ya se calculó arriba para las clases y
    # entre ambos usos no hay escrituras: se reutiliza el mismo resultado.
    _ctx_d = _ctx_clases
    pending_assignments_q = (
        select(Assignment).where(_filtro_dash(_ctx_d, Assignment))
    ) if enrollments_rows else None
    pending_assignments = 0
    next_assignment = None
    if pending_assignments_q is not None:
        items = (await db.execute(pending_assignments_q.limit(30))).scalars().all()
        # V3.9.76 — Una sola consulta: qué tareas de la lista ya fueron ENVIADAS.
        # Pendiente sigue siendo: sin entrega, o entrega con submitted_at NULL.
        _ids_tareas = [a.id for a in items]
        _enviadas = set((await db.execute(
            select(AssignmentSubmission.assignment_id).where(
                AssignmentSubmission.assignment_id.in_(_ids_tareas),
                AssignmentSubmission.student_id == user.user_id,
                AssignmentSubmission.submitted_at.is_not(None),
            )
        )).scalars().all()) if _ids_tareas else set()
        for a in items:
            if a.id not in _enviadas:
                pending_assignments += 1
                if not next_assignment:
                    next_assignment = {
                        "id": a.id, "title": a.title,
                        "due_at": a.due_at.isoformat() if a.due_at else None,
                    }

    # Quizzes disponibles
    pending_quizzes = 0
    if enrollments_rows:
        level_ids = [l.id for _, _, l in enrollments_rows]
        # V3.9.46 P1 — Mismo criterio que la sección de Quizzes
        quizzes = (await db.execute(
            select(Quiz).where(
                _filtro_dash(_ctx_d, Quiz),
                Quiz.is_published.is_(True),
            ).limit(20)
        )).scalars().all()
        # V3.9.76 — Una sola consulta: qué quizzes de la lista ya tienen algún
        # intento ENVIADO por este estudiante (antes: un COUNT por quiz).
        _ids_quizzes = [q.id for q in quizzes]
        _con_intento = set((await db.execute(
            select(QuizAttempt.quiz_id).where(
                QuizAttempt.quiz_id.in_(_ids_quizzes),
                QuizAttempt.student_id == user.user_id,
                QuizAttempt.submitted_at.is_not(None),
            ).distinct()
        )).scalars().all()) if _ids_quizzes else set()
        for q in quizzes:
            if q.id not in _con_intento:
                pending_quizzes += 1

    # Certificados
    certs_count = (await db.execute(
        select(func.count()).select_from(Certificate).where(
            Certificate.student_id == user.user_id, Certificate.revoked.is_(False),
        )
    )).scalar() or 0

    # Asistencia
    attendances = (await db.execute(
        select(SessionAttendance).where(
            SessionAttendance.student_id == user.user_id,
            SessionAttendance.state.is_not(None),
        )
    )).scalars().all()
    total_att = len(attendances)
    present_count = sum(1 for a in attendances if a.state in (AttendanceState.present, AttendanceState.late))
    attendance_rate = int(present_count * 100 / total_att) if total_att else 0

    # Última calificación
    # V3.9.76 — Entrega + tarea en UNA consulta. Mismo orden y mismo criterio;
    # OUTER JOIN para conservar "—" / 100.0 si la tarea no existiera.
    _fila_nota = (await db.execute(
        select(AssignmentSubmission, Assignment)
        .outerjoin(Assignment, Assignment.id == AssignmentSubmission.assignment_id)
        .where(
            AssignmentSubmission.student_id == user.user_id,
            AssignmentSubmission.score.is_not(None),
        ).order_by(AssignmentSubmission.graded_at.desc()).limit(1)
    )).first()
    last_grade, a = _fila_nota if _fila_nota else (None, None)
    last_grade_data = None
    if last_grade:
        last_grade_data = {
            "assignment_title": a.title if a else "—",
            "score": float(last_grade.score) if last_grade.score else None,
            "max_score": float(a.max_score) if a else 100.0,
        }

    # V3.0.1: Estado de la clase de prueba (para mostrar en el dashboard)
    trial_info = None
    from app.models import TrialClass
    tc = (await db.execute(
        select(TrialClass).where(TrialClass.student_id == user.user_id)
    )).scalar_one_or_none()
    if tc:
        # V3.0.2: Detectar si la clase de prueba ya pasó y actualizar estado
        # Si estaba "scheduled" y la sesión ya terminó → ver si asistió o no
        trial_passed = False
        attended = None
        if tc.status == "scheduled" and tc.scheduled_at:
            sched = tc.scheduled_at if tc.scheduled_at.tzinfo else tc.scheduled_at.replace(tzinfo=tz.utc)
            # La clase dura ~1h; consideramos "pasó" 1h después del inicio
            if now > sched + timedelta(hours=1):
                trial_passed = True
                # ¿Asistió? Revisar asistencia en la sesión vinculada
                if tc.session_id:
                    att = (await db.execute(
                        select(SessionAttendance).where(
                            SessionAttendance.session_id == tc.session_id,
                            SessionAttendance.student_id == user.user_id,
                        )
                    )).scalar_one_or_none()
                    if att and att.state and att.state.value in ("present", "late"):
                        attended = True
                    else:
                        attended = False
                # Actualizar estado del trial
                tc.status = "completed" if attended else "no_show"
                tc.completed_at = now
                await db.commit()

        t_teacher_name = None
        if tc.teacher_id:
            t_user = await db.get(User, tc.teacher_id)
            t_teacher_name = t_user.full_name if t_user else None
        trial_info = {
            "status": tc.status,  # requested / scheduled / completed / no_show / cancelled
            "teacher_name": t_teacher_name,
            "scheduled_at": iso_utc(tc.scheduled_at),
            "modality": tc.modality.value if tc.modality else None,
            # V3.0.2: control de reagenda
            "can_reschedule": (tc.status == "no_show" and tc.reschedule_count < 1 and not tc.reschedule_requested),
            "reschedule_requested": tc.reschedule_requested,
        }

    # V3.0: Clases canceladas recientemente que afectan al estudiante (últimos 7 días)
    # Para mostrar un aviso visible en el dashboard
    recent_cancelled = []
    cancelled_since = now - _td(days=7)
    level_ids_for_cancel = [l.id for e, c, l in enrollments_rows] if enrollments_rows else []
    _mis_grupos_cancel = [e.series_id for e, c, l in enrollments_rows if getattr(e, "series_id", None)] if enrollments_rows else []
    _mis_profes_cancel = [e.teacher_id for e, c, l in enrollments_rows if getattr(e, "teacher_id", None)] if enrollments_rows else []
    cancel_stmt = (
        select(ClassSession)
        .where(
            ClassSession.status == SessionStatus.cancelled,
            ClassSession.cancelled_at >= cancelled_since,
        )
        .order_by(ClassSession.cancelled_at.desc())
        .limit(5)
    )
    if level_ids_for_cancel:
        cancel_stmt = cancel_stmt.where(
            or_(
                # V3.9.36 — Aquí SÍ se mantiene el filtro amplio, a propósito.
                #
                # Para las clases PRÓXIMAS aplicamos la regla estricta (mejor
                # nada que una clase ajena). Pero un aviso de CANCELACIÓN es
                # distinto: es información pasada, no lo manda a ningún lado,
                # y si se le oculta puede quedarse esperando una clase que ya
                # se canceló. Mejor que lo vea.
                (
                    (ClassSession.series_id.in_(_mis_grupos_cancel)) if _mis_grupos_cancel
                    else (ClassSession.teacher_id.in_(_mis_profes_cancel)) if _mis_profes_cancel
                    else (ClassSession.level_id.in_(level_ids_for_cancel))
                ) & (ClassSession.student_id.is_(None)),
                ClassSession.student_id == user.user_id,
            )
        )
    else:
        cancel_stmt = cancel_stmt.where(ClassSession.student_id == user.user_id)
    for cs in (await db.execute(cancel_stmt)).scalars().all():
        cs_starts = cs.starts_at_utc if cs.starts_at_utc.tzinfo else cs.starts_at_utc.replace(tzinfo=_tz.utc)
        recent_cancelled.append({
            "id": cs.id, "title": cs.title,
            "starts_at_utc": cs.starts_at_utc.isoformat(),
            "reason": cs.cancellation_reason,
            "cancelled_at": cs.cancelled_at.isoformat() if cs.cancelled_at else None,
        })

    # V3.0: IDs de clases donde el estudiante ya avisó que faltará
    my_absence_ids = []
    next_ids = [c["id"] for c in next_classes]
    if next_ids:
        notices = (await db.execute(
            select(AbsenceNotice.session_id).where(
                AbsenceNotice.student_id == user.user_id,
                AbsenceNotice.session_id.in_(next_ids),
            )
        )).scalars().all()
        my_absence_ids = list(notices)

    # V3.9.12: avisos de "faltaste a clase" NO leídos (tarjetas que desaparecen al leerlas)
    missed_class_alerts = []
    absence_notifs = (await db.execute(
        select(Notification).where(
            Notification.user_id == user.user_id,
            Notification.link.like("absence:%"),
            Notification.is_read.is_(False),
        ).order_by(Notification.created_at.desc()).limit(5)
    )).scalars().all()
    for n in absence_notifs:
        missed_class_alerts.append({
            "notification_id": n.id,
            "title": n.title,
            "body": n.body,
            "created_at": n.created_at.isoformat() if n.created_at else None,
        })

    return {
        "user": {"id": u.id, "full_name": u.full_name, "email": u.email,
                 "avatar_url": u.avatar_url, "role": "student"},
        "stats": {
            "enrolled_courses": len(enrollments),
            "next_classes": len(next_classes),
            "pending_assignments": pending_assignments,
            "pending_quizzes": pending_quizzes,
            "certificates": certs_count,
            "attendance_rate": attendance_rate,
            # GATE 3 — Cuántas asistencias registradas hay (ya calculado arriba,
            # sin consulta nueva): 0 = "aún sin clases", no "0 % de asistencia".
            "attendance_records": total_att,
        },
        "enrollments": enrollments,
        "next_classes": next_classes,
        "next_assignment": next_assignment,
        "last_grade": last_grade_data,
        "recent_cancelled": recent_cancelled,  # V3.0
        "my_absence_session_ids": my_absence_ids,  # V3.0
        "missed_class_alerts": missed_class_alerts,  # V3.9.12
        "trial_info": trial_info,  # V3.0.1
    }


@router.get("/courses")
async def my_courses(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    if user.role != "student":
        raise HTTPException(403)
    stmt = (
        select(Enrollment, Course, Level, User)
        .join(Course, Enrollment.course_id == Course.id)
        .join(Level, Enrollment.level_id == Level.id)
        .outerjoin(User, Enrollment.teacher_id == User.id)
        .where(Enrollment.student_id == user.user_id, Enrollment.is_active.is_(True))
    )
    rows = (await db.execute(stmt)).all()
    out = []
    for e, c, l, t in rows:
        # Calcular progreso del nivel
        modules = (await db.execute(
            select(Module).where(Module.level_id == l.id)
        )).scalars().all()
        mod_ids = [m.id for m in modules]
        total_lessons = (await db.execute(
            select(func.count()).select_from(Lesson).where(
                Lesson.module_id.in_(mod_ids) if mod_ids else False,
                Lesson.is_published.is_(True),
            )
        )).scalar() or 0
        # V3.9.56 — Solo las lecciones DE ESTE NIVEL y DE ESTA MATRÍCULA.
        #
        # Antes contaba TODAS las lecciones completadas del estudiante, de
        # cualquier curso: quien llevaba inglés y español veía en inglés un
        # progreso inflado con lo que había hecho en español. Y quien repetía
        # un nivel arrancaba con el contador lleno.
        completed = 0
        if mod_ids:
            _ids_lec = [x for (x,) in (await db.execute(
                select(Lesson.id).where(
                    Lesson.module_id.in_(mod_ids),
                    Lesson.is_published.is_(True),
                )
            )).all()]
            if _ids_lec:
                completed = (await db.execute(
                    select(func.count()).select_from(LessonProgress).where(
                        LessonProgress.student_id == user.user_id,
                        LessonProgress.lesson_id.in_(_ids_lec),
                        LessonProgress.is_completed.is_(True),
                        # V3.9.57 — Solo de esta matrícula: el legacy no
                        # infla el progreso de una matrícula nueva.
                        LessonProgress.enrollment_id == e.id,
                    )
                )).scalar() or 0
        out.append({
            "enrollment_id": e.id, "course_id": c.id, "course_name": c.name,
            "course_color": c.color, "course_description": c.description,
            "level_id": l.id, "level_code": l.code, "level_name": l.name,
            "teacher_name": (t.full_name if (t and t.is_active) else None),  # V2.9.1 solo activo
            "total_lessons": total_lessons,
            "completed_lessons": min(completed, total_lessons),
            "progress_pct": int(min(completed, total_lessons) * 100 / total_lessons) if total_lessons else 0,
        })
    return out


@router.get("/assignments")
async def my_assignments(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    if user.role != "student":
        raise HTTPException(403)
    # V2.9: Feature gate — si el plan no incluye assignments, devolver vacío + flag
    from app.services.feature_gates import student_has_feature
    has_access = await student_has_feature(db, user.user_id, "assignments")
    if not has_access:
        return {"items": [], "blocked_by_plan": True, "feature_key": "assignments"}
    # V3.9.43: su contexto académico (nivel + grupo + profesor)
    from app.services.audience import contexto_academico, filtro_actividades_del_estudiante as _filtro_actividades
    _ctx_tareas = await contexto_academico(db, user.user_id)
    enrollments = (await db.execute(
        select(Enrollment.level_id).where(
            Enrollment.student_id == user.user_id, Enrollment.is_active.is_(True),
        )
    )).scalars().all()
    if not enrollments:
        return {"items": [], "blocked_by_plan": False}
    items = (await db.execute(
        # V3.9.43 — Filtro por audiencia (profesor + nivel), no solo nivel
        select(Assignment).where(_filtro_actividades(_ctx_tareas, Assignment))
        .order_by(Assignment.due_at.asc().nullsfirst()).limit(40)
    )).scalars().all()
    out = []
    for a in items:
        sub = (await db.execute(
            select(AssignmentSubmission).where(
                AssignmentSubmission.assignment_id == a.id,
                AssignmentSubmission.student_id == user.user_id,
            )
        )).scalar_one_or_none()
        out.append({
            "id": a.id, "title": a.title, "description": a.description,
            "instructions": a.instructions,
            "max_score": float(a.max_score),
            "due_at": a.due_at.isoformat() if a.due_at else None,
            # V3.9.33 — Tipo de tarea: define cómo la entrega
            "kind": (a.kind.value if a.kind else "written"),
            "media_url": a.media_url,
            "blanks": _leer_blanks_est(a.blanks_json),
            # V3.9.49 P2 — para que el profesor sepa si la vio
            "viewed_at": _iso_o_none(getattr(sub, "viewed_at", None) if sub else None),
            "submitted": bool(sub and sub.submitted_at),
            "graded": bool(sub and sub.graded_at),
            "score": float(sub.score) if sub and sub.score else None,
            "feedback": sub.feedback if sub else None,
            "submission_id": sub.id if sub else None,
            "submitted_at": sub.submitted_at.isoformat() if sub and sub.submitted_at else None,
        })

    # V3.9.50 — El LISTADO es de solo lectura respecto a `viewed_at`.
    #
    # ANTES se marcaban TODAS como vistas al abrir la pantalla "Tareas". Eso
    # destruía justo lo que P2 quiere medir: la diferencia entre "no la vio"
    # y "la abrió y no la hizo". Ahora `viewed_at` se marca solo al abrir el
    # detalle de UNA tarea concreta (GET /student/assignments/{id}).

    return {"items": out, "blocked_by_plan": False}


@router.post("/assignments/{assignment_id}/submit")
async def submit_assignment(
    assignment_id: int, body: dict,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    if user.role != "student":
        raise HTTPException(403)
    a = await db.get(Assignment, assignment_id)
    if not a:
        raise HTTPException(404, "Tarea no encontrada")
    # V3.9.43 SEGURIDAD — No se puede entregar la tarea de otro conociendo el ID
    from app.services.audience import puede_acceder_a_tarea
    if not await puede_acceder_a_tarea(db, user.user_id, a):
        raise HTTPException(404, "Tarea no encontrada")
    sub = (await db.execute(
        select(AssignmentSubmission).where(
            AssignmentSubmission.assignment_id == assignment_id,
            AssignmentSubmission.student_id == user.user_id,
        )
    )).scalar_one_or_none()
    if not sub:
        sub = AssignmentSubmission(assignment_id=assignment_id, student_id=user.user_id)
        db.add(sub)
    sub.content = body.get("content")
    sub.file_url = body.get("file_url")
    sub.file_name = body.get("file_name")
    sub.submitted_at = datetime.now(tz.utc)

    # V3.9.49 P2 — Avisarle al profesor que le entregaron. Antes tenía que
    # entrar tarea por tarea para enterarse.
    try:
        from app.services.push_service import notify_user
        _yo = await db.get(User, user.user_id)
        _profe = a.teacher_id
        if _profe:
            _cuerpo = f"{_yo.full_name if _yo else 'Un estudiante'} entregó '{a.title}'."
            db.add(Notification(
                user_id=_profe, type=NotificationType.info,
                title="📥 Nueva entrega", body=_cuerpo,
                link="/dashboard/teacher/assignments",
            ))
            await notify_user(db, _profe, "📥 Nueva entrega", _cuerpo,
                              "/dashboard/teacher/assignments", f"entrega:{a.id}")
    except Exception:
        pass

    await db.commit()
    await db.refresh(sub)
    return {"submission_id": sub.id, "submitted_at": sub.submitted_at.isoformat()}


@router.get("/quizzes")
async def my_quizzes(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    if user.role != "student":
        raise HTTPException(403)
    # V2.9: Feature gate quizzes
    from app.services.feature_gates import student_has_feature
    has_access = await student_has_feature(db, user.user_id, "quizzes")
    if not has_access:
        return {"items": [], "blocked_by_plan": True, "feature_key": "quizzes"}
    # V3.9.43: mismo contexto para los quizzes
    from app.services.audience import contexto_academico, filtro_actividades_del_estudiante as _filtro_actividades
    _ctx_quizzes = await contexto_academico(db, user.user_id)
    enrollments = (await db.execute(
        select(Enrollment.level_id).where(
            Enrollment.student_id == user.user_id, Enrollment.is_active.is_(True),
        )
    )).scalars().all()
    if not enrollments:
        return {"items": [], "blocked_by_plan": False}
    items = (await db.execute(
        # V3.9.43 — Filtro por AUDIENCIA, no solo por nivel. Antes una
        # estudiante veía los quizzes de un profesor que no era el suyo.
        select(Quiz).where(
            _filtro_actividades(_ctx_quizzes, Quiz),
            Quiz.is_published.is_(True),
        )
        .order_by(Quiz.created_at.desc()).limit(40)
    )).scalars().all()
    out = []
    for q in items:
        attempts_q = (await db.execute(
            select(QuizAttempt).where(
                QuizAttempt.quiz_id == q.id,
                QuizAttempt.student_id == user.user_id,
            ).order_by(QuizAttempt.started_at.desc())
        )).scalars().all()
        last_attempt = attempts_q[0] if attempts_q else None
        question_count = (await db.execute(
            select(func.count()).select_from(QuizQuestion).where(QuizQuestion.quiz_id == q.id)
        )).scalar() or 0
        out.append({
            "id": q.id, "title": q.title, "description": q.description,
            "passing_score": float(q.passing_score), "max_attempts": q.max_attempts,
            "question_count": question_count,
            "attempts_used": len(attempts_q),
            "last_score": float(last_attempt.score) if last_attempt and last_attempt.score else None,
            "passed": last_attempt.passed if last_attempt else None,
        })
    return {"items": out, "blocked_by_plan": False}


@router.get("/quizzes/{quiz_id}")
async def get_quiz(
    quiz_id: int,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    if user.role != "student":
        raise HTTPException(403)
    quiz = await db.get(Quiz, quiz_id)
    if not quiz or not quiz.is_published:
        raise HTTPException(404, "Quiz no encontrado")
    # V3.9.43 SEGURIDAD — Antes bastaba con conocer el ID: un estudiante podía
    # abrir el quiz de otro profesor. Se devuelve 404 (no 403) para no revelar
    # que el recurso existe.
    from app.services.audience import puede_acceder_a_quiz
    if not await puede_acceder_a_quiz(db, user.user_id, quiz):
        raise HTTPException(404, "Quiz no encontrado")
    questions = (await db.execute(
        select(QuizQuestion).where(QuizQuestion.quiz_id == quiz_id).order_by(QuizQuestion.order_index)
    )).scalars().all()
    return {
        "id": quiz.id, "title": quiz.title, "description": quiz.description,
        "passing_score": float(quiz.passing_score),
        "questions": [{
            "id": q.id, "type": q.type.value, "statement": q.statement,
            "options": q.options, "points": float(q.points),
        } for q in questions],
    }


@router.post("/quizzes/{quiz_id}/submit")
async def submit_quiz(
    quiz_id: int, body: dict,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """body = {answers: [{question_id, answer}]}"""
    if user.role != "student":
        raise HTTPException(403)
    quiz = await db.get(Quiz, quiz_id)
    if not quiz:
        raise HTTPException(404, "Quiz no encontrado")

    # V3.9.43 SEGURIDAD — No se puede responder un quiz ajeno conociendo el ID
    from app.services.audience import puede_acceder_a_quiz
    if not await puede_acceder_a_quiz(db, user.user_id, quiz):
        raise HTTPException(404, "Quiz no encontrado")

    # V3.9.43 — max_attempts SE APLICA DE VERDAD. Antes el límite existía en el
    # modelo pero nunca se comprobaba: se podían hacer intentos infinitos.
    usados = (await db.execute(
        select(func.count()).select_from(QuizAttempt).where(
            QuizAttempt.quiz_id == quiz_id,
            QuizAttempt.student_id == user.user_id,
            QuizAttempt.submitted_at.is_not(None),
        )
    )).scalar() or 0

    permitidos = int(quiz.max_attempts or 3)

    # Intentos extra concedidos a este estudiante en particular (excepción
    # individual: NO se toca el max_attempts global del quiz)
    try:
        from app.models import QuizAttemptGrant
        extras = (await db.execute(
            select(func.coalesce(func.sum(QuizAttemptGrant.extra_attempts), 0)).where(
                QuizAttemptGrant.quiz_id == quiz_id,
                QuizAttemptGrant.student_id == user.user_id,
                QuizAttemptGrant.revoked.is_(False),
            )
        )).scalar() or 0
        permitidos += int(extras)
    except Exception:
        pass

    if usados >= permitidos:
        raise HTTPException(400, {
            "mensaje": (
                f"Ya usaste tus {permitidos} intentos en este quiz. "
                "Habla con tu profesor si necesitas otra oportunidad."
            ),
            "attempts_used": usados,
            "attempts_allowed": permitidos,
            "needs_reinforcement": True,
        })

    answers = body.get("answers", [])
    if not isinstance(answers, list):
        raise HTTPException(400, "answers debe ser una lista")

    # Crear intento
    attempt = QuizAttempt(quiz_id=quiz_id, student_id=user.user_id)
    db.add(attempt)
    await db.flush()

    total_points = 0.0
    earned_points = 0.0
    for ans in answers:
        qid = ans.get("question_id")
        student_ans = (ans.get("answer") or "").strip()
        question = await db.get(QuizQuestion, qid)
        if not question or question.quiz_id != quiz_id:
            continue
        total_points += float(question.points)
        # Corrección automática
        is_correct = None
        if question.type in (QuestionType.multiple_choice, QuestionType.true_false, QuestionType.fill_blank):
            is_correct = student_ans.lower() == question.correct_answer.strip().lower()
        elif question.type == QuestionType.short_answer:
            # exacta o similar simple
            is_correct = student_ans.lower() == question.correct_answer.strip().lower()
        pts = float(question.points) if is_correct else 0.0
        earned_points += pts
        db.add(QuizAnswer(
            attempt_id=attempt.id, question_id=qid, answer=student_ans,
            is_correct=is_correct, points_earned=pts,
        ))

    score_pct = (earned_points / total_points * 100) if total_points else 0
    attempt.score = round(score_pct, 2)
    attempt.passed = score_pct >= float(quiz.passing_score)
    attempt.submitted_at = datetime.now(tz.utc)
    await db.commit()

    return {
        "attempt_id": attempt.id,
        "score": float(attempt.score),
        "passed": attempt.passed,
        "earned_points": earned_points,
        "total_points": total_points,
    }


@router.get("/calendar")
async def my_calendar(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """Calendario de las próximas 4 semanas: clases + tareas + quizzes."""
    if user.role != "student":
        raise HTTPException(403)
    now = datetime.now(tz.utc)
    horizon = now + timedelta(days=28)

    enrollments = (await db.execute(
        select(Enrollment.level_id).where(
            Enrollment.student_id == user.user_id, Enrollment.is_active.is_(True),
        )
    )).scalars().all()

    events = []
    # V3.9.46 P1 — El calendario usa la MISMA fuente central de audiencia que
    # el resto. Antes se filtraba solo por nivel, así que a un estudiante le
    # aparecían en el calendario clases y tareas de otro profesor u otro
    # grupo — aunque no pudiera abrirlas. El calendario debe mostrar
    # exactamente lo que sí puede acceder.
    from app.services.audience import (
        contexto_academico as _ctx_fn,
        filtro_clases_del_estudiante as _filtro_clases,
        filtro_actividades_del_estudiante as _filtro_act,
    )
    _ctx_cal = await _ctx_fn(db, user.user_id)

    # V3.9.65 — Igual que el dashboard: el filtro central se aplica SIEMPRE,
    # también sin Enrollment. Una clase dirigida explícitamente a este
    # estudiante debe aparecer en su calendario aunque todavía no tenga
    # grupo. El filtro sigue exigiendo pertenencia real; compartir nivel no
    # basta (ver la explicación larga en el dashboard).
    session_filter = or_(
        ClassSession.student_id == user.user_id,  # privadas (incluye trial)
        _filtro_clases(_ctx_cal, ClassSession, user.user_id),
    )
    sessions = (await db.execute(
        select(ClassSession).where(
            session_filter,
            ClassSession.ends_at_utc >= now,
            ClassSession.starts_at_utc < horizon,
            ClassSession.status == "scheduled",
        ).order_by(ClassSession.starts_at_utc)
    )).scalars().all()
    for s in sessions:
        events.append({
            "type": "class", "id": s.id, "title": s.title,
            "starts_at": s.starts_at_utc.isoformat(),
            # V3.9.64 — El calendario necesita los MISMOS datos que el resto
            # de pantallas para decidir si se puede entrar a la clase. Sin
            # `video_provider`, una clase con Video Dorismon y sin enlace de
            # respaldo se quedaba sin botón. `ends_at_utc` y `status` los usa
            # el botón para saber si la clase está por empezar, en curso o ya
            # terminó.
            "ends_at_utc": s.ends_at_utc.isoformat() if s.ends_at_utc else None,
            "modality": s.modality.value,
            "meeting_url": s.meeting_url,
            "video_provider": getattr(s, "video_provider", "meet") or "meet",
            "status": s.status.value if s.status else "scheduled",
            "location": await _build_location(db, s),  # V3.0.3
        })
    if enrollments:
        # V3.9.46 P1 — Tareas por audiencia, no solo por nivel
        assignments = (await db.execute(
            select(Assignment).where(
                _filtro_act(_ctx_cal, Assignment),
                Assignment.due_at >= now,
                Assignment.due_at < horizon,
            )
        )).scalars().all()
        for a in assignments:
            events.append({
                "type": "assignment", "id": a.id, "title": a.title,
                "starts_at": a.due_at.isoformat() if a.due_at else None,
            })

        # V3.9.46 P1 — Los QUIZZES también van al calendario, con su misma
        # audiencia. Antes no aparecían: el estudiante tenía que acordarse de
        # entrar a la sección de quizzes para enterarse.
        quizzes_cal = (await db.execute(
            select(Quiz).where(
                _filtro_act(_ctx_cal, Quiz),
                Quiz.is_published.is_(True),
                Quiz.due_at.is_not(None),
                Quiz.due_at >= now,
                Quiz.due_at < horizon,
            )
        )).scalars().all() if hasattr(Quiz, "due_at") else []
        for q in quizzes_cal:
            events.append({
                "type": "quiz", "id": q.id, "title": q.title,
                "starts_at": q.due_at.isoformat() if q.due_at else None,
            })

    # V3.9.46 P1 — Los EVENTOS a los que se inscribió. Antes no aparecían en
    # el calendario aunque se hubiera anotado, así que tenía que volver a
    # buscarlos a mano.
    from app.models import EventRegistration
    inscritos = (await db.execute(
        select(ClassSession)
        .join(EventRegistration, EventRegistration.session_id == ClassSession.id)
        .where(
            EventRegistration.student_id == user.user_id,
            EventRegistration.cancelled_at.is_(None),
            ClassSession.ends_at_utc >= now,
            ClassSession.starts_at_utc < horizon,
            ClassSession.status == "scheduled",
        )
    )).scalars().all()
    _ya = {e["id"] for e in events}
    for s in inscritos:
        if s.id in _ya:
            continue
        events.append({
            "type": "event", "id": s.id, "title": s.title,
            "starts_at": s.starts_at_utc.isoformat() if s.starts_at_utc else None,
            "modality": s.modality.value if s.modality else None,
            "meeting_url": s.meeting_url,
            "registered": True,
        })

    events.sort(key=lambda e: e["starts_at"] or "")
    return events


@router.get("/attendance")
async def my_attendance(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    if user.role != "student":
        raise HTTPException(403)
    stmt = (
        select(SessionAttendance, ClassSession)
        .join(ClassSession, SessionAttendance.session_id == ClassSession.id)
        .where(SessionAttendance.student_id == user.user_id)
        .order_by(ClassSession.starts_at_utc.desc()).limit(50)
    )
    rows = (await db.execute(stmt)).all()
    return [{
        "session_id": s.id, "title": s.title,
        "date": s.starts_at_utc.isoformat(),
        "state": a.state.value if a.state else None,
        "notes": a.notes,
    } for a, s in rows]


@router.get("/certificates")
async def my_certificates(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    certs = (await db.execute(
        select(Certificate, Course, Level)
        .join(Course, Certificate.course_id == Course.id)
        .join(Level, Certificate.level_id == Level.id)
        .where(Certificate.student_id == user.user_id, Certificate.revoked.is_(False))
        .order_by(Certificate.issued_at.desc())
    )).all()
    # Datos del instituto para el certificado (nombre y firma)
    ajustes = await db.get(InstituteSetting, 1)
    yo = await db.get(User, user.user_id)
    return [{
        "id": c.id, "code": c.code, "course_name": course.name,
        "level_code": l.code, "level_name": l.name,
        "hours": c.hours, "final_grade": float(c.final_grade) if c.final_grade else None,
        "issued_at": c.issued_at.isoformat(), "color": course.color,
        # V3.9.28: lo que hace falta para imprimir el certificado de verdad
        "student_name": yo.full_name if yo else "",
        "institute_name": (ajustes.name if ajustes else None) or "Dorismon Language Institute",
    } for c, course, l in certs]


@router.get("/notifications")
async def my_notifications(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
    unread_only: bool = False,
):
    stmt = select(Notification).where(Notification.user_id == user.user_id)
    if unread_only:
        stmt = stmt.where(Notification.is_read.is_(False))
    items = (await db.execute(stmt.order_by(Notification.created_at.desc()).limit(50))).scalars().all()
    return [{
        "id": n.id, "type": n.type.value, "title": n.title, "body": n.body,
        "link": n.link, "is_read": n.is_read,
        "created_at": n.created_at.isoformat(),
    } for n in items]


@router.post("/sessions/{session_id}/confirm")
async def confirm_class_attendance(
    session_id: str,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """V3.9.21: El estudiante confirma que asistirá a una clase próxima.
    El profe/admin ve quién confirmó al abrir la asistencia."""
    # V3.9.67 — Antes esto solo pedía sesión iniciada: cualquier usuario con
    # un session_id podía confirmar asistencia a una clase ajena y aparecer en
    # la lista del profesor. Ahora se exige que la clase SEA suya, con la
    # misma regla que decide qué ve y a qué entra.
    if user.role != "student":
        raise HTTPException(403, "Solo estudiantes confirman asistencia")
    s = await db.get(ClassSession, session_id)
    if not s:
        raise HTTPException(404, "Clase no encontrada")
    from app.services.audience import puede_acceder_a_clase
    if not await puede_acceder_a_clase(db, user.user_id, s):
        raise HTTPException(403, "Esta clase no es tuya.")
    if s.status != SessionStatus.scheduled:
        raise HTTPException(400, "La clase no está programada")
    ends = s.ends_at_utc
    if ends and ends.tzinfo is None:
        ends = ends.replace(tzinfo=_tz.utc)
    if ends and ends <= _dt.now(_tz.utc):
        raise HTTPException(400, "La clase ya pasó")

    existing = (await db.execute(
        select(ClassConfirmation).where(
            ClassConfirmation.session_id == session_id,
            ClassConfirmation.student_id == user.user_id,
        )
    )).scalar_one_or_none()
    if existing:
        return {"ok": True, "already": True}
    db.add(ClassConfirmation(session_id=session_id, student_id=user.user_id))
    await db.commit()
    return {"ok": True, "already": False}


@router.post("/notifications/{notif_id}/read")
async def mark_notification_read(
    notif_id: str,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    n = await db.get(Notification, notif_id)
    if not n or n.user_id != user.user_id:
        raise HTTPException(404)
    n.is_read = True
    await db.commit()
    return {"ok": True}


@router.get("/library")
async def my_library(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
    course_id: int | None = None,
    level_id: int | None = None,
    type: str | None = None,
):
    """Biblioteca filtrable."""
    # V3.9.46 P1 — Los materiales respetan su audiencia. Antes bastaba con
    # is_public, así que un estudiante veía el material que un profesor había
    # subido para otro grupo.
    from app.services.audience import (
        contexto_academico as _ctx_m,
        filtro_materiales_del_estudiante as _filtro_mat,
    )
    _ctx_mat = await _ctx_m(db, user.user_id)
    stmt = select(Material).where(_filtro_mat(_ctx_mat, Material, user.user_id))
    if course_id:
        stmt = stmt.where(Material.course_id == course_id)
    if level_id:
        stmt = stmt.where(Material.level_id == level_id)
    if type:
        stmt = stmt.where(Material.type == type)
    materials = (await db.execute(stmt.order_by(Material.created_at.desc()).limit(100))).scalars().all()
    return [{
        "id": m.id, "title": m.title, "description": m.description,
        "type": m.type.value, "url": m.url,
        "course_id": m.course_id, "level_id": m.level_id,
    } for m in materials]


@router.get("/transcript")
async def academic_transcript(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """Expediente académico completo."""
    if user.role != "student":
        raise HTTPException(403)
    u = await db.get(User, user.user_id)
    st = await db.get(Student, user.user_id)

    # Asistencia agregada
    attendances = (await db.execute(
        select(SessionAttendance).where(
            SessionAttendance.student_id == user.user_id,
            SessionAttendance.state.is_not(None),
        )
    )).scalars().all()
    total_sessions = len(attendances)
    present = sum(1 for a in attendances if a.state in (AttendanceState.present, AttendanceState.late))
    attendance_rate = round(present * 100 / total_sessions, 1) if total_sessions else 0

    # Notas
    grades = (await db.execute(
        select(AssignmentSubmission, Assignment)
        .join(Assignment, AssignmentSubmission.assignment_id == Assignment.id)
        .where(AssignmentSubmission.student_id == user.user_id,
               AssignmentSubmission.score.is_not(None))
    )).all()
    avg_grade = None
    if grades:
        total_pct = sum(float(s.score) * 100 / float(a.max_score) for s, a in grades if a.max_score)
        avg_grade = round(total_pct / len(grades), 1)

    # Inscripciones (cursos cursados)
    enrollments = (await db.execute(
        select(Enrollment, Course, Level)
        .join(Course, Enrollment.course_id == Course.id)
        .join(Level, Enrollment.level_id == Level.id)
        .where(Enrollment.student_id == user.user_id)
    )).all()

    # Certificados
    certs = (await db.execute(
        select(Certificate).where(Certificate.student_id == user.user_id, Certificate.revoked.is_(False))
    )).scalars().all()

    return {
        "student": {
            "id": u.id, "full_name": u.full_name, "email": u.email,
            "phone": u.phone, "enrolled_at": st.enrolled_at.isoformat() if st else None,
            "current_level_id": st.current_level_id if st else None,
            "placement_done": st.placement_done if st else False,
            "speaking_score": float(st.speaking_score) if st and st.speaking_score else None,
            "listening_score": float(st.listening_score) if st and st.listening_score else None,
            "reading_score": float(st.reading_score) if st and st.reading_score else None,
            "writing_score": float(st.writing_score) if st and st.writing_score else None,
        },
        "stats": {
            "total_sessions": total_sessions,
            "attendance_rate": attendance_rate,
            "avg_grade": avg_grade,
            "total_assignments": len(grades),
            "total_certificates": len(certs),
        },
        "enrollments": [{
            "course_name": c.name, "level_code": l.code, "level_name": l.name,
            "enrolled_at": e.enrolled_at.isoformat() if e.enrolled_at else None,
            "completed_at": e.completed_at.isoformat() if e.completed_at else None,
            "is_active": e.is_active,
            "final_grade": float(e.final_grade) if e.final_grade else None,
        } for e, c, l in enrollments],
        "recent_grades": [{
            "title": a.title, "score": float(s.score) if s.score else 0,
            "max_score": float(a.max_score),
            "graded_at": s.graded_at.isoformat() if s.graded_at else None,
        } for s, a in grades[:10]],
        "certificates": [{
            "code": c.code, "issued_at": c.issued_at.isoformat(),
        } for c in certs],
    }


# ============= V2.2 — PERFIL COMPLETO ESTUDIANTE =============

@router.get("/profile")
async def get_student_profile(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """V2.2: Devuelve el perfil completo del estudiante (datos personales + tutor + emergencia)."""
    u = await db.get(User, user.user_id)
    if not u:
        raise HTTPException(404)
    s = await db.get(Student, user.user_id)

    # Calcular edad si tiene fecha de nacimiento
    age = None
    is_minor = False
    if s and s.birth_date:
        today = date.today()
        age = today.year - s.birth_date.year - ((today.month, today.day) < (s.birth_date.month, s.birth_date.day))
        is_minor = age < 18

    return {
        # Datos del User
        "user_id": u.id,
        "email": u.email,
        "full_name": u.full_name,
        "phone": u.phone,
        "gender": u.gender,
        "avatar_url": u.avatar_url,
        "email_verified": u.email_verified,
        # Datos personales
        "birth_date": s.birth_date.isoformat() if s and s.birth_date else None,
        "age": age,
        "is_minor": is_minor,
        "document_type": s.document_type if s else None,
        "document_number": s.document_number if s else None,
        "address": s.address if s else None,
        "city": s.city if s else None,
        "sector": s.sector if s else None,
        "nationality": s.nationality if s else None,
        # Contacto emergencia
        "emergency_contact_name": s.emergency_contact_name if s else None,
        "emergency_contact_relationship": s.emergency_contact_relationship if s else None,
        "emergency_contact_phone": s.emergency_contact_phone if s else None,
        # Tutor (si es menor)
        "tutor_name": s.tutor_name if s else None,
        "tutor_relationship": s.tutor_relationship if s else None,
        "tutor_document": s.tutor_document if s else None,
        "tutor_phone": s.tutor_phone if s else None,
        "tutor_email": s.tutor_email if s else None,
        # Info adicional
        "how_found_us": s.how_found_us if s else None,
        "referred_by": s.referred_by if s else None,
        "special_notes": s.special_notes if s else None,
        # Estado de completitud
        "profile_complete": _is_profile_complete(s) if s else False,
    }


def _is_profile_complete(s) -> bool:
    """V2.2: Verifica si el perfil está completo."""
    if not s:
        return False
    required = [s.birth_date, s.document_type, s.document_number, s.address,
                s.emergency_contact_name, s.emergency_contact_phone]
    if not all(required):
        return False
    # Si es menor, validar también datos de tutor
    if s.birth_date:
        today = date.today()
        age = today.year - s.birth_date.year - ((today.month, today.day) < (s.birth_date.month, s.birth_date.day))
        if age < 18:
            tutor_required = [s.tutor_name, s.tutor_phone, s.tutor_document]
            if not all(tutor_required):
                return False
    return True


@router.patch("/profile")
async def update_student_profile(
    body: dict,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """V2.2: Actualiza el perfil completo del estudiante.

    Body puede tener cualquier campo del perfil. Solo los enviados se actualizan.
    """
    s = await db.get(Student, user.user_id)
    if not s:
        raise HTTPException(404, "Perfil de estudiante no encontrado")

    # Campos editables
    str_fields = [
        "document_type", "document_number", "address", "city", "sector", "nationality",
        "emergency_contact_name", "emergency_contact_relationship", "emergency_contact_phone",
        "tutor_name", "tutor_relationship", "tutor_document", "tutor_phone", "tutor_email",
        "how_found_us", "referred_by", "special_notes",
    ]
    for f in str_fields:
        if f in body:
            val = body[f]
            if val == "":
                val = None
            setattr(s, f, val)

    # Birth date
    if "birth_date" in body:
        val = body["birth_date"]
        if val:
            try:
                s.birth_date = date.fromisoformat(val)
            except Exception:
                raise HTTPException(400, "Fecha de nacimiento inválida (formato: YYYY-MM-DD)")
        else:
            s.birth_date = None

    # Validar: si es menor, datos de tutor son obligatorios
    if s.birth_date:
        today = date.today()
        age = today.year - s.birth_date.year - ((today.month, today.day) < (s.birth_date.month, s.birth_date.day))
        if age < 18:
            # Si el usuario está intentando completar el perfil (mandó al menos un campo de tutor)
            # validamos que estén todos
            tutor_fields_sent = any(f in body for f in ["tutor_name", "tutor_phone", "tutor_document"])
            if tutor_fields_sent and not all([s.tutor_name, s.tutor_phone, s.tutor_document]):
                raise HTTPException(400,
                    "Como eres menor de edad, los datos del tutor son obligatorios: nombre, teléfono y documento")

    await log_action(db, user.user_id, "update_profile", "students", target_id=user.user_id)
    await db.commit()
    return {"ok": True, "profile_complete": _is_profile_complete(s)}



# ============= FOTO DE PERFIL DEL ESTUDIANTE =============

AVATAR_MAX_BYTES = 5 * 1024 * 1024
AVATAR_TIPOS = {"image/jpeg", "image/jpg", "image/png", "image/webp"}


def _avatar_formato_real(datos: bytes) -> str | None:
    """Detecta el formato por los bytes iniciales (no confía solo en el Content-Type)."""
    if datos.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if datos.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if len(datos) >= 12 and datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "webp"
    return None


def _subir_avatar(datos: bytes, user_id: str) -> dict:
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


def _avatar_public_id(url: str | None) -> str | None:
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


@router.post("/profile/avatar")
async def upload_student_avatar(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    """Sube o cambia la foto de perfil del estudiante.

    Acepta JPG, PNG o WEBP de hasta 5 MB. Se guarda en Cloudinary y la URL
    queda en users.avatar_url.
    """
    from starlette.concurrency import run_in_threadpool
    from app.services.cloudinary_service import cloudinary_ready, delete_image_sync

    u = await db.get(User, user.user_id)
    if not u:
        raise HTTPException(404, "Usuario no encontrado")
    if u.role != UserRole.student:
        raise HTTPException(403, "Solo los estudiantes pueden cambiar su foto desde aquí")

    tipo = (file.content_type or "").lower()
    if tipo not in AVATAR_TIPOS:
        raise HTTPException(400, "Solo se admiten fotos JPG, PNG o WEBP.")

    datos = await file.read(AVATAR_MAX_BYTES + 1)
    if not datos:
        raise HTTPException(400, "La foto llegó vacía")
    if len(datos) > AVATAR_MAX_BYTES:
        raise HTTPException(400, "La foto es muy pesada. El máximo son 5 MB.")
    if not _avatar_formato_real(datos):
        raise HTTPException(400, "El archivo no es una imagen válida (JPG, PNG o WEBP).")

    if not cloudinary_ready():
        raise HTTPException(
            503,
            "La subida de fotos no está disponible en este momento. Inténtalo más tarde.",
        )

    anterior = u.avatar_url
    try:
        res = await run_in_threadpool(_subir_avatar, datos, u.id)
    except Exception as e:
        raise HTTPException(502, f"No se pudo subir la foto: {e}")
    if not res.get("url"):
        raise HTTPException(502, "No se pudo subir la foto")

    u.avatar_url = res["url"]
    await log_action(db, user.user_id, "update_avatar", "students", target_id=user.user_id)
    await db.commit()

    # Limpiar la foto anterior (si era nuestra) sin bloquear la respuesta
    viejo = _avatar_public_id(anterior)
    if viejo and viejo != res.get("public_id"):
        try:
            await run_in_threadpool(delete_image_sync, viejo)
        except Exception:
            pass
    return {"ok": True, "avatar_url": u.avatar_url}


@router.delete("/profile/avatar")
async def delete_student_avatar(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """Quita la foto de perfil: vuelve a mostrar las iniciales."""
    from starlette.concurrency import run_in_threadpool
    from app.services.cloudinary_service import cloudinary_ready, delete_image_sync

    u = await db.get(User, user.user_id)
    if not u:
        raise HTTPException(404, "Usuario no encontrado")
    if u.role != UserRole.student:
        raise HTTPException(403, "Solo los estudiantes pueden cambiar su foto desde aquí")

    anterior = u.avatar_url
    u.avatar_url = None
    await log_action(db, user.user_id, "delete_avatar", "students", target_id=user.user_id)
    await db.commit()

    pid = _avatar_public_id(anterior)
    if pid and cloudinary_ready():
        try:
            await run_in_threadpool(delete_image_sync, pid)
        except Exception:
            pass
    return {"ok": True, "avatar_url": None}


# ============= V3.0 — AVISAR AUSENCIA =============

from pydantic import BaseModel as _BaseModel, Field as _Field


class AbsenceNoticeRequest(_BaseModel):
    reason: str = _Field(min_length=5, max_length=500,
                         description="Motivo de la ausencia (mínimo 5 caracteres)")


@router.post("/sessions/{session_id}/notify-absence")
async def notify_absence(
    session_id: str,
    body: AbsenceNoticeRequest,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """V3.0: El estudiante avisa que faltará a una clase.

    - Solo para clases futuras y programadas
    - Registra si avisó con tiempo (>=2h antes) o a último momento
    - Notifica al profesor de la clase
    - No se puede avisar dos veces la misma clase (puede actualizar el motivo)
    """
    if user.role != "student":
        raise HTTPException(403, "Solo estudiantes pueden avisar ausencias")

    session = await db.get(ClassSession, session_id)
    if not session:
        raise HTTPException(404, "Clase no encontrada")
    if session.status == SessionStatus.cancelled:
        raise HTTPException(400, "Esta clase fue cancelada")

    now = _dt.now(_tz.utc)
    starts = session.starts_at_utc if session.starts_at_utc.tzinfo else session.starts_at_utc.replace(tzinfo=_tz.utc)
    if starts < now:
        raise HTTPException(400, "Esta clase ya pasó, no puedes avisar ausencia")

    # V3.9.46 P1 — Se usa la misma regla de audiencia que para ver la clase.
    # Antes bastaba con estar en el mismo nivel: se podía avisar ausencia de
    # una clase de otro grupo.
    from app.services.audience import puede_acceder_a_clase
    belongs = await puede_acceder_a_clase(db, user.user_id, session)
    if not belongs:
        raise HTTPException(403, "Esta clase no está en tu plan")

    # ¿Avisó con tiempo? (>= 2h antes)
    in_advance = (starts - now).total_seconds() >= 7200

    # ¿Ya existe un aviso? → actualizar
    existing = (await db.execute(
        select(AbsenceNotice).where(
            AbsenceNotice.session_id == session_id,
            AbsenceNotice.student_id == user.user_id,
        )
    )).scalar_one_or_none()

    if existing:
        existing.reason = body.reason.strip()
        existing.notified_in_advance = in_advance
    else:
        db.add(AbsenceNotice(
            session_id=session_id,
            student_id=user.user_id,
            reason=body.reason.strip(),
            notified_in_advance=in_advance,
        ))

    # Notificar al profe
    if session.teacher_id:
        student_user = await db.get(User, user.user_id)
        student_name = student_user.full_name if student_user else "Un estudiante"
        when = starts.strftime("%d/%m a las %H:%M")
        db.add(Notification(
            user_id=session.teacher_id,
            type=NotificationType.info,
            title="Un estudiante avisó que faltará",
            body=f"{student_name} no asistirá a '{session.title}' ({when}). Motivo: {body.reason[:120]}",
            link=f"/dashboard/teacher/sessions/{session_id}",
        ))

    await log_action(db, user.user_id, "notify_absence", "student", target_id=session_id)
    await db.commit()
    return {"ok": True, "notified_in_advance": in_advance}


@router.delete("/sessions/{session_id}/notify-absence")
async def cancel_absence_notice(
    session_id: str,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """V3.0: El estudiante retira su aviso de ausencia (al final sí puede ir)."""
    if user.role != "student":
        raise HTTPException(403)
    notice = (await db.execute(
        select(AbsenceNotice).where(
            AbsenceNotice.session_id == session_id,
            AbsenceNotice.student_id == user.user_id,
        )
    )).scalar_one_or_none()
    if not notice:
        raise HTTPException(404, "No tienes aviso de ausencia para esta clase")
    await db.delete(notice)
    await db.commit()
    return {"ok": True}


# ============= V3.0.2 — REAGENDAR CLASE DE PRUEBA =============

@router.post("/trial-class/reschedule")
async def request_trial_reschedule(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """V3.0.2: El estudiante pide reagendar su clase de prueba (solo si no asistió, 1 vez).

    Marca la solicitud para que el admin la vuelva a agendar. Notifica a los admins.
    """
    if user.role != "student":
        raise HTTPException(403, "Solo estudiantes")

    from app.models import TrialClass
    tc = (await db.execute(
        select(TrialClass).where(TrialClass.student_id == user.user_id)
    )).scalar_one_or_none()
    if not tc:
        raise HTTPException(404, "No tienes clase de prueba")
    if tc.status != "no_show":
        raise HTTPException(400, "Solo puedes reagendar si no asististe a tu clase de prueba")
    if tc.reschedule_count >= 1:
        raise HTTPException(400, "Ya reagendaste una vez. Contacta al instituto para más opciones.")
    if tc.reschedule_requested:
        raise HTTPException(400, "Ya pediste reagendar. Te contactaremos pronto.")

    tc.reschedule_requested = True

    # Notificar admins
    student_user = await db.get(User, user.user_id)
    admins = (await db.execute(
        select(User).where(User.role == UserRole.super_admin, User.is_active.is_(True))
    )).scalars().all()
    for adm in admins:
        db.add(Notification(
            user_id=adm.id,
            type=NotificationType.info,
            title="🔄 Solicitud de reagenda de clase de prueba",
            body=f"{student_user.full_name if student_user else 'Un estudiante'} pidió reagendar su clase de prueba (no asistió a la anterior).",
            link="/dashboard/admin/trial-classes",
        ))

    await log_action(db, user.user_id, "request_trial_reschedule", "student")
    await db.commit()
    return {"ok": True, "message": "Solicitud enviada. Te contactaremos para coordinar la nueva fecha."}


# ============================================================================
# V3.9.30 — ENTREGAR TAREAS CON ARCHIVO O AUDIO
# ============================================================================

@router.post("/assignments/{assignment_id}/upload")
async def upload_assignment_file(
    assignment_id: int,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    """El estudiante entrega su tarea como archivo: foto de su hoja, PDF o
    una grabación de audio (para practicar pronunciación).

    Se guarda en Cloudinary y queda enlazado a su entrega. El profesor lo ve
    al calificar, sin salir de la plataforma.
    """
    from starlette.concurrency import run_in_threadpool
    from app.services.cloudinary_service import cloudinary_ready, upload_image_sync

    a = await db.get(Assignment, assignment_id)
    if not a:
        raise HTTPException(404, "Tarea no encontrada")
    # V3.9.43 SEGURIDAD — No se puede entregar la tarea de otro conociendo el ID
    from app.services.audience import puede_acceder_a_tarea
    if not await puede_acceder_a_tarea(db, user.user_id, a):
        raise HTTPException(404, "Tarea no encontrada")

    tipo = (file.content_type or "").lower()
    permitido = (
        tipo.startswith("image/")
        or tipo.startswith("audio/")
        or tipo == "application/pdf"
    )
    if not permitido:
        raise HTTPException(
            400,
            "Solo se admiten imágenes (foto de tu hoja), PDF o audio.",
        )

    if not cloudinary_ready():
        raise HTTPException(
            503,
            "La subida de archivos no está disponible. Avísale a tu profesor.",
        )

    datos = await file.read()
    if not datos:
        raise HTTPException(400, "El archivo llegó vacío")
    limite = 20 * 1024 * 1024
    if len(datos) > limite:
        raise HTTPException(400, "El archivo es muy pesado. El máximo son 20 MB.")

    # Cloudinary guarda audio y PDF como "video"/"raw"; se marca el tipo
    es_medio = tipo.startswith("audio/") or tipo == "application/pdf"
    try:
        res = await run_in_threadpool(
            _subir_entrega, datos, f"entrega_{assignment_id}_{user.user_id}", es_medio
        )
    except Exception as e:
        raise HTTPException(502, f"No se pudo subir el archivo: {e}")

    sub = (await db.execute(
        select(AssignmentSubmission).where(
            AssignmentSubmission.assignment_id == assignment_id,
            AssignmentSubmission.student_id == user.user_id,
        )
    )).scalar_one_or_none()
    if not sub:
        sub = AssignmentSubmission(
            assignment_id=assignment_id, student_id=user.user_id,
            submitted_at=_dt.now(_tz.utc),
        )
        db.add(sub)
    sub.file_url = res["url"]
    sub.file_name = (file.filename or "entrega")[:120]
    if not sub.submitted_at:
        sub.submitted_at = _dt.now(_tz.utc)
    await db.commit()
    return {"ok": True, "file_url": sub.file_url, "file_name": sub.file_name}


def _subir_entrega(datos: bytes, public_id: str, es_medio: bool) -> dict:
    """Sube el archivo de una entrega. Audio y PDF necesitan otro modo."""
    import cloudinary
    import cloudinary.uploader
    from app.services.cloudinary_service import _ensure_config

    _ensure_config()
    res = cloudinary.uploader.upload(
        datos,
        public_id=public_id,
        folder="dorismon/entregas",
        overwrite=True,
        invalidate=True,
        resource_type="auto" if es_medio else "image",
    )
    return {"url": res.get("secure_url"), "public_id": res.get("public_id")}


# ============================================================================
# V3.9.36 — PEDIR REPONER UNA CLASE PERDIDA
# ============================================================================

@router.post("/sessions/{session_id}/request-makeup")
async def request_makeup(
    session_id: str,
    body: dict,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """El estudiante pide reponer una clase que perdió.

    No agenda nada: crea una solicitud que el admin aprueba y agenda. Así el
    calendario no se llena de reposiciones sin control.
    """
    from app.models import MakeupRequest

    # V3.9.67 — La clase perdida tiene que haber sido SUYA. Antes no se
    # comprobaba: se podía pedir reponer la clase de otro grupo.
    if user.role != "student":
        raise HTTPException(403, "Solo estudiantes piden reposiciones")
    s = await db.get(ClassSession, session_id)
    if not s:
        raise HTTPException(404, "Clase no encontrada")
    from app.services.audience import puede_acceder_a_clase
    if not await puede_acceder_a_clase(db, user.user_id, s):
        # ══ V3.9.68 — CAMBIAR DE GRUPO NO BORRA TU HISTORIA ══
        #
        # `puede_acceder_a_clase` mira la pertenencia ACTUAL. Correcto para
        # entrar a una clase futura, pero injusto para una PASADA:
        #
        #   Junio: María está en Grupo A y falta a una clase.
        #   Julio: María se transfiere al Grupo B.
        #   Después pide reponer aquella clase de junio -> 403.
        #
        # Se le negaba reponer una clase a la que sí pertenecía cuando
        # ocurrió. Va contra la regla que sostiene todo el sistema: la
        # historia no se reescribe.
        #
        # No se afloja la seguridad: NO basta con compartir nivel. Hace falta
        # EVIDENCIA de que esa sesión fue suya — que le pasaran lista o que
        # confirmara asistencia. Sin rastro, sigue siendo 403.
        from app.models import SessionAttendance
        _asistio = (await db.execute(
            select(SessionAttendance.id).where(
                SessionAttendance.session_id == session_id,
                SessionAttendance.student_id == user.user_id,
            ).limit(1)
        )).scalar_one_or_none()
        _confirmo = (await db.execute(
            select(ClassConfirmation.id).where(
                ClassConfirmation.session_id == session_id,
                ClassConfirmation.student_id == user.user_id,
            ).limit(1)
        )).scalar_one_or_none()
        if not (_asistio or _confirmo):
            raise HTTPException(403, "Esa clase no era tuya.")

    # Debe ser una clase que ya pasó
    fin = s.ends_at_utc
    if fin and fin.tzinfo is None:
        fin = fin.replace(tzinfo=_tz.utc)
    if fin and fin > _dt.now(_tz.utc):
        raise HTTPException(400, "Esa clase todavía no ha pasado")

    # No repetir la solicitud
    ya = (await db.execute(
        select(MakeupRequest).where(
            MakeupRequest.student_id == user.user_id,
            MakeupRequest.original_session_id == session_id,
            MakeupRequest.status.in_(["pending", "approved", "scheduled"]),
        )
    )).scalar_one_or_none()
    if ya:
        raise HTTPException(400, "Ya pediste reponer esa clase")

    motivo = (body.get("reason") or "").strip()
    if not motivo:
        raise HTTPException(400, "Cuéntanos brevemente qué pasó")

    quien = "teacher" if body.get("missed_by") == "teacher" else "student"

    req = MakeupRequest(
        student_id=user.user_id,
        original_session_id=session_id,
        reason=motivo[:500],
        missed_by=quien,
        preferred_date=(body.get("preferred_date") or "")[:60] or None,
    )
    db.add(req)

    # Avisar al admin para que la revise
    try:
        yo = await db.get(User, user.user_id)
        admins = (await db.execute(
            select(User).where(User.role == UserRole.super_admin)
        )).scalars().all()
        for a in admins:
            db.add(Notification(
                user_id=a.id, type=NotificationType.info,
                title="🔄 Solicitud de reposición",
                body=f"{yo.full_name if yo else 'Un estudiante'} pide reponer '{s.title}'.",
                link="/dashboard/admin/makeups",
            ))
    except Exception:
        pass

    await db.commit()
    return {"ok": True, "id": req.id, "status": "pending"}


@router.get("/makeup-requests")
async def my_makeup_requests(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """Las reposiciones que pidió este estudiante y en qué van."""
    from app.models import MakeupRequest

    # V3.9.37: la clase original es opcional (el instituto puede agendar una
    # reposición sin una clase concreta detrás), así que el join va opcional.
    # Antes, con join obligatorio, esas reposiciones no le aparecían.
    filas = (await db.execute(
        select(MakeupRequest, ClassSession)
        .outerjoin(ClassSession, MakeupRequest.original_session_id == ClassSession.id)
        .where(MakeupRequest.student_id == user.user_id)
        .order_by(MakeupRequest.created_at.desc())
    )).all()

    ESTADOS = {
        "pending": "Esperando respuesta",
        "approved": "Aprobada, buscando fecha",
        "scheduled": "¡Ya tiene fecha!",
        "rejected": "No aprobada",
    }

    out = []
    for r, orig in filas:
        nueva = await db.get(ClassSession, r.makeup_session_id) if r.makeup_session_id else None
        out.append({
            "id": r.id,
            "original_title": orig.title if orig else "Clase de reposición",
            "original_date": (orig.starts_at_utc.isoformat()
                              if (orig and orig.starts_at_utc) else None),
            "created_by": getattr(r, "created_by", "student"),
            "status": r.status,
            "status_label": ESTADOS.get(r.status, r.status),
            "reason": r.reason,
            "admin_note": r.admin_note,
            "makeup_date": nueva.starts_at_utc.isoformat() if nueva and nueva.starts_at_utc else None,
            "makeup_title": nueva.title if nueva else None,
        })
    return {"items": out}


@router.get("/assignments/{assignment_id}")
async def get_assignment_detail(
    assignment_id: int,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """V3.9.50 — Detalle de UNA tarea. Aquí SÍ se marca como vista.

    Este es el único punto donde `viewed_at` se escribe: abrir el detalle es
    el hecho real de "el estudiante vio esta tarea". Abrir el listado no lo es.
    """
    if user.role != "student":
        raise HTTPException(403)

    a = await db.get(Assignment, assignment_id)
    if not a:
        raise HTTPException(404, "Tarea no encontrada")

    # Misma regla de audiencia que el resto: no basta con conocer el ID
    from app.services.audience import puede_acceder_a_tarea
    if not await puede_acceder_a_tarea(db, user.user_id, a):
        raise HTTPException(404, "Tarea no encontrada")

    sub = (await db.execute(
        select(AssignmentSubmission).where(
            AssignmentSubmission.assignment_id == assignment_id,
            AssignmentSubmission.student_id == user.user_id,
        )
    )).scalar_one_or_none()

    # El hecho: abrió esta tarea
    ahora = _dt.now(_tz.utc)
    if not sub:
        sub = AssignmentSubmission(
            assignment_id=assignment_id, student_id=user.user_id,
            viewed_at=ahora,
        )
        db.add(sub)
    elif not sub.viewed_at:
        sub.viewed_at = ahora
    await db.commit()

    return {
        "id": a.id, "title": a.title,
        "description": a.description, "instructions": a.instructions,
        "kind": (a.kind.value if a.kind else "written"),
        "media_url": a.media_url,
        "blanks": _leer_blanks_est(a.blanks_json),
        "due_at": a.due_at.isoformat() if a.due_at else None,
        "max_score": float(a.max_score) if a.max_score else 100.0,
        "viewed_at": sub.viewed_at.isoformat() if sub.viewed_at else None,
        "started_at": sub.started_at.isoformat() if sub.started_at else None,
        "submitted_at": sub.submitted_at.isoformat() if sub.submitted_at else None,
        "content": sub.content,
        "file_url": sub.file_url, "file_name": sub.file_name,
        "score": float(sub.score) if sub.score is not None else None,
        "feedback": sub.feedback,
    }


@router.post("/assignments/{assignment_id}/draft")
async def save_assignment_draft(
    assignment_id: int,
    body: dict,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """V3.9.50 — Guardar un borrador. ESTE es el hecho que marca "empezada".

    ANTES `started_at` existía pero nada lo escribía: había un estado que el
    sistema no podía alcanzar nunca. Ahora el evento es claro —

        empieza:  el estudiante guarda contenido parcial
        termina:  entrega (submitted_at)

    Abrir la tarea NO la marca como empezada; solo como vista.
    """
    if user.role != "student":
        raise HTTPException(403)

    a = await db.get(Assignment, assignment_id)
    if not a:
        raise HTTPException(404, "Tarea no encontrada")

    from app.services.audience import puede_acceder_a_tarea
    if not await puede_acceder_a_tarea(db, user.user_id, a):
        raise HTTPException(404, "Tarea no encontrada")

    sub = (await db.execute(
        select(AssignmentSubmission).where(
            AssignmentSubmission.assignment_id == assignment_id,
            AssignmentSubmission.student_id == user.user_id,
        )
    )).scalar_one_or_none()

    if sub and sub.submitted_at:
        raise HTTPException(400, "Ya entregaste esta tarea")

    ahora = _dt.now(_tz.utc)
    contenido = (body.get("content") or "")

    if not sub:
        sub = AssignmentSubmission(
            assignment_id=assignment_id, student_id=user.user_id,
            viewed_at=ahora, started_at=ahora, content=contenido,
        )
        db.add(sub)
    else:
        if not sub.viewed_at:
            sub.viewed_at = ahora
        if not sub.started_at:
            sub.started_at = ahora
        sub.content = contenido

    await db.commit()
    return {"ok": True, "started_at": sub.started_at.isoformat() if sub.started_at else None}


@router.get("/my-progress")
async def my_academic_progress(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db),
):
    """V3.9.53 P3 — Qué le falta al estudiante para terminar su nivel.

    No un porcentaje suelto: requisito por requisito, con lo que se pide y lo
    que lleva. "Te falta subir 12 puntos en quizzes" se entiende; "63%" no.

    Devuelve TODAS sus matrículas: si lleva inglés y español, ve las dos por
    separado.
    """
    from app.services.progression import elegibilidad_de_enrollment
    from app.models import Enrollment, Level, Course, Certificate

    matriculas = (await db.execute(
        select(Enrollment, Level, Course)
        .join(Level, Enrollment.level_id == Level.id)
        .join(Course, Enrollment.course_id == Course.id)
        .where(Enrollment.student_id == user.user_id)
        .order_by(Enrollment.enrolled_at.desc())
    )).all()

    activas, historial = [], []
    for e, nivel, curso in matriculas:
        estado = getattr(e, "academic_status", "active") or "active"

        cert = (await db.execute(
            select(Certificate).where(
                Certificate.student_id == user.user_id,
                # V3.9.57 — El certificado pertenece a ESTA matrícula
                Certificate.enrollment_id == e.id,
                Certificate.revoked.is_(False),
            ).limit(1)
        )).scalar_one_or_none()

        base = {
            "enrollment_id": e.id,
            "course_name": curso.name,
            "level_code": nivel.code, "level_name": nivel.name,
            "academic_status": estado,
            "certificate_code": cert.code if cert else None,
        }

        if estado == "completed":
            historial.append({
                **base,
                "completed_at": e.completed_at.isoformat() if e.completed_at else None,
                "final_score": float(e.final_score) if e.final_score is not None else None,
                "final_result": e.final_result,
            })
        else:
            elegib = await elegibilidad_de_enrollment(db, e)
            activas.append({
                **base,
                "eligible": elegib["eligible"],
                "requirements": elegib["requirements"],
                "pending": elegib["pending"],
                "met_count": elegib["met_count"],
                "total_count": elegib["total_count"],
                "skills": elegib["metrics"]["skills"],
            })

    return {"active": activas, "history": historial}
