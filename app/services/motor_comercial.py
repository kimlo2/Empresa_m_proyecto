"""
Motor Determinista de Reglas Comerciales para Maquiservicio Pérez S.A.S. (MSPS).

Implementa las herramientas (Tools) consumidas por el Agente Comercial:
1. `listar_catalogo_comercial`: inventario con tarifas reales por aditamento y estado.
2. `consultar_ficha_tecnica`: especificaciones técnicas (MongoDB con respaldo local) + tarifas.
3. `verificar_disponibilidad_y_prediccion`: validación dura de colisiones/averías + pronóstico ML.
4. `calcular_cotizacion`: liquidación exacta en COP (balde, martillo, estándar, transporte e IVA).
5. `agendar_cita_alquiler`: registro transaccional en `citas_comerciales` y `cotizaciones` sin sobre-reserva.
"""
from __future__ import annotations

import datetime as dt
import time
import unicodedata
import uuid
from typing import Any, Optional

from pymongo.errors import PyMongoError

from app import database
from app.catalogo_maquinas import construir_catalogo
from app.documentos.fichas import FichaTecnicaFactory
from app.documentos.store import get_mongo_database
from app.services.predictor_ocupacion import predictor_flota

IVA_PORCENTAJE = 0.19

# Tarifas base de referencia en COP cuando una máquina aún no registra fila propia en `tarifas_aditamentos`
TARIFAS_REFERENCIA_CATEGORIA: dict[str, dict[str, tuple[float, str]]] = {
    "Excavadora": {
        "balde": (160000.0, "hora"),
        "martillo": (220000.0, "hora"),
        "transporte": (1200000.0, "viaje"),
    },
    "Retroexcavadora": {
        "balde": (140000.0, "hora"),
        "martillo": (200000.0, "hora"),
        "transporte": (900000.0, "viaje"),
    },
    "Minicargador": {
        "balde": (125000.0, "hora"),
        "martillo": (175000.0, "hora"),
        "transporte": (700000.0, "viaje"),
    },
    "Volqueta": {
        "estandar": (110000.0, "hora"),
        "transporte": (500000.0, "viaje"),
    },
}

_FICHAS_LOCALES_POR_PLACA = {doc.placa: doc for doc in construir_catalogo()}
_mongo_circuit_until: float = 0.0
_mongo_fichas_cache: tuple[float, dict[str, list[dict[str, str]]]] = (0.0, {})


def _normalizar_texto(texto: str) -> str:
    sin_acentos = "".join(
        c
        for c in unicodedata.normalize("NFD", texto.lower().strip())
        if unicodedata.category(c) != "Mn"
    )
    return " ".join(sin_acentos.split())


def _obtener_fichas_mongo_seguro() -> dict[str, list[dict[str, str]]]:
    """Lee fichas técnicas desde MongoDB con circuit-breaker para no bloquear si Mongo está caído."""
    global _mongo_circuit_until, _mongo_fichas_cache
    ahora = time.monotonic()
    if ahora < _mongo_circuit_until:
        return {}
    cache_ts, cache_data = _mongo_fichas_cache
    if cache_data and (ahora - cache_ts) < 60.0:
        return cache_data

    try:
        coleccion = get_mongo_database()["maquinas"]
        resultado: dict[str, list[dict[str, str]]] = {}
        for raw in coleccion.find({}, {"placa": 1, "ficha": 1}):
            placa = raw.get("placa")
            ficha_doc = raw.get("ficha")
            if placa and isinstance(ficha_doc, dict) and "tipo" in ficha_doc:
                try:
                    ficha = FichaTecnicaFactory.desde_documento(ficha_doc)
                    resultado[str(placa)] = ficha.filas_cuadro_info()
                except ValueError:
                    continue
        _mongo_fichas_cache = (ahora, resultado)
        return resultado
    except (PyMongoError, Exception):
        _mongo_circuit_until = ahora + 60.0
        return {}


def _obtener_cuadro_ficha(placa: str) -> tuple[list[dict[str, str]], str]:
    """Obtiene el cuadro de ficha técnica desde MongoDB o desde el catálogo técnico local."""
    fichas_mongo = _obtener_fichas_mongo_seguro()
    if placa in fichas_mongo and fichas_mongo[placa]:
        return fichas_mongo[placa], "mongodb"
    doc_local = _FICHAS_LOCALES_POR_PLACA.get(placa)
    if doc_local and doc_local.cuadro_info:
        return doc_local.cuadro_info, "catalogo_tecnico_local"
    return [], "sqlite_basico"


