import datetime
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

MAX_COMENTARIOS_LEN = 500

MAPA_ENERGIA_A_NUM = {"Difícil": 1, "Regular": 3, "Bien": 5}
MAPA_NUM_A_ENERGIA = {1: "Difícil", 2: "Difícil", 3: "Regular", 4: "Bien", 5: "Bien"}

MAPA_INTENSIDAD_A_NUM = {
    "leve": 1,
    "moderada": 3,
    "intensa": 5,
    "1": 1,
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
}
MAPA_NUM_A_INTENSIDAD = {
    1: "Leve",
    2: "Leve",
    3: "Moderada",
    4: "Intensa",
    5: "Intensa",
}

TZ_PERU = datetime.timezone(datetime.timedelta(hours=-5))


def fecha_hoy_peru() -> datetime.date:
    return datetime.datetime.now(TZ_PERU).date()


def normalizar_intensidad(valor: Any) -> int:
    if isinstance(valor, int):
        return max(1, min(5, valor))
    clave = str(valor or "moderada").strip().lower()
    return MAPA_INTENSIDAD_A_NUM.get(clave, 3)


def etiqueta_intensidad(nivel: Optional[int]) -> str:
    if nivel is None:
        return "Moderada"
    return MAPA_NUM_A_INTENSIDAD.get(max(1, min(5, int(nivel))), "Moderada")


def calcular_puntaje_sueno(
    horas_sueno: Optional[float],
    despertares: Optional[int],
    fallback_energia_num: int = 3,
) -> int:
    """
    RF-28: Calcula un puntaje real de calidad de sueño (1 a 5) a partir de
    horas dormidas y despertares nocturnos. Si la usuaria no ingresó datos
    de sueño, conserva compatibilidad con el puntaje de energía.
    """
    if horas_sueno is None and despertares is None:
        return max(1, min(5, int(fallback_energia_num)))

    horas = float(horas_sueno) if horas_sueno is not None else 7.0
    desp = int(despertares) if despertares is not None else 0

    if horas >= 7.0 and horas <= 9.5:
        base = 5.0
    elif horas >= 6.0 or (horas > 9.5 and horas <= 10.5):
        base = 4.0
    elif horas >= 5.0:
        base = 3.0
    elif horas >= 4.0:
        base = 2.0
    else:
        base = 1.0

    # Penalización por despertares nocturnos
    if desp == 1:
        base -= 0.5
    elif desp == 2:
        base -= 1.0
    elif desp >= 3:
        base -= 2.0

    return max(1, min(5, int(round(base))))


