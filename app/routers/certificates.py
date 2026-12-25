"""Verificación pública de certificados y descarga directa del PDF."""
import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.models import Certificate, User, Course, Level

logger = logging.getLogger(__name__)

router = APIRouter(tags=["certificates"])


async def _certificado_valido(db: AsyncSession, code: str) -> Certificate:
    code = (code or "").strip()
    cert = (await db.execute(select(Certificate).where(Certificate.code == code))).scalar_one_or_none()
    if not cert and code.upper() != code:
        # Los códigos se generan en mayúsculas; tolerar enlaces escritos en minúsculas.
        cert = (await db.execute(select(Certificate).where(Certificate.code == code.upper()))).scalar_one_or_none()
    if not cert or cert.revoked:
        raise HTTPException(404, "Certificado no encontrado o revocado")
    return cert


@router.get("/certificate/verify/{code}")
async def verify_certificate(code: str, db: AsyncSession = Depends(get_db)):
    cert = await _certificado_valido(db, code)
    student = await db.get(User, cert.student_id)
    course = await db.get(Course, cert.course_id)
    level = await db.get(Level, cert.level_id)
    return {
        "valid": True, "code": cert.code,
        "student_name": student.full_name if student else "—",
        "course_name": course.name if course else "—",
        "level_code": level.code if level else "—",
        "level_name": level.name if level else "—",
        "hours": cert.hours,
        "final_grade": float(cert.final_grade) if cert.final_grade is not None else None,
        "issued_at": cert.issued_at.isoformat(),
    }


@router.get("/certificate/{code}/pdf")
async def download_certificate_pdf(
    code: str,
    inline: int = Query(0, description="1 = mostrar en el navegador en vez de descargar"),
    db: AsyncSession = Depends(get_db),
):
    """Descarga directa del certificado en PDF (diseño aprobado, con QR).

    Público: basta con conocer el código de verificación, igual que la página
    pública /certificate/{code}. Un código inexistente o anulado da 404.
    """
    cert = await _certificado_valido(db, code)
    student = await db.get(User, cert.student_id)
    course = await db.get(Course, cert.course_id)
    level = await db.get(Level, cert.level_id)

    from app.services.certificado_pdf import generar_certificado_pdf
    try:
        pdf = generar_certificado_pdf(
            student_name=student.full_name if student else "—",
            level_code=level.code if level else "",
            level_name=level.name if level else "",
            course_name=course.name if course else "",
            hours=cert.hours,
            final_grade=float(cert.final_grade) if cert.final_grade is not None else None,
            issued_at=cert.issued_at,
            code=cert.code,
        )
    except Exception:
        logger.exception("No se pudo generar el PDF del certificado %s", cert.code)
        raise HTTPException(500, "No se pudo generar el PDF del certificado. Intenta de nuevo.")

    nombre_seguro = re.sub(r"[^A-Za-z0-9_-]", "", cert.code) or "certificado"
    disposicion = "inline" if inline else "attachment"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'{disposicion}; filename="Certificado-Dorismon-{nombre_seguro}.pdf"',
            "Cache-Control": "no-store",
        },
    )