def obtener_tarifas_maquina(
    conn: Any,
    id_maquinaria: int,
    nombre_categoria: str,
    costo_por_hora_base: float,
) -> dict[str, dict[str, Any]]:
    """Obtiene el mapa de tarifas vigentes en COP de una máquina (prioriza `tarifas_aditamentos`)."""
    filas = conn.execute(
        """
        SELECT tipo_servicio, tarifa_cop, unidad
        FROM tarifas_aditamentos
        WHERE id_maquinaria = ?
        """,
        (id_maquinaria,),
    ).fetchall()

    tarifas: dict[str, dict[str, Any]] = {}
    for f in filas:
        tarifas[str(f["tipo_servicio"])] = {
            "tarifa_cop": float(f["tarifa_cop"]),
            "unidad": str(f["unidad"]),
            "origen": "tarifas_aditamentos_sqlite",
        }

    # Si no tiene filas en tarifas_aditamentos, usar costo_por_hora o referencia de categoría
    ref_cat = TARIFAS_REFERENCIA_CATEGORIA.get(
        nombre_categoria,
        TARIFAS_REFERENCIA_CATEGORIA["Excavadora"],
    )
    if not tarifas:
        if costo_por_hora_base and costo_por_hora_base > 0:
            tarifas["balde"] = {
                "tarifa_cop": float(costo_por_hora_base),
                "unidad": "hora",
                "origen": "maquinarias_costo_por_hora",
            }
            if "martillo" in ref_cat:
                tarifas["martillo"] = {
                    "tarifa_cop": round(float(costo_por_hora_base) * 1.35, -3),
                    "unidad": "hora",
                    "origen": "referencia_categoria",
                }
        else:
            for srv, (valor, unidad) in ref_cat.items():
                if srv != "transporte":
                    tarifas[srv] = {
                        "tarifa_cop": valor,
                        "unidad": unidad,
                        "origen": "referencia_categoria",
                    }

    if "transporte" not in tarifas and "transporte" in ref_cat:
        valor_tr, unidad_tr = ref_cat["transporte"]
        tarifas["transporte"] = {
            "tarifa_cop": valor_tr,
            "unidad": unidad_tr,
            "origen": "referencia_categoria",
        }

    return tarifas


def _ultimo_estado_bitacora(conn: Any, id_maquinaria: int) -> Optional[dict[str, Any]]:
    fila = conn.execute(
        """
        SELECT fecha, estado_dia, horas_trabajadas, observacion
        FROM bitacora_horometros
        WHERE id_maquinaria = ?
        ORDER BY fecha DESC, id_bitacora DESC
        LIMIT 1
        """,
        (id_maquinaria,),
    ).fetchone()
    if fila is None:
        return None
    return {
        "fecha": fila["fecha"],
        "estado_dia": fila["estado_dia"],
        "horas_trabajadas": float(fila["horas_trabajadas"] or 0),
        "observacion": fila["observacion"],
    }