def validar_entrada_diario(datos: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    if not isinstance(datos, dict):
        return None, "Datos de registro inválidos"

    energia = (datos.get("energia") or "").strip()
    nivel_energia = MAPA_ENERGIA_A_NUM.get(energia)
    if nivel_energia is None:
        return None, "Selecciona tu nivel de energía (Difícil, Regular o Bien)"

    comentarios = (datos.get("comentarios") or "").strip()
    if len(comentarios) > MAX_COMENTARIOS_LEN:
        return None, f"Las notas no pueden superar los {MAX_COMENTARIOS_LEN} caracteres"

    horas_raw = datos.get("horasSueno")
    horas_sueno: Optional[float] = None
    if horas_raw not in (None, ""):
        try:
            horas_sueno = round(float(horas_raw), 1)
        except (TypeError, ValueError):
            return None, "Las horas dormidas deben ser un número válido"
        if horas_sueno < 0 or horas_sueno > 24:
            return None, "Las horas dormidas deben estar entre 0 y 24"

    desp_raw = datos.get("despertaresNocturnos")
    despertares: Optional[int] = None
    if desp_raw not in (None, ""):
        try:
            despertares = int(desp_raw)
        except (TypeError, ValueError):
            return None, "Los despertares nocturnos deben ser un número entero"
        if despertares < 0 or despertares > 20:
            return None, "Los despertares nocturnos deben estar entre 0 y 20"

    sintomas_raw = datos.get("sintomas") or []
    if not isinstance(sintomas_raw, list):
        return None, "Formato de síntomas inválido"

    sintomas_limpios = []
    vistos = set()
    for item in sintomas_raw:
        if not isinstance(item, dict):
            continue
        try:
            id_cat = int(item.get("idCatSintoma"))
        except (TypeError, ValueError):
            continue
        if id_cat in vistos:
            continue
        vistos.add(id_cat)
        sintomas_limpios.append({
            "idCatSintoma": id_cat,
            "intensidad": normalizar_intensidad(item.get("intensidad")),
        })

    calidad_sueno = calcular_puntaje_sueno(horas_sueno, despertares, nivel_energia)

    return {
        "energia": energia,
        "nivel_energia": nivel_energia,
        "calidad_sueno": calidad_sueno,
        "horas_sueno": horas_sueno,
        "despertares": despertares,
        "comentarios": comentarios,
        "sintomas": sintomas_limpios,
    }, None


def calcular_racha_diario(fechas: List[datetime.date], hoy: Optional[datetime.date] = None) -> Tuple[int, bool]:
    """
    RF-30: Recalcula la racha de días calendario consecutivos con registro.
    - Si el último registro es hoy o ayer, cuenta días consecutivos hacia atrás.
    - Si se omitió un día calendario completo (diferencia > 1 día), la racha es 0.
    - Al guardar un registro hoy después de omitir un día, pasa a 1.
    """
    if not fechas:
        return 0, False

    unicas = sorted(set(fechas), reverse=True)
    hoy_ref = hoy or fecha_hoy_peru()
    ultima = unicas[0]
    registro_hoy = ultima >= hoy_ref

    if (hoy_ref - ultima).days > 1:
        return 0, False

    racha = 1
    for i in range(1, len(unicas)):
        if (unicas[i - 1] - unicas[i]).days == 1:
            racha += 1
        else:
            break
    return racha, registro_hoy


# ===========================================================
# RF-24: Catálogo contextual de micro-hábitos por síntoma
# ===========================================================

CATALOGO_MICROHABITOS = {
    "insomnio": [
        {
            "clave": "descanso-consciente",
            "titulo": "Descanso consciente",
            "descripcion": "Evita pantallas 45 min antes de dormir y baja la iluminación para favorecer la melatonina.",
            "imagen": "../../../shared/assets/images/buensuenio.jpeg",
            "sintomaAsociado": "Insomnio",
        },
        {
            "clave": "respiracion-478",
            "titulo": "Respiración 4-7-8 nocturna",
            "descripcion": "Inhala 4 s, sostén 7 s y exhala 8 s durante 4 ciclos antes de acostarte.",
            "imagen": "../../../shared/assets/images/manejoestres.jpg",
            "sintomaAsociado": "Insomnio",
        },
        {
            "clave": "infusion-tibia-noche",
            "titulo": "Infusión tibia sin cafeína",
            "descripcion": "Prepara manzanilla o tilo 1 hora antes de dormir para indicar al cuerpo que inicia el descanso.",
            "imagen": "../../../shared/assets/images/Sueno1.jpg",
            "sintomaAsociado": "Insomnio",
        },
        {
            "clave": "descarga-mental-nocturna",
            "titulo": "Lista de pendientes en papel",
            "descripcion": "Anota en 2 minutos lo que queda para mañana y cierra el cuaderno para despejar la mente.",
            "imagen": "../../../shared/assets/images/bienestar.jpg",
            "sintomaAsociado": "Insomnio",
        },
        {
            "clave": "ambiente-fresco-sueno",
            "titulo": "Ventilación y luz cálida",
            "descripcion": "Refresca tu habitación 15 minutos antes de acostarte y usa luz tenue en lugar de luz blanca.",
            "imagen": "../../../shared/assets/images/buensuenio.jpeg",
            "sintomaAsociado": "Insomnio",
        },
        {
            "clave": "relajacion-muscular-breve",
            "titulo": "Relajación progresiva de hombros",
            "descripcion": "Suelta la tensión de mandíbula, cuello y hombros exhalando despacio durante 3 minutos.",
            "imagen": "../../../shared/assets/images/manejoestres.jpg",
            "sintomaAsociado": "Insomnio",
        },
    ],
    "sofocos": [
        {
            "clave": "hidratacion-fresca",
            "titulo": "Hidratación fresca y capas ligeras",
            "descripcion": "Bebe un vaso de agua fría y evita cafeína o picantes en las próximas horas.",
            "imagen": "../../../shared/assets/images/Hidratacion.jfif",
            "sintomaAsociado": "Sofocos",
        },
        {
            "clave": "respiracion-enfriamiento",
            "titulo": "Respiración pausada (6 por minuto)",
            "descripcion": "Inhala lento 5 s y exhala 5 s durante 3 minutos para reducir la intensidad del bochorno.",
            "imagen": "../../../shared/assets/images/manejoestres.jpg",
            "sintomaAsociado": "Sofocos",
        },
        {
            "clave": "compresa-fresca-nuca",
            "titulo": "Toque fresco en muñecas y nuca",
            "descripcion": "Aplica agua fresca en muñecas o detrás del cuello durante 1 minuto al sentir calor súbito.",
            "imagen": "../../../shared/assets/images/Hidratacion.jfif",
            "sintomaAsociado": "Sofocos",
        },
        {
            "clave": "pausa-sin-cafeina-tarde",
            "titulo": "Tarde sin bebidas calientes ni café",
            "descripcion": "Cambia el café o té caliente de la tarde por agua con limón o infusión fría.",
            "imagen": "../../../shared/assets/images/bienestar.jpg",
            "sintomaAsociado": "Sofocos",
        },
        {
            "clave": "ropa-algodon-transpirable",
            "titulo": "Capas ligeras de algodón",
            "descripcion": "Elige prendas transpirables en capas para adaptarte rápido ante cualquier cambio térmico.",
            "imagen": "../../../shared/assets/images/bienestar.jpg",
            "sintomaAsociado": "Sofocos",
        },
        {
            "clave": "caminata-sombra-suave",
            "titulo": "Pausa breve en espacio ventilado",
            "descripcion": "Acércate a una ventana o da una vuelta corta en un lugar fresco para regular tu pulso.",
            "imagen": "../../../shared/assets/images/ejercicioysalud.jpg",
            "sintomaAsociado": "Sofocos",
        },
    ],
    "ansiedad": [
        {
            "clave": "respiracion-478",
            "titulo": "Respiración 4-7-8",
            "descripcion": "Inhala 4 s, sostén 7 s y exhala 8 s para activar tu respuesta de calma en minutos.",
            "imagen": "../../../shared/assets/images/manejoestres.jpg",
            "sintomaAsociado": "Ansiedad",
        },
        {
            "clave": "pausa-sensorial-54321",
            "titulo": "Anclaje sensorial 5-4-3-2-1",
            "descripcion": "Nombra 5 cosas que ves, 4 que sientes y 3 que escuchas para volver al presente.",
            "imagen": "../../../shared/assets/images/bienestar.jpg",
            "sintomaAsociado": "Ansiedad",
        },
        {
            "clave": "respiracion-cuadrada-4444",
            "titulo": "Respiración cuadrada 4-4-4-4",
            "descripcion": "Inhala 4 s, retén 4 s, exhala 4 s y espera 4 s durante 5 rondas lentas.",
            "imagen": "../../../shared/assets/images/manejoestres.jpg",
            "sintomaAsociado": "Ansiedad",
        },
        {
            "clave": "pausa-notificaciones-30",
            "titulo": "30 minutos sin notificaciones",
            "descripcion": "Silencia alertas del celular media hora para reducir la sobrecarga mental.",
            "imagen": "../../../shared/assets/images/bienestar.jpg",
            "sintomaAsociado": "Ansiedad",
        },
        {
            "clave": "estiramiento-cuello-calma",
            "titulo": "Soltar mandíbula y hombros",
            "descripcion": "Baja los hombros, despega la lengua del paladar y haz 3 exhalaciones largas.",
            "imagen": "../../../shared/assets/images/ejercicioysalud.jpg",
            "sintomaAsociado": "Ansiedad",
        },
        {
            "clave": "escritura-preocupacion",
            "titulo": "Separar lo que sí puedes controlar",
            "descripcion": "Escribe en una línea qué depende de ti hoy y pospón el resto con compasión.",
            "imagen": "../../../shared/assets/images/cambioemocion.jpg",
            "sintomaAsociado": "Ansiedad",
        },
    ],
    "niebla mental": [
        {
            "clave": "pausa-cognitiva-10",
            "titulo": "Pausa cognitiva sin pantallas",
            "descripcion": "Descansa la vista 5 minutos cada hora y anota 3 prioridades clave en papel.",
            "imagen": "../../../shared/assets/images/nieblamental.jpg",
            "sintomaAsociado": "Niebla mental",
        },
        {
            "clave": "hidratacion-fresca",
            "titulo": "Hidratación + caminata breve",
            "descripcion": "Toma agua y camina 10 minutos para oxigenar y despejar la concentración.",
            "imagen": "../../../shared/assets/images/ejercicioysalud.jpg",
            "sintomaAsociado": "Niebla mental",
        },
        {
            "clave": "bloque-enfoque-unico",
            "titulo": "Una sola tarea por 20 minutos",
            "descripcion": "Cierra pestañas extra y enfócate en una actividad concreta sin multitarea.",
            "imagen": "../../../shared/assets/images/nieblamental.jpg",
            "sintomaAsociado": "Niebla mental",
        },
        {
            "clave": "luz-natural-manana",
            "titulo": "5 minutos de luz natural",
            "descripcion": "Asómate al exterior o a una ventana iluminada para activar tu alerta mental.",
            "imagen": "../../../shared/assets/images/bienestar.jpg",
            "sintomaAsociado": "Niebla mental",
        },
        {
            "clave": "snack-proteina-agua",
            "titulo": "Agua + merienda ligera equilibrada",
            "descripcion": "Combina un vaso de agua con frutos secos o fruta para evitar bajones de atención.",
            "imagen": "../../../shared/assets/images/Hidratacion.jfif",
            "sintomaAsociado": "Niebla mental",
        },
        {
            "clave": "respiracion-claridad",
            "titulo": "Respiración energizante suave",
            "descripcion": "Haz 6 respiraciones profundas llenando el abdomen para oxigenar y recuperar foco.",
            "imagen": "../../../shared/assets/images/manejoestres.jpg",
            "sintomaAsociado": "Niebla mental",
        },
    ],
    "fatiga": [
        {
            "clave": "movimiento-suave",
            "titulo": "Estiramiento suave de 5 minutos",
            "descripcion": "Moviliza cuello, hombros y espalda para reactivar tu energía sin agotarte.",
            "imagen": "../../../shared/assets/images/ejercicioysalud.jpg",
            "sintomaAsociado": "Fatiga",
        },
        {
            "clave": "descanso-consciente",
            "titulo": "Micro-descanso restaurador",
            "descripcion": "Cierra los ojos 10 minutos en un espacio tranquilo sin estímulos digitales.",
            "imagen": "../../../shared/assets/images/buensuenio.jpeg",
            "sintomaAsociado": "Fatiga",
        },
        {
            "clave": "hidratacion-energia",
            "titulo": "Vaso de agua antes del café",
            "descripcion": "Rehidrata tu cuerpo al sentir cansancio; la deshidratación leve aumenta la fatiga.",
            "imagen": "../../../shared/assets/images/Hidratacion.jfif",
            "sintomaAsociado": "Fatiga",
        },
        {
            "clave": "caminata-ritmo-tranquilo",
            "titulo": "Caminata ligera de 8 minutos",
            "descripcion": "Camina a paso cómodo para estimular la circulación sin sobrecargar tu cuerpo.",
            "imagen": "../../../shared/assets/images/ejercicioysalud.jpg",
            "sintomaAsociado": "Fatiga",
        },
        {
            "clave": "prioridad-unica-energia",
            "titulo": "Elegir solo 1 tarea esencial hoy",
            "descripcion": "Reduce la autoexigencia hoy: completa lo más importante y date permiso de descansar.",
            "imagen": "../../../shared/assets/images/bienestar.jpg",
            "sintomaAsociado": "Fatiga",
        },
        {
            "clave": "pausa-respiracion-profunda",
            "titulo": "Respiración diafragmática lenta",
            "descripcion": "Respira profundo 5 veces con los ojos cerrados para aliviar el desgaste acumulado.",
            "imagen": "../../../shared/assets/images/manejoestres.jpg",
            "sintomaAsociado": "Fatiga",
        },
    ],
    "cambios de ánimo": [
        {
            "clave": "escritura-emocional",
            "titulo": "Pausa de escritura sin filtros",
            "descripcion": "Dedica 3 minutos a escribir qué disparó tu emoción hoy para liberar tensión mental.",
            "imagen": "../../../shared/assets/images/cambioemocion.jpg",
            "sintomaAsociado": "Cambios de ánimo",
        },
        {
            "clave": "respiracion-478",
            "titulo": "Respiración 4-7-8",
            "descripcion": "Inhala 4 s, sostén 7 s y exhala 8 s para regular el sistema nervioso.",
            "imagen": "../../../shared/assets/images/manejoestres.jpg",
            "sintomaAsociado": "Cambios de ánimo",
        },
        {
            "clave": "musica-calma-5min",
            "titulo": "5 minutos de música serena",
            "descripcion": "Escucha una canción que te transmita paz mientras te regalas una pausa sin apuros.",
            "imagen": "../../../shared/assets/images/AnimoFeliz.jpg",
            "sintomaAsociado": "Cambios de ánimo",
        },
        {
            "clave": "gratitud-breve-hoy",
            "titulo": "Nombrar 2 cosas que agradeces hoy",
            "descripcion": "Reconoce dos momentos pequeños que te dieron alivio o compañía en el día.",
            "imagen": "../../../shared/assets/images/bienestar.jpg",
            "sintomaAsociado": "Cambios de ánimo",
        },
        {
            "clave": "caminata-cambio-aire",
            "titulo": "Cambiar de espacio por 5 minutos",
            "descripcion": "Sal a tomar aire fresco o cambia de habitación para interrumpir el ciclo de irritabilidad.",
            "imagen": "../../../shared/assets/images/ejercicioysalud.jpg",
            "sintomaAsociado": "Cambios de ánimo",
        },
        {
            "clave": "autocompasion-pausa",
            "titulo": "Mensaje de autocompasión",
            "descripcion": "Háblate con la misma amabilidad con la que acompañarías a una amiga en un día difícil.",
            "imagen": "../../../shared/assets/images/cambioemocion.jpg",
            "sintomaAsociado": "Cambios de ánimo",
        },
    ],
}

MICROHABITOS_DEFAULT = [
    {
        "clave": "descanso-consciente",
        "titulo": "Descanso consciente",
        "descripcion": "Evita pantallas 45 min antes de dormir para mejorar la calidad del sueño.",
        "imagen": "../../../shared/assets/images/buensuenio.jpeg",
        "sintomaAsociado": "Bienestar general",
    },
    {
        "clave": "respiracion-478",
        "titulo": "Respiración 4-7-8",
        "descripcion": "Inhala 4 s, sostén 7 s y exhala 8 s para calmar la mente en minutos.",
        "imagen": "../../../shared/assets/images/manejoestres.jpg",
        "sintomaAsociado": "Bienestar general",
    },
    {
        "clave": "hidratacion-consciente",
        "titulo": "Pausa de hidratación",
        "descripcion": "Toma un vaso de agua fresca a media mañana y otro a media tarde para cuidar tu energía.",
        "imagen": "../../../shared/assets/images/Hidratacion.jfif",
        "sintomaAsociado": "Bienestar general",
    },
    {
        "clave": "estiramiento-diario-5",
        "titulo": "Estiramiento suave de 5 minutos",
        "descripcion": "Estira espalda, cuello y brazos para liberar rigidez acumulada durante el día.",
        "imagen": "../../../shared/assets/images/ejercicioysalud.jpg",
        "sintomaAsociado": "Bienestar general",
    },
    {
        "clave": "pausa-gratitud-noche",
        "titulo": "Cierre tranquilo del día",
        "descripcion": "Antes de dormir, recuerda un momento de calma o gratitud que viviste hoy.",
        "imagen": "../../../shared/assets/images/bienestar.jpg",
        "sintomaAsociado": "Bienestar general",
    },
    {
        "clave": "caminata-aire-libre",
        "titulo": "10 minutos al aire libre",
        "descripcion": "Da una caminata corta bajo luz natural para favorecer tu ánimo y ritmo circadiano.",
        "imagen": "../../../shared/assets/images/AnimoFeliz.jpg",
        "sintomaAsociado": "Bienestar general",
    },
]


def _buscar_clave_sintoma(nombre_sintoma: Optional[str]) -> Optional[str]:
    if not nombre_sintoma:
        return None
    norm = nombre_sintoma.strip().lower()
    if norm in CATALOGO_MICROHABITOS:
        return norm
    # Coincidencia parcial (ej. "bochornos", "sueño", "estrés", "ánimo")
    if "insomnio" in norm or "sueñ" in norm or "suen" in norm:
        return "insomnio"
    if "sofoco" in norm or "bochorno" in norm or "calor" in norm:
        return "sofocos"
    if "ansied" in norm or "estr" in norm:
        return "ansiedad"
    if "niebla" in norm or "concentr" in norm or "memoria" in norm:
        return "niebla mental"
    if "fatig" in norm or "cansan" in norm:
        return "fatiga"
    if "ánimo" in norm or "animo" in norm or "humor" in norm or "irritab" in norm:
        return "cambios de ánimo"
    return None


def _rotar_habitos_por_fecha(
    habitos: List[Dict[str, Any]],
    fecha: Optional[datetime.date] = None,
    cantidad: int = 2,
) -> List[Dict[str, Any]]:
    """
    Selecciona una ventana determinística de `cantidad` micro-hábitos según la fecha,
    de modo que cada día cambien las sugerencias sin variar dentro del mismo día.
    """
    if len(habitos) <= cantidad:
        return list(habitos)
    fecha_ref = fecha or fecha_hoy_peru()
    total = len(habitos)
    inicio = (fecha_ref.toordinal() * cantidad) % total
    return [habitos[(inicio + i) % total] for i in range(cantidad)]


def seleccionar_microhabitos_contextuales(
    sintomas_hoy: List[str],
    sintomas_recientes: List[str],
    completados_hoy: Optional[set] = None,
    fecha: Optional[datetime.date] = None,
    cantidad: int = 2,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """
    RF-24 + RF-25: Selecciona micro-hábitos rotativos diarios según el síntoma predominante
    registrado hoy (o más frecuente recientemente si hoy aún no hay síntomas) y marca su estado.
    """
    completados = completados_hoy or set()
    fuente = sintomas_hoy if sintomas_hoy else sintomas_recientes
    sintoma_top = None
    habitos_base = MICROHABITOS_DEFAULT

    if fuente:
        conteo = Counter(fuente)
        sintoma_top = conteo.most_common(1)[0][0]
        clave = _buscar_clave_sintoma(sintoma_top)
        if clave:
            habitos_base = CATALOGO_MICROHABITOS[clave]

    seleccion = _rotar_habitos_por_fecha(habitos_base, fecha=fecha, cantidad=cantidad)
    resultado = []
    for h in seleccion:
        copia = dict(h)
        copia["completado"] = h["clave"] in completados
        resultado.append(copia)
    return resultado, sintoma_top


def generar_mensaje_asistente_ia(
    registros_recientes: List[Dict[str, Any]],
    es_premium: bool = True,
) -> Dict[str, Any]:
    """
    RF-26: Interpreta brevemente los registros recientes del Diario y ofrece
    recomendaciones prácticas de bienestar, dejando claro que no reemplaza un
    diagnóstico médico. Solo disponible para usuarias con Plan Premium activo.
    """
    aviso = "Esta orientación es de bienestar general y no reemplaza un diagnóstico ni consulta médica."
    plan_nota = (
        "Próximamente incorporaremos una IA entrenada con recomendaciones aún más personalizadas "
        "para el Plan Premium."
    )

    if not es_premium:
        return {
            "habilitado": False,
            "esPremium": False,
            "mensaje": (
                "Tu asistente de IA está desactivado porque actualmente tienes el Plan Free. "
                "Activa el Plan Premium para recibir sugerencias personalizadas según tu estado, "
                "síntomas y descanso."
            ),
            "aviso": aviso,
            "planNota": (
                "El análisis inteligente de tu diario y las sugerencias de actividades "
                "personalizadas son funciones exclusivas del Plan Premium."
            ),
        }

    if not registros_recientes:
        return {
            "habilitado": True,
            "esPremium": True,
            "mensaje": "Llevar un registro constante te ayuda a identificar patrones en tus síntomas, energía y sueño con el tiempo. Empieza registrando cómo te sientes hoy.",
            "aviso": aviso,
            "planNota": plan_nota,
        }

    energias = [r.get("energia") for r in registros_recientes if r.get("energia")]
    sintomas_todos: List[str] = []
    sintomas_intensos: List[str] = []
    horas_lista: List[float] = []
    despertares_lista: List[int] = []

    for r in registros_recientes:
        for det in r.get("sintomasDetalle") or []:
            nombre = det.get("nombre")
            if nombre:
                sintomas_todos.append(nombre)
                if int(det.get("intensidad", 3)) >= 4:
                    sintomas_intensos.append(nombre)
        if r.get("horasSueno") is not None:
            horas_lista.append(float(r["horasSueno"]))
        if r.get("despertaresNocturnos") is not None:
            despertares_lista.append(int(r["despertaresNocturnos"]))

    partes: List[str] = []
    if sintomas_todos:
        top_sintoma, freq = Counter(sintomas_todos).most_common(1)[0]
        if top_sintoma in sintomas_intensos:
            partes.append(f"En tus últimos registros destaca «{top_sintoma}» con intensidad alta ({freq} veces).")
        else:
            partes.append(f"Tu síntoma más frecuente recientemente ha sido «{top_sintoma}» ({freq} veces).")

    if horas_lista:
        prom_horas = sum(horas_lista) / len(horas_lista)
        prom_desp = (sum(despertares_lista) / len(despertares_lista)) if despertares_lista else 0
        if prom_horas < 6.5 or prom_desp >= 2:
            partes.append(
                f"Tu sueño promedia {prom_horas:.1f} h"
                + (f" con ~{prom_desp:.0f} despertares" if prom_desp >= 1 else "")
                + "; prioriza una rutina nocturna sin pantallas y un ambiente fresco."
            )
        else:
            partes.append(f"Tu descanso promedia {prom_horas:.1f} h, una buena base para sostener tu energía.")

    if energias and energias.count("Difícil") >= max(2, len(energias) // 2 + 1):
        partes.append("Has tenido varios días de energía difícil: programa pausas cortas y considera compartir tu historial con tu especialista.")
    elif not partes:
        partes.append("Tus registros recientes muestran seguimiento constante; continúa anotando síntomas y horas de sueño para afinar tus recomendaciones.")

    return {
        "habilitado": True,
        "esPremium": True,
        "mensaje": " ".join(partes),
        "aviso": aviso,
        "planNota": plan_nota,
    }
