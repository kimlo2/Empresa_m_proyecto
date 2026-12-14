"""
Módulo Predictivo de Machine Learning (scikit-learn) entrenado sobre `bitacora_horometros`.

Provee:
1. Predicción supervisada de ocupación diaria y horas esperadas por máquina
   (`RandomForestClassifier` + `RandomForestRegressor`) con validación temporal
   (`TimeSeriesSplit`).
2. Detección no supervisada de anomalías en lecturas de horómetro (`IsolationForest`).
"""
from __future__ import annotations

import datetime as dt
import threading
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np
from sklearn.ensemble import IsolationForest, RandomForestClassifier, RandomForestRegressor
from sklearn.metrics import f1_score, mean_absolute_error, roc_auc_score
from sklearn.model_selection import TimeSeriesSplit

from app import database


@dataclass
class PrediccionOcupacion:
    id_maquinaria: int
    fecha_objetivo: str
    probabilidad_ocupacion: float
    horas_esperadas: float
    nivel_demanda: str  # 'baja' | 'media' | 'alta'
    origen_modelo: str  # 'random_forest_sklearn' | 'heuristico_cold_start'
    muestras_entrenamiento: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "id_maquinaria": self.id_maquinaria,
            "fecha_objetivo": self.fecha_objetivo,
            "probabilidad_ocupacion": round(self.probabilidad_ocupacion, 4),
            "porcentaje_ocupacion": round(self.probabilidad_ocupacion * 100, 1),
            "horas_esperadas": round(self.horas_esperadas, 2),
            "nivel_demanda": self.nivel_demanda,
            "origen_modelo": self.origen_modelo,
            "muestras_entrenamiento": self.muestras_entrenamiento,
        }