def listar_catalogo_comercial(
    categoria: Optional[str] = None,
    busqueda: Optional[str] = None,
    solo_disponibles: bool = False,
) -> list[dict[str, Any]]:
    """Tool 1: Lista máquinas con tarifas por aditamento, estado reciente y resumen técnico."""
    conn = database.get_connection()
    sql = """
        SELECT m.id_maquinaria, m.marca, m.modelo, m.placa, m.capacidad,
               m.descripcion, m.costo_por_hora, m.disponible,
               c.nombre_categoria
        FROM maquinarias m
        JOIN categorias c ON c.id_categoria = m.id_categoria
        ORDER BY
            CASE WHEN m.placa LIKE 'MSP-%' THEN 1 ELSE 0 END ASC,
            c.nombre_categoria ASC,
            m.marca ASC,
            m.modelo ASC
    """
    filas = conn.execute(sql).fetchall()

    cat_norm = _normalizar_texto(categoria) if categoria else None
    busq_norm = _normalizar_texto(busqueda) if busqueda else None

    resultados: list[dict[str, Any]] = []
    for r in filas:
        nombre_cat = str(r["nombre_categoria"])
        if cat_norm and cat_norm not in _normalizar_texto(nombre_cat):
            continue

        marca = str(r["marca"] or "")
        modelo = str(r["modelo"] or "")
        nombre_completo = f"{marca} {modelo}".strip()
        placa = str(r["placa"] or "")
        descripcion = str(r["descripcion"] or "")

        if busq_norm:
            bolsa = _normalizar_texto(
                f"{nombre_completo} {nombre_cat} {placa} {descripcion} {r['capacidad'] or ''}"
            )
            tokens = [t for t in busq_norm.split() if len(t) > 1]
            if not all(t in bolsa for t in tokens):
                continue

        id_maq = int(r["id_maquinaria"])
        ult_bitacora = _ultimo_estado_bitacora(conn, id_maq)
        bloqueada_taller = bool(
            ult_bitacora and ult_bitacora["estado_dia"] in ("varada", "reparacion")
        )
        disponible_real = bool(r["disponible"]) and not bloqueada_taller
        if solo_disponibles and not disponible_real:
            continue

        tarifas = obtener_tarifas_maquina(
            conn,
            id_maq,
            nombre_cat,
            float(r["costo_por_hora"] or 0.0),
        )
        cuadro_ficha, origen_ficha = _obtener_cuadro_ficha(placa)

        resultados.append(
            {
                "id_maquinaria": id_maq,
                "marca": marca,
                "modelo": modelo,
                "nombre_completo": nombre_completo,
                "placa": placa,
                "categoria": nombre_cat,
                "capacidad": r["capacidad"] or "N/D",
                "descripcion": descripcion,
                "disponible": disponible_real,
                "estado_operativo_reciente": (
                    ult_bitacora["estado_dia"] if ult_bitacora else "disponible_catalogo"
                ),
                "tarifas": tarifas,
                "ficha_tecnica": cuadro_ficha,
                "origen_ficha": origen_ficha,
            }
        )

    return resultados


def resolver_maquina(identificador: int | str) -> Optional[dict[str, Any]]:
    """Busca una máquina por `id_maquinaria`, placa o coincidencia parcial de marca/modelo."""
    catalogo = listar_catalogo_comercial()
    if isinstance(identificador, int) or (
        isinstance(identificador, str) and identificador.strip().isdigit()
    ):
        id_buscado = int(str(identificador).strip())
        for m in catalogo:
            if m["id_maquinaria"] == id_buscado:
                return m

    texto = _normalizar_texto(str(identificador))
    if not texto:
        return None

    # 1. Coincidencia exacta de placa o nombre completo
    for m in catalogo:
        if texto == _normalizar_texto(m["placa"]) or texto == _normalizar_texto(m["nombre_completo"]):
            return m

    # 2. Subcadena directa en nombre completo o placa
    for m in catalogo:
        if texto in _normalizar_texto(m["nombre_completo"]) or texto in _normalizar_texto(m["placa"]):
            return m

    # 3. Mayor solapamiento de tokens (ej. "komatsu 60" -> "Komatsu PC60", "jd 310" -> "John Deere 310SL")
    alias = (
        texto.replace("john deere", "jd")
        .replace("caterpillar", "cat")
        .replace("pc 60", "pc60")
        .replace("pc 130", "pc130")
    )
    tokens = [t for t in alias.split() if len(t) >= 2]
    mejor: Optional[dict[str, Any]] = None
    mejor_score = 0
    for m in catalogo:
        bolsa = _normalizar_texto(f"{m['nombre_completo']} {m['placa']} {m['categoria']}")
        bolsa_alias = (
            bolsa.replace("john deere", "jd")
            .replace("caterpillar", "cat")
            .replace("pc 60", "pc60")
            .replace("pc 130", "pc130")
        )
        score = sum(2 if t in bolsa_alias.split() else (1 if t in bolsa_alias else 0) for t in tokens)
        if score > mejor_score:
            mejor_score = score
            mejor = m

    return mejor if mejor_score >= 2 else None


def consultar_ficha_tecnica(identificador_maquina: int | str) -> dict[str, Any]:
    """Tool 2: Devuelve la ficha técnica detallada y el tarifario de una máquina específica."""
    maquina = resolver_maquina(identificador_maquina)
    if maquina is None:
        raise LookupError(f"No se encontró ninguna máquina coincidente con '{identificador_maquina}'.")
    return maquina


def _validar_rango_fechas(fecha_inicio: str, fecha_fin: Optional[str] = None) -> tuple[dt.date, dt.date]:
    f_ini = dt.date.fromisoformat(fecha_inicio[:10])
    f_fin = dt.date.fromisoformat(fecha_fin[:10]) if fecha_fin else f_ini
    if f_fin < f_ini:
        raise ValueError("La fecha de fin no puede ser anterior a la fecha de inicio.")
    return f_ini, f_fin


