import datetime
import json
import re
from typing import Any, Dict, List, Optional, Tuple
from services.integridad_service import hoy_lima

MESES_ES = {
    1: "Enero",
    2: "Febrero",
    3: "Marzo",
    4: "Abril",
    5: "Mayo",
    6: "Junio",
    7: "Julio",
    8: "Agosto",
    9: "Septiembre",
    10: "Octubre",
    11: "Noviembre",
    12: "Diciembre",
}

PREFERENCIAS_IA_DEFAULT: Dict[str, bool] = {
    "sugerenciasDiarias": True,
    "incluirDiarioAnalisis": True,
    "alertasPatronInusual": True,
}

FAQ_SOPORTE: List[Dict[str, str]] = [
    {
        "id": "faq-ia",
        "pregunta": "¿Cómo utiliza NeuroPausa la inteligencia artificial en mi panel?",
        "respuesta": (
            "La IA analiza únicamente los registros que tú autorizas (síntomas, sueño y energía) "
            "para generar micro-hábitos y alertas orientativas. Nunca reemplaza una consulta médica "
            "ni realiza diagnósticos clínicos."
        ),
    },
    {
        "id": "faq-privacidad",
        "pregunta": "¿Quién puede ver mis datos de salud?",
        "respuesta": (
            "Tus registros son estrictamente privados y están cifrados en tránsito. Solo tú tienes "
            "acceso a tu historial y puedes descargar una copia o eliminar tu cuenta en cualquier momento."
        ),
    },
    {
        "id": "faq-plan",
        "pregunta": "¿Cómo funciona el Plan NeuroPausa+?",
        "respuesta": (
            "El Plan NeuroPausa+ desbloquea recomendaciones personalizadas ampliadas, análisis "
            "extendido de tendencias y recordatorios inteligentes. Puedes revisar tu estado en Perfil."
        ),
    },
    {
        "id": "faq-citas",
        "pregunta": "¿Puedo cambiar o consultar mis citas con especialistas?",
        "respuesta": (
            "Sí. Desde la sección Especialistas puedes explorar perfiles verificados, verificar si "
            "atienden de forma virtual o presencial y consultar el detalle de todas tus citas agendadas."
        ),
    },
    {
        "id": "faq-portabilidad",
        "pregunta": "¿Cómo descargo mis datos o elimino mi cuenta?",
        "respuesta": (
            "En Perfil → Privacidad encontrarás los botones para exportar toda tu información en "
            "formato JSON o PDF, así como la opción de eliminación definitiva con doble confirmación."
        ),
    },
]

CATEGORIAS_SOPORTE = {
    "Cuenta y acceso",
    "Privacidad y datos",
    "Especialistas y citas",
    "Suscripción y pagos",
    "Problema técnico",
    "Otro",
}


def formatear_mes_anio_es(fecha: Any) -> str:
    if not fecha:
        return ""
    if isinstance(fecha, (datetime.datetime, datetime.date)):
        mes = MESES_ES.get(fecha.month, "")
        return f"{mes} {fecha.year}".strip()
    return str(fecha)


def formatear_nombre_plan(plan: Optional[str], estado: Optional[str]) -> str:
    plan_norm = (plan or "free").strip().lower()
    estado_norm = (estado or "free").strip().lower()
    if estado_norm == "activa" and plan_norm == "anual":
        return "Plan NeuroPausa+ Anual"
    if estado_norm == "activa" and plan_norm == "mensual":
        return "Plan NeuroPausa+ Mensual"
    if estado_norm == "activa" and plan_norm != "free":
        return "Plan NeuroPausa+"
    return "Plan Gratuito"


def validar_fecha_nacimiento(fecha_raw: Any) -> Tuple[bool, Optional[datetime.date], Optional[str]]:
    if fecha_raw is None or str(fecha_raw).strip() == "":
        return True, None, None
    texto = str(fecha_raw).strip()
    try:
        fecha = datetime.date.fromisoformat(texto)
    except ValueError:
        return False, None, "Formato de fecha de nacimiento inválido (usa YYYY-MM-DD)"

    hoy = hoy_lima()
    if fecha >= hoy:
        return False, None, "La fecha de nacimiento debe ser anterior a hoy"

    edad = hoy.year - fecha.year - ((hoy.month, hoy.day) < (fecha.month, fecha.day))
    if edad < 18 or edad > 110:
        return False, None, "Ingresa una fecha de nacimiento válida (entre 18 y 110 años)"

    return True, fecha, None