class PredictorOcupacionFlota:
    """Entrena y mantiene en caché el modelo supervisado sobre `bitacora_horometros`."""

    MIN_FILAS_ML = 40

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache_key: Optional[tuple[str, int]] = None
        self._clf: Optional[RandomForestClassifier] = None
        self._reg: Optional[RandomForestRegressor] = None
        self._iforest: Optional[IsolationForest] = None
        self._stats_por_maquina: dict[int, dict[str, Any]] = {}
        self._cat_por_maquina: dict[int, int] = {}
        self._total_muestras: int = 0
        self._metricas_cv: dict[str, Any] = {}

    @staticmethod
    def _parse_date(fecha_iso: str) -> dt.date:
        return dt.date.fromisoformat(fecha_iso[:10])

    @staticmethod
    def _extraer_vector_features(
        id_maquinaria: int,
        id_categoria: int,
        fecha: dt.date,
        tasa_7d: float,
        horas_7d: float,
        tasa_14d: float,
        horas_14d: float,
        tasa_hist: float,
    ) -> list[float]:
        dia_sem = fecha.weekday()
        es_finde = 1.0 if dia_sem >= 5 else 0.0
        es_domingo = 1.0 if dia_sem == 6 else 0.0
        quincena = 1.0 if fecha.day <= 15 else 2.0
        return [
            float(id_maquinaria),
            float(id_categoria),
            float(dia_sem),
            es_finde,
            es_domingo,
            float(fecha.month),
            float(fecha.day),
            quincena,
            float(tasa_7d),
            float(horas_7d),
            float(tasa_14d),
            float(horas_14d),
            float(tasa_hist),
        ]

    def _cargar_y_entrenar_si_necesario(self) -> None:
        conn = database.get_connection()
        db_key = str(database.DB_PATH)
        total_row = conn.execute("SELECT COUNT(*) FROM bitacora_horometros").fetchone()
        total = int(total_row[0]) if total_row else 0

        if self._cache_key == (db_key, total):
            return

        with self._lock:
            if self._cache_key == (db_key, total):
                return

            self._cat_por_maquina = {
                int(r["id_maquinaria"]): int(r["id_categoria"])
                for r in conn.execute(
                    "SELECT id_maquinaria, id_categoria FROM maquinarias"
                ).fetchall()
            }

            if total < self.MIN_FILAS_ML:
                self._clf = None
                self._reg = None
                self._iforest = None
                self._stats_por_maquina = {}
                self._total_muestras = total
                self._metricas_cv = {
                    "entrenado": False,
                    "motivo": "Muestra insuficiente para entrenamiento supervisado",
                    "total_muestras": total,
                }
                self._cache_key = (db_key, total)
                return

            filas = conn.execute(
                """
                SELECT b.id_maquinaria, m.id_categoria, b.fecha,
                       b.horometro_inicial, b.horometro_final,
                       b.horas_trabajadas, b.horas_extras, b.estado_dia
                FROM bitacora_horometros b
                JOIN maquinarias m ON m.id_maquinaria = b.id_maquinaria
                ORDER BY b.fecha ASC, b.id_maquinaria ASC
                """
            ).fetchall()

            # Construcción de features estrictamente causales (solo pasado < fecha actual)
            historial_maq: dict[int, list[tuple[dt.date, int, float]]] = {}
            X_list: list[list[float]] = []
            y_cls_list: list[int] = []
            y_reg_list: list[float] = []
            X_anom_list: list[list[float]] = []

            for r in filas:
                id_m = int(r["id_maquinaria"])
                id_cat = int(r["id_categoria"])
                try:
                    f_actual = self._parse_date(str(r["fecha"]))
                except ValueError:
                    continue

                horas = float(r["horas_trabajadas"] or 0.0)
                ocupada = 1 if (r["estado_dia"] == "operativa" or horas > 0.0) else 0

                hist = historial_maq.setdefault(id_m, [])
                pasados_7 = [x for x in hist if 0 < (f_actual - x[0]).days <= 7]
                pasados_14 = [x for x in hist if 0 < (f_actual - x[0]).days <= 14]
                pasados_all = [x for x in hist if x[0] < f_actual]

                tasa_hist = (
                    sum(x[1] for x in pasados_all) / len(pasados_all)
                    if pasados_all
                    else 0.5
                )
                tasa_7d = (
                    sum(x[1] for x in pasados_7) / len(pasados_7)
                    if pasados_7
                    else tasa_hist
                )
                horas_7d = (
                    sum(x[2] for x in pasados_7) / len(pasados_7)
                    if pasados_7
                    else horas
                )
                tasa_14d = (
                    sum(x[1] for x in pasados_14) / len(pasados_14)
                    if pasados_14
                    else tasa_hist
                )
                horas_14d = (
                    sum(x[2] for x in pasados_14) / len(pasados_14)
                    if pasados_14
                    else horas
                )

                X_list.append(
                    self._extraer_vector_features(
                        id_m,
                        id_cat,
                        f_actual,
                        tasa_7d,
                        horas_7d,
                        tasa_14d,
                        horas_14d,
                        tasa_hist,
                    )
                )
                y_cls_list.append(ocupada)
                y_reg_list.append(horas)
                hist.append((f_actual, ocupada, horas))

                h_ini = r["horometro_inicial"]
                h_fin = r["horometro_final"]
                if h_ini is not None and h_fin is not None:
                    delta_h = float(h_fin) - float(h_ini)
                    extras = float(r["horas_extras"] or 0.0)
                    X_anom_list.append([delta_h, horas, abs(delta_h - horas), extras])

            X = np.array(X_list, dtype=float)
            y_cls = np.array(y_cls_list, dtype=int)
            y_reg = np.array(y_reg_list, dtype=float)

            # Validación temporal TimeSeriesSplit contra línea base (tasa_14d >= 0.5)
            tscv = TimeSeriesSplit(n_splits=4)
            aucs: list[float] = []
            f1s: list[float] = []
            maes: list[float] = []
            base_f1s: list[float] = []
            base_maes: list[float] = []

            for train_idx, test_idx in tscv.split(X):
                if len(np.unique(y_cls[train_idx])) < 2 or len(np.unique(y_cls[test_idx])) < 2:
                    continue
                clf_cv = RandomForestClassifier(
                    n_estimators=100,
                    max_depth=8,
                    min_samples_leaf=4,
                    random_state=42,
                )
                reg_cv = RandomForestRegressor(
                    n_estimators=100,
                    max_depth=8,
                    min_samples_leaf=4,
                    random_state=42,
                )
                clf_cv.fit(X[train_idx], y_cls[train_idx])
                reg_cv.fit(X[train_idx], y_reg[train_idx])

                prob_test = clf_cv.predict_proba(X[test_idx])[:, 1]
                pred_cls = (prob_test >= 0.5).astype(int)
                pred_reg = reg_cv.predict(X[test_idx])

                aucs.append(float(roc_auc_score(y_cls[test_idx], prob_test)))
                f1s.append(float(f1_score(y_cls[test_idx], pred_cls)))
                maes.append(float(mean_absolute_error(y_reg[test_idx], pred_reg)))

                # Línea base: tasa móvil 14 días (índice 10) y horas móvil 14 días (índice 11)
                base_cls = (X[test_idx, 10] >= 0.5).astype(int)
                base_reg = X[test_idx, 11]
                base_f1s.append(float(f1_score(y_cls[test_idx], base_cls)))
                base_maes.append(float(mean_absolute_error(y_reg[test_idx], base_reg)))

            # Entrenamiento final con toda la muestra disponible
            clf_final = RandomForestClassifier(
                n_estimators=120,
                max_depth=8,
                min_samples_leaf=4,
                random_state=42,
            )
            reg_final = RandomForestRegressor(
                n_estimators=120,
                max_depth=8,
                min_samples_leaf=4,
                random_state=42,
            )
            clf_final.fit(X, y_cls)
            reg_final.fit(X, y_reg)

            if len(X_anom_list) >= 30:
                iforest = IsolationForest(
                    n_estimators=100,
                    contamination=0.03,
                    random_state=42,
                )
                iforest.fit(np.array(X_anom_list, dtype=float))
            else:
                iforest = None

            # Resumen estadístico reciente por máquina para inferencia hacia fechas futuras
            stats_maq: dict[int, dict[str, Any]] = {}
            for id_m, hist in historial_maq.items():
                ult_7 = hist[-7:]
                ult_14 = hist[-14:]
                stats_maq[id_m] = {
                    "tasa_hist": sum(x[1] for x in hist) / len(hist),
                    "tasa_7d": sum(x[1] for x in ult_7) / len(ult_7),
                    "horas_7d": sum(x[2] for x in ult_7) / len(ult_7),
                    "tasa_14d": sum(x[1] for x in ult_14) / len(ult_14),
                    "horas_14d": sum(x[2] for x in ult_14) / len(ult_14),
                    "muestras": len(hist),
                }

            self._clf = clf_final
            self._reg = reg_final
            self._iforest = iforest
            self._stats_por_maquina = stats_maq
            self._total_muestras = len(X_list)
            self._metricas_cv = {
                "entrenado": True,
                "algoritmo_ocupacion": "RandomForestClassifier + RandomForestRegressor",
                "algoritmo_anomalias": "IsolationForest" if iforest is not None else "no_disponible",
                "total_muestras": len(X_list),
                "muestras_horometro": len(X_anom_list),
                "validacion": "TimeSeriesSplit(n_splits=4)",
                "roc_auc_promedio": round(float(np.mean(aucs)), 4) if aucs else None,
                "f1_promedio": round(float(np.mean(f1s)), 4) if f1s else None,
                "mae_horas_promedio": round(float(np.mean(maes)), 4) if maes else None,
                "baseline_f1_promedio": round(float(np.mean(base_f1s)), 4) if base_f1s else None,
                "baseline_mae_horas": round(float(np.mean(base_maes)), 4) if base_maes else None,
            }
            self._cache_key = (db_key, total)

    def obtener_metricas_validacion(self) -> dict[str, Any]:
        """Devuelve las métricas empíricas de validación temporal del modelo ML."""
        self._cargar_y_entrenar_si_necesario()
        return dict(self._metricas_cv)

    def predecir(self, id_maquinaria: int, fecha_objetivo: str) -> PrediccionOcupacion:
        """Estima probabilidad de ocupación y horas esperadas de una máquina en una fecha."""
        self._cargar_y_entrenar_si_necesario()
        fecha = self._parse_date(fecha_objetivo)
        id_cat = self._cat_por_maquina.get(id_maquinaria, 1)

        if self._clf is None or self._reg is None:
            # Cold-start cuando la BD temporal no tiene histórico ETL
            prob = 0.25 if fecha.weekday() == 6 else (0.48 if fecha.weekday() == 5 else 0.62)
            horas = round(prob * 6.5, 2)
            nivel = "alta" if prob >= 0.70 else ("media" if prob >= 0.45 else "baja")
            return PrediccionOcupacion(
                id_maquinaria=id_maquinaria,
                fecha_objetivo=fecha.isoformat(),
                probabilidad_ocupacion=prob,
                horas_esperadas=horas,
                nivel_demanda=nivel,
                origen_modelo="heuristico_cold_start",
                muestras_entrenamiento=self._total_muestras,
            )

        # Si la máquina específica no tuvo filas en 2026, promediar su categoría/flota
        if id_maquinaria in self._stats_por_maquina:
            st = self._stats_por_maquina[id_maquinaria]
        else:
            valores = list(self._stats_por_maquina.values())
            st = {
                "tasa_hist": float(np.mean([v["tasa_hist"] for v in valores])),
                "tasa_7d": float(np.mean([v["tasa_7d"] for v in valores])),
                "horas_7d": float(np.mean([v["horas_7d"] for v in valores])),
                "tasa_14d": float(np.mean([v["tasa_14d"] for v in valores])),
                "horas_14d": float(np.mean([v["horas_14d"] for v in valores])),
            }

        vec = np.array(
            [
                self._extraer_vector_features(
                    id_maquinaria,
                    id_cat,
                    fecha,
                    st["tasa_7d"],
                    st["horas_7d"],
                    st["tasa_14d"],
                    st["horas_14d"],
                    st["tasa_hist"],
                )
            ],
            dtype=float,
        )
        prob = float(self._clf.predict_proba(vec)[0, 1])
        horas = max(0.0, float(self._reg.predict(vec)[0]))
        nivel = "alta" if prob >= 0.68 else ("media" if prob >= 0.42 else "baja")

        return PrediccionOcupacion(
            id_maquinaria=id_maquinaria,
            fecha_objetivo=fecha.isoformat(),
            probabilidad_ocupacion=prob,
            horas_esperadas=horas,
            nivel_demanda=nivel,
            origen_modelo="random_forest_sklearn",
            muestras_entrenamiento=self._total_muestras,
        )

    def detectar_anomalia_horometro(
        self,
        horometro_inicial: float,
        horometro_final: float,
        horas_trabajadas: float,
        horas_extras: float = 0.0,
    ) -> dict[str, Any]:
        """Evalúa si una lectura diaria de horómetro es estadísticamente anómala."""
        self._cargar_y_entrenar_si_necesario()
        delta = horometro_final - horometro_inicial
        if delta < 0:
            return {
                "es_anomalia": True,
                "motivo": "El horómetro final es menor que el horómetro inicial.",
                "score": -1.0,
            }
        if delta > 24 or horas_trabajadas > 24:
            return {
                "es_anomalia": True,
                "motivo": "El salto horario supera las 24 horas físicas de un día.",
                "score": -1.0,
            }
        if self._iforest is None:
            es_anom = abs(delta - horas_trabajadas) > 4.0 or delta > 16.0
            return {
                "es_anomalia": es_anom,
                "motivo": "Desviación frente a regla operativa" if es_anom else "Lectura normal",
                "score": -0.5 if es_anom else 0.5,
            }
        vec = np.array([[delta, horas_trabajadas, abs(delta - horas_trabajadas), horas_extras]], dtype=float)
        pred = int(self._iforest.predict(vec)[0])
        score = float(self._iforest.decision_function(vec)[0])
        es_anom = pred == -1
        return {
            "es_anomalia": es_anom,
            "motivo": (
                "Patrón atípico detectado por IsolationForest respecto al histórico 2026"
                if es_anom
                else "Lectura consistente con el comportamiento histórico de la flota"
            ),
            "score": round(score, 4),
        }


predictor_flota = PredictorOcupacionFlota()