def verificar_disponibilidad_y_prediccion(
    id_maquinaria: int,
    fecha_inicio: str,
    fecha_fin: Optional[str] = None,
) -> dict[str, Any]:
    """
    Tool 3: Verifica reglas deterministas (averías, alquileres activos, citas agendadas)
    y ejecuta el modelo predictivo de ocupación ML (`RandomForest`) sugiriendo alternativas.
    """
    f_ini, f_fin = _validar_rango_fechas(fecha_inicio, fecha_fin)
    maquina = resolver_maquina(id_maquinaria)
    if maquina is None:
        raise LookupError(f"Máquina ID {id_maquinaria} no encontrada.")

    conn = database.get_connection()
    motivos_bloqueo: list[str] = []

    if not maquina["disponible"]:
        motivos_bloqueo.append(
            f"El equipo figura no disponible o en estado '{maquina['estado_operativo_reciente']}'."
        )

    # 1. Revisar bitácora operativa en las fechas solicitadas por estados críticos
    novedades = conn.execute(
        """
        SELECT fecha, estado_dia, observacion
        FROM bitacora_horometros
        WHERE id_maquinaria = ?
          AND fecha BETWEEN ? AND ?
          AND estado_dia IN ('varada', 'reparacion')
        """,
        (id_maquinaria, f_ini.isoformat(), f_fin.isoformat()),
    ).fetchall()
    for nov in novedades:
        motivos_bloqueo.append(
            f"Novedad mecánica registrada el {nov['fecha']} ({nov['estado_dia']})."
        )

    # 2. Revisar traslape con tabla `alquileres`
    alquileres_cruce = conn.execute(
        """
        SELECT id_alquiler, fecha_inicio, COALESCE(fecha_fin, fecha_inicio) AS fecha_fin
        FROM alquileres
        WHERE id_maquinaria = ?
          AND estado_ocupacion = 'ocupada'
          AND estado_aprobacion != 'rechazado'
          AND date(fecha_inicio) <= date(?)
          AND date(COALESCE(fecha_fin, fecha_inicio)) >= date(?)
        """,
        (id_maquinaria, f_fin.isoformat(), f_ini.isoformat()),
    ).fetchall()
    for alq in alquileres_cruce:
        motivos_bloqueo.append(
            f"Reserva activa #{alq['id_alquiler']} entre {alq['fecha_inicio'][:10]} y {alq['fecha_fin'][:10]}."
        )

    # 3. Revisar traslape con `citas_comerciales`
    citas_cruce = conn.execute(
        """
        SELECT folio, fecha_inicio, fecha_fin
        FROM citas_comerciales
        WHERE id_maquinaria = ?
          AND estado != 'cancelada'
          AND date(fecha_inicio) <= date(?)
          AND date(fecha_fin) >= date(?)
        """,
        (id_maquinaria, f_fin.isoformat(), f_ini.isoformat()),
    ).fetchall()
    for cita in citas_cruce:
        motivos_bloqueo.append(
            f"Cita agendada ({cita['folio']}) del {cita['fecha_inicio']} al {cita['fecha_fin']}."
        )

    disponible_fechas = len(motivos_bloqueo) == 0

    # 4. Predicción ML de ocupación para la fecha de inicio (y promedio del rango hasta 7 días)
    dias_rango = min((f_fin - f_ini).days + 1, 7)
    preds = [
        predictor_flota.predecir(id_maquinaria, (f_ini + dt.timedelta(days=d)).isoformat())
        for d in range(dias_rango)
    ]
    prob_media = sum(p.probabilidad_ocupacion for p in preds) / len(preds)
    horas_esp_media = sum(p.horas_esperadas for p in preds) / len(preds)
    nivel_demanda = "alta" if prob_media >= 0.68 else ("media" if prob_media >= 0.42 else "baja")

    # 5. Sugerir alternativas de la misma categoría si no está disponible o si la demanda proyectada es alta
    alternativas: list[dict[str, Any]] = []
    if not disponible_fechas or nivel_demanda == "alta":
        candidatas = listar_catalogo_comercial(
            categoria=maquina["categoria"], solo_disponibles=True
        )
        for cand in candidatas:
            if cand["id_maquinaria"] == id_maquinaria:
                continue
            cruce_cand = conn.execute(
                """
                SELECT 1 FROM citas_comerciales
                WHERE id_maquinaria = ? AND estado != 'cancelada'
                  AND date(fecha_inicio) <= date(?) AND date(fecha_fin) >= date(?)
                LIMIT 1
                """,
                (cand["id_maquinaria"], f_fin.isoformat(), f_ini.isoformat()),
            ).fetchone()
            if cruce_cand:
                continue
            pred_cand = predictor_flota.predecir(cand["id_maquinaria"], f_ini.isoformat())
            alternativas.append(
                {
                    "id_maquinaria": cand["id_maquinaria"],
                    "nombre_completo": cand["nombre_completo"],
                    "placa": cand["placa"],
                    "probabilidad_ocupacion": round(pred_cand.probabilidad_ocupacion, 3),
                    "nivel_demanda": pred_cand.nivel_demanda,
                    "tarifa_balde_cop": cand["tarifas"].get("balde", cand["tarifas"].get("estandar", {})).get("tarifa_cop"),
                }
            )
        alternativas.sort(key=lambda x: x["probabilidad_ocupacion"])
        alternativas = alternativas[:3]

    return {
        "id_maquinaria": id_maquinaria,
        "nombre_maquina": maquina["nombre_completo"],
        "placa": maquina["placa"],
        "categoria": maquina["categoria"],
        "fecha_inicio": f_ini.isoformat(),
        "fecha_fin": f_fin.isoformat(),
        "dias_solicitados": (f_fin - f_ini).days + 1,
        "disponible": disponible_fechas,
        "motivos_bloqueo": motivos_bloqueo,
        "prediccion_ml": {
            "probabilidad_ocupacion": round(prob_media, 4),
            "porcentaje_ocupacion": round(prob_media * 100, 1),
            "horas_diarias_esperadas": round(horas_esp_media, 2),
            "nivel_demanda": nivel_demanda,
            "origen_modelo": preds[0].origen_modelo,
            "muestras_entrenamiento": preds[0].muestras_entrenamiento,
        },
        "alternativas_sugeridas": alternativas,
    }


