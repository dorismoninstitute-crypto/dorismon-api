"""Helper compartido para resolver las modalidades incluidas en un Plan."""
import unicodedata

_ORDEN = ("online", "presencial", "hibrida")

_FALLBACK_BY_CODE = {
    "starter": ["online"],
    "professional": ["online", "hibrida"],
    "academy": ["online", "presencial", "hibrida"],
}


def _norm(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower()


def get_plan_allowed_modalities(plan, plan_features=None) -> list[str]:
    """Devuelve las modalidades permitidas para un Plan (en orden canónico).

    1. Si el plan tiene PlanFeature incluidos que mencionan 'modalidad', se parsean
       desde ese texto (fuente editable por Dirección).
    2. Si no tiene ninguno, se usa el mapa por código (starter/professional/academy)
       y para planes personalizados se permiten todas las modalidades.
    """
    encontradas: set[str] = set()
    for f in (plan_features or []):
        if not getattr(f, "is_included", True):
            continue
        txt = _norm(getattr(f, "feature", "") or "")
        if "modalidad" not in txt:
            continue
        if "online" in txt:
            encontradas.add("online")
        if "presencial" in txt:
            encontradas.add("presencial")
        if "hibrid" in txt:
            encontradas.add("hibrida")

    if encontradas:
        return [m for m in _ORDEN if m in encontradas]

    code = _norm(getattr(plan, "code", "") or "").strip()
    if code in _FALLBACK_BY_CODE:
        return list(_FALLBACK_BY_CODE[code])

    return list(_ORDEN)