def validar_telefono(telefono_raw: Any) -> Tuple[bool, str, Optional[str]]:
    tel = str(telefono_raw or "").strip()
    if not tel:
        return True, "", None
    digitos = re.sub(r"[\s\-\+\(\)]", "", tel)
    if not digitos.isdigit() or len(digitos) < 7 or len(digitos) > 15:
        return False, tel, "Ingresa un número de teléfono válido (entre 7 y 15 dígitos)"
    return True, tel, None


def normalizar_preferencias_ia(raw: Any) -> Dict[str, bool]:
    prefs = dict(PREFERENCIAS_IA_DEFAULT)
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {}
    if isinstance(raw, dict):
        for clave in PREFERENCIAS_IA_DEFAULT:
            if clave in raw:
                prefs[clave] = bool(raw[clave])
    return prefs


def validar_consulta_soporte(datos: Dict[str, Any]) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    if not isinstance(datos, dict):
        return None, "No se recibieron datos válidos"

    categoria = (datos.get("categoria") or "Otro").strip()
    if categoria not in CATEGORIAS_SOPORTE:
        categoria = "Otro"

    asunto = (datos.get("asunto") or "").strip()
    mensaje = (datos.get("mensaje") or "").strip()

    if len(asunto) < 4 or len(asunto) > 120:
        return None, "El asunto debe tener entre 4 y 120 caracteres"
    if len(mensaje) < 10 or len(mensaje) > 2000:
        return None, "El mensaje debe tener entre 10 y 2000 caracteres"

    return {
        "categoria": categoria,
        "asunto": asunto,
        "mensaje": mensaje,
    }, None


def _escapar_pdf_texto(texto: str) -> str:
    """Convierte texto UTF-8 a Latin-1 seguro y escapa caracteres especiales PDF."""
    latin1 = (texto or "").encode("latin-1", "replace").decode("latin-1")
    return latin1.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _envolver_lineas(texto: str, ancho: int = 86) -> List[str]:
    palabras = (texto or "").split()
    if not palabras:
        return [""]
    lineas: List[str] = []
    actual = ""
    for p in palabras:
        candidato = f"{actual} {p}".strip()
        if len(candidato) <= ancho:
            actual = candidato
        else:
            if actual:
                lineas.append(actual)
            actual = p[:ancho]
    if actual:
        lineas.append(actual)
    return lineas