def calcular_cotizacion(
    id_maquinaria: int,
    horas: float,
    aditamento: str = "balde",
    incluye_transporte: bool = True,
) -> dict[str, Any]:
    """Tool 4: Calcula una cotización determinista exacta en COP con desglose de IVA y transporte."""
    if horas <= 0:
        raise ValueError("La cantidad de horas a cotizar debe ser mayor a 0.")

    maquina = resolver_maquina(id_maquinaria)
    if maquina is None:
        raise LookupError(f"Máquina ID {id_maquinaria} no encontrada.")

    adit_norm = _normalizar_texto(aditamento)
    if "martillo" in adit_norm:
        tipo_srv = "martillo"
    elif "estandar" in adit_norm:
        tipo_srv = "estandar"
    else:
        tipo_srv = "balde"

    tarifas = maquina["tarifas"]
    if tipo_srv not in tarifas:
        # Fallback ordenado si p. ej. una Volqueta solo tiene 'estandar'
        tipo_srv = "estandar" if "estandar" in tarifas else next(
            (k for k in tarifas if k != "transporte"), "balde"
        )

    tarifa_hora = float(tarifas[tipo_srv]["tarifa_cop"])
    costo_transporte = (
        float(tarifas["transporte"]["tarifa_cop"])
        if incluye_transporte and "transporte" in tarifas
        else 0.0
    )

    subtotal_horas = round(tarifa_hora * float(horas), 2)
    subtotal = round(subtotal_horas + costo_transporte, 2)
    iva = round(subtotal * IVA_PORCENTAJE, 2)
    total = round(subtotal + iva, 2)

    return {
        "id_maquinaria": maquina["id_maquinaria"],
        "nombre_maquina": maquina["nombre_completo"],
        "placa": maquina["placa"],
        "categoria": maquina["categoria"],
        "aditamento": tipo_srv,
        "horas": round(float(horas), 2),
        "tarifa_hora_cop": tarifa_hora,
        "subtotal_horas_cop": subtotal_horas,
        "incluye_transporte": bool(incluye_transporte),
        "costo_transporte_cop": costo_transporte,
        "subtotal_cop": subtotal,
        "iva_cop": iva,
        "total_cop": total,
        "moneda": "COP",
    }


