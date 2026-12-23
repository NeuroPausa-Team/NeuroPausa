from abc import ABC, abstractmethod
import datetime
import threading
import time
from typing import Any, Dict, List, Optional


# ===========================================================
# PATRÓN STRATEGY: Evaluación clínica de métricas de salud
# ===========================================================

class EvaluadorSaludStrategy(ABC):
    @abstractmethod
    def evaluar_sueno(self, promedios_diarios: List[float]) -> str:
        pass

    @abstractmethod
    def evaluar_energia(self, dias_registrados: int) -> str:
        pass


class EvaluadorSaludEstandar(EvaluadorSaludStrategy):
    """Estrategia estándar basada en promedios semanales y consistencia."""

    def evaluar_sueno(self, promedios_diarios: List[float]) -> str:
        if not promedios_diarios:
            return "Sin datos"
        promedio = sum(promedios_diarios) / len(promedios_diarios)
        if promedio < 2:
            return "Baja"
        if promedio < 4:
            return "Media"
        return "Alta"

    def evaluar_energia(self, dias_registrados: int) -> str:
        if dias_registrados == 0:
            return "Sin datos"
        return "Estable" if dias_registrados >= 4 else "Variable"


# ===========================================================
# PATRÓN REPOSITORY: Acceso a datos optimizado (1 solo query CTE)
# ===========================================================