def generar_pdf_portabilidad(paquete: Dict[str, Any]) -> bytes:
    """
    Genera un documento PDF 1.4 válido en Python puro con la copia completa
    de los datos personales de la usuaria (RF-69: derecho de portabilidad).
    """
    cuenta = paquete.get("cuenta") or {}
    suscripcion = paquete.get("suscripcion") or {}
    prefs_ia = paquete.get("preferenciasIA") or {}
    diario = paquete.get("diarioSintomas") or []
    citas = paquete.get("citas") or []

    lineas: List[Tuple[str, bool]] = [
        ("NEUROPAUSA - COPIA DE DATOS PERSONALES (PORTABILIDAD)", True),
        (f"Fecha de generacion: {paquete.get('exportadoEn', '')}", False),
        ("", False),
        ("1. DATOS DE CUENTA Y PERFIL", True),
        (f"Nombre completo: {cuenta.get('nombre', '')} {cuenta.get('apellidos', '')}".strip(), False),
        (f"Correo electronico: {cuenta.get('correo', '')}", False),
        (f"DNI: {cuenta.get('dni') or 'No registrado'}", False),
        (f"Telefono: {cuenta.get('telefono') or 'No registrado'}", False),
        (f"Direccion: {cuenta.get('direccion') or 'No registrada'}", False),
        (f"Fecha de nacimiento: {cuenta.get('fechaNacimiento') or 'No registrada'}", False),
        (f"Etapa actual: {cuenta.get('etapa') or 'No definida'}", False),
        (f"Trato preferido: {cuenta.get('tratoPreferido') or 'femenino'}", False),
        (f"Miembro desde: {cuenta.get('miembroDesde') or 'No disponible'}", False),
        ("", False),
        ("2. PLAN Y SUSCRIPCION", True),
        (f"Plan activo: {suscripcion.get('planNombre', 'Plan Gratuito')} ({suscripcion.get('estado', 'free')})", False),
        ("", False),
        ("3. PREFERENCIAS DE PRIVACIDAD E IA", True),
        (f"Sugerencias diarias personalizadas: {'Activado' if prefs_ia.get('sugerenciasDiarias') else 'Desactivado'}", False),
        (f"Incluir registros del diario en analisis: {'Activado' if prefs_ia.get('incluirDiarioAnalisis') else 'Desactivado'}", False),
        (f"Alertas ante patrones inusuales: {'Activado' if prefs_ia.get('alertasPatronInusual') else 'Desactivado'}", False),
        ("", False),
        (f"4. REGISTROS DEL DIARIO ({len(diario)} registros)", True),
    ]

    if not diario:
        lineas.append(("Sin registros en el diario de sintomas.", False))
    else:
        for reg in diario[:60]:
            resumen = (
                f"- {reg.get('fecha', '')} | Energia: {reg.get('energia', '-')} | "
                f"Sueno: {reg.get('calidadSueno') or '-'}/5 | Sintomas: {reg.get('sintomas', 'Ninguno')}"
            )
            for sub in _envolver_lineas(resumen):
                lineas.append((sub, False))
            if reg.get("nota"):
                for sub in _envolver_lineas(f"  Nota: {reg.get('nota')}"):
                    lineas.append((sub, False))

    lineas.append(("", False))
    lineas.append((f"5. CITAS MEDICAS ({len(citas)} citas)", True))
    if not citas:
        lineas.append(("Sin citas registradas.", False))
    else:
        for c in citas[:40]:
            resumen = (
                f"- {c.get('fechaHora', '')} | {c.get('doctor', '')} ({c.get('especialidad', '')}) | "
                f"{c.get('modalidad', '')} | Estado: {c.get('estado', '')}"
            )
            for sub in _envolver_lineas(resumen):
                lineas.append((sub, False))

    # Paginación simple (máximo 48 líneas por página A4)
    lineas_por_pagina = 48
    paginas = [
        lineas[i:i + lineas_por_pagina]
        for i in range(0, len(lineas), lineas_por_pagina)
    ] or [[("Sin datos", False)]]

    objetos: List[bytes] = []
    # 1: Catalog, 2: Pages, 3: Font Regular, 4: Font Bold
    # Luego por cada página: Content stream y Page object
    page_obj_ids: List[int] = []
    content_objs: List[Tuple[int, int, bytes]] = []
    next_id = 5

    for pagina in paginas:
        content_id = next_id
        page_id = next_id + 1
        next_id += 2
        page_obj_ids.append(page_id)

        comandos = ["BT", "50 790 Td"]
        for texto, es_titulo in pagina:
            fuente = "/F2" if es_titulo else "/F1"
            tam = 11 if es_titulo else 9.5
            comandos.append(f"{fuente} {tam} Tf")
            comandos.append(f"({_escapar_pdf_texto(texto)}) Tj")
            comandos.append("0 -15 Td")
        comandos.append("ET")
        stream_bytes = "\n".join(comandos).encode("latin-1", "replace")
        content_objs.append((content_id, page_id, stream_bytes))

    kids_str = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    objetos.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objetos.append(
        f"2 0 obj\n<< /Type /Pages /Kids [{kids_str}] /Count {len(page_obj_ids)} >>\nendobj\n".encode("ascii")
    )
    objetos.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>\nendobj\n")
    objetos.append(b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>\nendobj\n")

    for content_id, page_id, stream_bytes in content_objs:
        objetos.append(
            f"{content_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        )
        objetos.append(
            (
                f"{page_id} 0 obj\n"
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
                f"/Contents {content_id} 0 R >>\nendobj\n"
            ).encode("ascii")
        )

    header = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    body = bytearray(header)
    offsets = [0]
    for obj in objetos:
        offsets.append(len(body))
        body.extend(obj)

    xref_pos = len(body)
    body.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    body.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        body.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    body.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(body)