def agendar_cita_alquiler(
    id_maquinaria: int,
    nombre_cliente: str,
    email_cliente: str,
    telefono_cliente: str,
    fecha_inicio: str,
    fecha_fin: Optional[str] = None,
    horas_estimadas: float = 8.0,
    aditamento: str = "balde",
    incluye_transporte: bool = True,
    ubicacion_obra: str = "Bogotá",
    notas: str = "",
) -> dict[str, Any]:
    """
    Tool 5: Registra una cita comercial bloqueando las fechas contra sobre-reserva
    y creando trazabilidad simultánea en `cotizaciones` y `citas_comerciales`.
    """
    verificacion = verificar_disponibilidad_y_prediccion(
        id_maquinaria=id_maquinaria,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
    )
    if not verificacion["disponible"]:
        detalle = " ".join(verificacion["motivos_bloqueo"])
        raise ValueError(
            f"No es posible agendar {verificacion['nombre_maquina']} en esas fechas: {detalle}"
        )

    cot = calcular_cotizacion(
        id_maquinaria=id_maquinaria,
        horas=horas_estimadas,
        aditamento=aditamento,
        incluye_transporte=incluye_transporte,
    )

    folio = f"CITA-{verificacion['fecha_inicio'].replace('-', '')}-{uuid.uuid4().hex[:6].upper()}"
    resumen_mensaje = (
        f"[{folio}] Agendada vía Agente Comercial IA | "
        f"Fechas: {verificacion['fecha_inicio']} a {verificacion['fecha_fin']} | "
        f"Servicio: {cot['aditamento']} ({cot['horas']} h) | "
        f"Transporte: {'Sí' if cot['incluye_transporte'] else 'No'} | "
        f"Obra: {ubicacion_obra} | Total est. IVA incl.: ${cot['total_cop']:,.0f} COP"
    )
    if notas.strip():
        resumen_mensaje += f" | Notas: {notas.strip()}"

    with database.transaccion() as db:
        # Doble chequeo dentro de la transacción para evitar condiciones de carrera
        colision = db.execute(
            """
            SELECT folio FROM citas_comerciales
            WHERE id_maquinaria = ?
              AND estado != 'cancelada'
              AND date(fecha_inicio) <= date(?)
              AND date(fecha_fin) >= date(?)
            LIMIT 1
            """,
            (id_maquinaria, verificacion["fecha_fin"], verificacion["fecha_inicio"]),
        ).fetchone()
        if colision:
            raise ValueError(
                f"Las fechas seleccionadas acaban de ser reservadas ({colision['folio']})."
            )

        cur_cot = db.execute(
            """
            INSERT INTO cotizaciones (id_maquinaria, nombre, email, telefono, mensaje)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                id_maquinaria,
                nombre_cliente.strip(),
                email_cliente.strip(),
                telefono_cliente.strip(),
                resumen_mensaje,
            ),
        )
        id_cotizacion = int(cur_cot.lastrowid)

        cur_cita = db.execute(
            """
            INSERT INTO citas_comerciales (
                folio, id_maquinaria, nombre_cliente, email_cliente, telefono_cliente,
                ubicacion_obra, fecha_inicio, fecha_fin, horas_estimadas, aditamento,
                incluye_transporte, subtotal_cop, iva_cop, total_cop, estado, notas, id_cotizacion
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmada', ?, ?)
            """,
            (
                folio,
                id_maquinaria,
                nombre_cliente.strip(),
                email_cliente.strip(),
                telefono_cliente.strip(),
                ubicacion_obra.strip() or "Bogotá",
                verificacion["fecha_inicio"],
                verificacion["fecha_fin"],
                cot["horas"],
                cot["aditamento"],
                1 if cot["incluye_transporte"] else 0,
                cot["subtotal_cop"],
                cot["iva_cop"],
                cot["total_cop"],
                notas.strip(),
                id_cotizacion,
            ),
        )
        id_cita = int(cur_cita.lastrowid)

    return {
        "id_cita": id_cita,
        "id_cotizacion": id_cotizacion,
        "folio": folio,
        "estado": "confirmada",
        "nombre_cliente": nombre_cliente.strip(),
        "email_cliente": email_cliente.strip(),
        "telefono_cliente": telefono_cliente.strip(),
        "ubicacion_obra": ubicacion_obra.strip() or "Bogotá",
        "fecha_inicio": verificacion["fecha_inicio"],
        "fecha_fin": verificacion["fecha_fin"],
        "cotizacion": cot,
        "prediccion_ml": verificacion["prediccion_ml"],
    }
