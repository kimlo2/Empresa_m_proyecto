"""
Orquestador Conversacional del Agente Comercial (Front-Office / Clientes).

Soporta arquitectura híbrida:
- `llm_tool_calling`: Si `OPENAI_API_KEY` está configurada, utiliza Function Calling real
  sobre el modelo configurado (`OPENAI_MODEL`, por defecto `gpt-4o-mini`) vía `httpx`.
- `determinista_nlp`: Orquestador local en español con extracción de entidades, memoria de
  contexto e invocación directa de las 5 herramientas de `motor_comercial`, garantizando
  disponibilidad 24/7 sin depender de llaves externas y cero alucinación de tarifas.

Registra automáticamente cada interacción en `telemetria_agente` para observabilidad.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from typing import Any, Optional

import httpx

from app import database
from app.services import motor_comercial
from app.services.motor_comercial import _normalizar_texto


def _fmt_cop(valor: float) -> str:
    return "$" + f"{int(round(valor)):,}".replace(",", ".") + " COP"


def _registrar_telemetria(
    sesion_chat: str,
    mensaje_usuario: str,
    tools_invocadas: list[str],
    modo_motor: str,
    latencia_ms: float,
    exito: bool = True,
) -> None:
    try:
        with database.transaccion() as db:
            db.execute(
                """
                INSERT INTO telemetria_agente (
                    canal, sesion_chat, mensaje_usuario, tools_invocadas,
                    modo_motor, latencia_ms, exito
                )
                VALUES ('comercial', ?, ?, ?, ?, ?, ?)
                """,
                (
                    sesion_chat[:80] or "anonimo",
                    mensaje_usuario[:1000],
                    json.dumps(tools_invocadas, ensure_ascii=False),
                    modo_motor,
                    round(max(0.0, latencia_ms), 2),
                    1 if exito else 0,
                ),
            )
    except Exception:
        # La telemetría nunca debe interrumpir la atención comercial al cliente
        pass


def _extraer_fechas_mensaje(texto_norm: str, hoy: Optional[dt.date] = None) -> tuple[Optional[str], Optional[str]]:
    base = hoy or dt.date.today()

    # Formato ISO YYYY-MM-DD
    fechas_iso = re.findall(r"\b(202\d-\d{2}-\d{2})\b", texto_norm)
    if fechas_iso:
        validas: list[str] = []
        for f in fechas_iso[:2]:
            try:
                dt.date.fromisoformat(f)
                validas.append(f)
            except ValueError:
                continue
        if len(validas) == 2:
            return min(validas), max(validas)
        if len(validas) == 1:
            return validas[0], validas[0]

    # Formato DD/MM/YYYY
    fechas_lat = re.findall(r"\b(\d{1,2})/(\d{1,2})/(202\d)\b", texto_norm)
    if fechas_lat:
        validas_lat: list[str] = []
        for d_s, m_s, y_s in fechas_lat[:2]:
            try:
                f_obj = dt.date(int(y_s), int(m_s), int(d_s))
                validas_lat.append(f_obj.isoformat())
            except ValueError:
                continue
        if len(validas_lat) == 2:
            return min(validas_lat), max(validas_lat)
        if len(validas_lat) == 1:
            return validas_lat[0], validas_lat[0]

    if "pasado manana" in texto_norm:
        f = (base + dt.timedelta(days=2)).isoformat()
        return f, f
    if "manana" in texto_norm:
        f = (base + dt.timedelta(days=1)).isoformat()
        return f, f
    if "proxima semana" in texto_norm or "siguiente semana" in texto_norm:
        f_ini = base + dt.timedelta(days=7)
        f_fin = f_ini + dt.timedelta(days=2)
        return f_ini.isoformat(), f_fin.isoformat()
    if "hoy" in texto_norm:
        f = base.isoformat()
        return f, f

    return None, None


def _extraer_horas(texto_norm: str) -> Optional[float]:
    m_horas = re.search(r"\b(\d+(?:[.,]\d+)?)\s*(?:horas?|hrs?|h)\b", texto_norm)
    if m_horas:
        val = float(m_horas.group(1).replace(",", "."))
        if 1 <= val <= 720:
            return val
    m_dias = re.search(r"\b(\d+)\s*dias?\b", texto_norm)
    if m_dias:
        dias = int(m_dias.group(1))
        if 1 <= dias <= 90:
            return float(dias * 8)
    return None


def _extraer_categoria(texto_norm: str) -> Optional[str]:
    if "retroexcavadora" in texto_norm or "retro" in texto_norm or "pajarita" in texto_norm:
        return "Retroexcavadora"
    if "minicargador" in texto_norm or "bobcat" in texto_norm:
        return "Minicargador"
    if "volqueta" in texto_norm:
        return "Volqueta"
    if "excavadora" in texto_norm or "oruga" in texto_norm:
        return "Excavadora"
    return None


def _detectar_maquina_en_texto(texto_norm: str) -> Optional[dict[str, Any]]:
    catalogo = motor_comercial.listar_catalogo_comercial()
    mejor: Optional[dict[str, Any]] = None
    mejor_puntaje = 0

    texto_alias = (
        texto_norm.replace("john deere", "jd")
        .replace("caterpillar", "cat")
        .replace("link belt", "link-belt")
        .replace("pc 60", "pc60")
        .replace("pc 130", "pc130")
        .replace("sk 140", "sk140")
        .replace("sk 28", "sk28")
    )

    for maq in catalogo:
        placa_n = _normalizar_texto(maq["placa"])
        if placa_n and len(placa_n) >= 5 and placa_n in texto_norm:
            return maq

        marca_n = _normalizar_texto(maq["marca"]).replace("john deere", "jd").replace("caterpillar", "cat")
        modelo_n = _normalizar_texto(maq["modelo"]).replace(" ", "")
        modelo_tokens = [t for t in _normalizar_texto(maq["modelo"]).split() if len(t) >= 2]

        puntaje = 0
        if marca_n and marca_n in texto_alias:
            puntaje += 2
        if modelo_n and len(modelo_n) >= 3 and modelo_n in texto_alias.replace(" ", ""):
            puntaje += 4
        for tk in modelo_tokens:
            if re.search(rf"\b{re.escape(tk)}\b", texto_alias):
                puntaje += 3

        if puntaje > mejor_puntaje:
            mejor_puntaje = puntaje
            mejor = maq

    return mejor if mejor_puntaje >= 3 else None


TOOLS_OPENAI_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "listar_catalogo_comercial",
            "description": "Lista las máquinas de Maquiservicio Pérez con tarifas COP por hora (balde/martillo) y transporte.",
            "parameters": {
                "type": "object",
                "properties": {
                    "categoria": {"type": "string", "description": "Excavadora, Retroexcavadora, Minicargador o Volqueta"},
                    "busqueda": {"type": "string", "description": "Filtro opcional de marca, modelo o aplicación"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "consultar_ficha_tecnica",
            "description": "Obtiene motor, potencia, peso operativo, capacidad de cuchara, profundidad y tarifas de una máquina.",
            "parameters": {
                "type": "object",
                "properties": {
                    "identificador_maquina": {"type": "string", "description": "ID numérico, placa o nombre de la máquina"},
                },
                "required": ["identificador_maquina"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "verificar_disponibilidad_y_prediccion",
            "description": "Verifica disponibilidad determinista sin colisiones y predice probabilidad de ocupación con Machine Learning.",
            "parameters": {
                "type": "object",
                "properties": {
                    "id_maquinaria": {"type": "integer"},
                    "fecha_inicio": {"type": "string", "description": "Fecha inicio YYYY-MM-DD"},
                    "fecha_fin": {"type": "string", "description": "Fecha fin YYYY-MM-DD"},
                },
                "required": ["id_maquinaria", "fecha_inicio"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calcular_cotizacion",
            "description": "Calcula cotización exacta en COP según horas, aditamento (balde o martillo) y transporte.",
            "parameters": {
                "type": "object",
                "properties": {
                    "id_maquinaria": {"type": "integer"},
                    "horas": {"type": "number"},
                    "aditamento": {"type": "string", "enum": ["balde", "martillo", "estandar"]},
                    "incluye_transporte": {"type": "boolean"},
                },
                "required": ["id_maquinaria", "horas"],
            },
        },
    },
]


def _intentar_llm_openai(
    mensaje: str,
    historial: list[dict[str, str]],
    maquina_ctx: Optional[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        return None

    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    hoy_iso = dt.date.today().isoformat()

    ctx_maq_txt = (
        f"Máquina activa en pantalla: ID {maquina_ctx['id_maquinaria']} ({maquina_ctx['nombre_completo']}, placa {maquina_ctx['placa']})."
        if maquina_ctx
        else "Sin máquina preseleccionada aún."
    )

    system_prompt = (
        "Eres el Agente Comercial IA oficial de Maquiservicio Pérez S.A.S. (Bogotá). "
        "Atiendes a contratistas de obra civil con tono profesional, conciso y claro en español. "
        f"Fecha actual: {hoy_iso}. {ctx_maq_txt} "
        "REGLAS ESTRICTAS: "
        "1) NUNCA inventes tarifas, disponibilidad ni especificaciones técnicas; usa SIEMPRE las tools disponibles. "
        "2) Cuando el cliente quiera agendar o reservar, verifica disponibilidad y cotiza para mostrarle el formulario de confirmación de cita. "
        "3) Nunca expongas información interna de empleados o nómina (Ley 1581 de 2012)."
    )

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for h in historial[-6:]:
        rol = h.get("role")
        contenido = h.get("content", "")
        if rol in ("user", "assistant") and contenido:
            messages.append({"role": rol, "content": contenido[:800]})
    messages.append({"role": "user", "content": mensaje})

    tools_invocadas: list[str] = []
    tarjetas: dict[str, Any] = {}
    maquina_activa = maquina_ctx

    try:
        with httpx.Client(timeout=8.5) as client:
            for _ in range(3):
                resp = client.post(
                    f"{base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": model,
                        "messages": messages,
                        "tools": TOOLS_OPENAI_SCHEMA,
                        "tool_choice": "auto",
                        "temperature": 0.2,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                choice_msg = data["choices"][0]["message"]
                tool_calls = choice_msg.get("tool_calls") or []

                if not tool_calls:
                    respuesta_texto = choice_msg.get("content") or ""
                    return {
                        "respuesta": respuesta_texto,
                        "modo_motor": "llm_tool_calling",
                        "tools_invocadas": tools_invocadas,
                        "tarjetas": tarjetas,
                        "maquina_activa": (
                            {
                                "id_maquinaria": maquina_activa["id_maquinaria"],
                                "nombre_completo": maquina_activa["nombre_completo"],
                                "placa": maquina_activa["placa"],
                            }
                            if maquina_activa
                            else None
                        ),
                    }

                messages.append(choice_msg)
                for tc in tool_calls:
                    fn_name = tc["function"]["name"]
                    fn_args = json.loads(tc["function"].get("arguments") or "{}")
                    tools_invocadas.append(fn_name)

                    try:
                        if fn_name == "listar_catalogo_comercial":
                            res_tool = motor_comercial.listar_catalogo_comercial(
                                categoria=fn_args.get("categoria"),
                                busqueda=fn_args.get("busqueda"),
                                solo_disponibles=True,
                            )[:6]
                            tarjetas["catalogo"] = res_tool
                        elif fn_name == "consultar_ficha_tecnica":
                            res_tool = motor_comercial.consultar_ficha_tecnica(
                                fn_args["identificador_maquina"]
                            )
                            maquina_activa = res_tool
                            tarjetas["ficha_tecnica"] = res_tool
                        elif fn_name == "verificar_disponibilidad_y_prediccion":
                            res_tool = motor_comercial.verificar_disponibilidad_y_prediccion(
                                id_maquinaria=int(fn_args["id_maquinaria"]),
                                fecha_inicio=fn_args["fecha_inicio"],
                                fecha_fin=fn_args.get("fecha_fin"),
                            )
                            tarjetas["disponibilidad"] = res_tool
                        elif fn_name == "calcular_cotizacion":
                            res_tool = motor_comercial.calcular_cotizacion(
                                id_maquinaria=int(fn_args["id_maquinaria"]),
                                horas=float(fn_args["horas"]),
                                aditamento=fn_args.get("aditamento", "balde"),
                                incluye_transporte=bool(fn_args.get("incluye_transporte", True)),
                            )
                            tarjetas["cotizacion"] = res_tool
                        else:
                            res_tool = {"error": f"Tool desconocida: {fn_name}"}
                    except Exception as err:
                        res_tool = {"error": str(err)}

                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "name": fn_name,
                            "content": json.dumps(res_tool, ensure_ascii=False),
                        }
                    )
    except Exception:
        return None

    return None


def _responder_determinista_nlp(
    mensaje: str,
    maquina_ctx: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """Orquestador conversacional determinista con Tool Calling sobre SQLite + scikit-learn."""
    texto_norm = _normalizar_texto(mensaje)
    tools_invocadas: list[str] = []
    tarjetas: dict[str, Any] = {}

    # 1. Resolver máquina mencionada en el mensaje o mantener la del contexto actual
    maquina = _detectar_maquina_en_texto(texto_norm) or maquina_ctx

    # Detectar parámetros de servicio
    aditamento = "martillo" if any(k in texto_norm for k in ("martillo", "demolicion", "romper", "roca")) else "balde"
    incluye_transporte = not any(
        k in texto_norm for k in ("sin transporte", "no transporte", "sin cama baja", "no incluye transporte")
    )
    horas = _extraer_horas(texto_norm)
    f_ini, f_fin = _extraer_fechas_mensaje(texto_norm)
    categoria = _extraer_categoria(texto_norm)

    quiere_agendar = any(
        k in texto_norm for k in ("agendar", "agenda", "cita", "reservar", "reserva", "separar", "apartar")
    )
    quiere_cotizar = any(
        k in texto_norm
        for k in ("cotiza", "cotizacion", "precio", "cuanto cuesta", "cuanto vale", "tarifa", "valor", "costo")
    ) or (horas is not None and maquina is not None)
    quiere_ficha = any(
        k in texto_norm
        for k in ("ficha", "motor", "potencia", "peso", "profundidad", "cuchara", "especificaciones", "capacidad")
    )
    quiere_disp = any(
        k in texto_norm
        for k in ("disponible", "disponibilidad", "libre", "ocupad", "demanda", "pronostico", "prediccion")
    ) or (f_ini is not None and maquina is not None)
    quiere_catalogo = any(
        k in texto_norm
        for k in ("catalogo", "maquinas", "equipos", "cuales tienen", "mostrar", "listar", "busco", "necesito", "recomienda")
    )

    # Caso especial: recomendación por tipo de obra urbana / espacios reducidos
    if maquina is None and any(k in texto_norm for k in ("zanja", "espacio reducido", "urbana", "pequena", "mini")):
        tools_invocadas.append("listar_catalogo_comercial")
        todas = motor_comercial.listar_catalogo_comercial(categoria="Excavadora", solo_disponibles=True)
        minis = [
            m for m in todas
            if any(k in _normalizar_texto(m["nombre_completo"] + " " + m["descripcion"]) for k in ("pc60", "sk28", "75", "mini", "reducido"))
        ][:4] or todas[:4]
        tarjetas["catalogo"] = minis
        lineas = [
            "Para **zanjas, obras urbanas o espacios reducidos**, te recomiendo estas excavadoras compactas disponibles en Bogotá:"
        ]
        for m in minis:
            t_balde = m["tarifas"].get("balde", {}).get("tarifa_cop", 0)
            t_mart = m["tarifas"].get("martillo", {}).get("tarifa_cop", 0)
            lineas.append(
                f"• **{m['nombre_completo']}** (`{m['placa']}`) — Balde: {_fmt_cop(t_balde)}/h | Martillo: {_fmt_cop(t_mart)}/h"
            )
        lineas.append("Selecciona cualquiera o dime cuántas horas y para qué fecha deseas cotizar y agendar tu cita.")
        return {
            "respuesta": "\n".join(lineas),
            "modo_motor": "determinista_nlp",
            "tools_invocadas": tools_invocadas,
            "tarjetas": tarjetas,
            "maquina_activa": minis[0] if minis else None,
            "abrir_formulario_cita": False,
        }

    # Si no hay máquina seleccionada y pide catálogo o menciona categoría
    if maquina is None and (quiere_catalogo or categoria is not None):
        tools_invocadas.append("listar_catalogo_comercial")
        lista = motor_comercial.listar_catalogo_comercial(categoria=categoria, solo_disponibles=True)
        muestra = lista[:6]
        tarjetas["catalogo"] = muestra
        encabezado = (
            f"Encontré **{len(lista)} equipos disponibles** en la categoría **{categoria}**:"
            if categoria
            else f"Contamos con **{len(lista)} máquinas disponibles** en nuestra flota:"
        )
        lineas = [encabezado]
        for m in muestra:
            t_base = m["tarifas"].get("balde") or m["tarifas"].get("estandar") or {}
            precio_txt = f"{_fmt_cop(t_base['tarifa_cop'])}/h" if t_base.get("tarifa_cop") else "Por cotizar"
            lineas.append(f"• **{m['nombre_completo']}** ({m['categoria']} · `{m['placa']}`) — Desde {precio_txt}")
        lineas.append("Indícame cuál equipo te interesa, cuántas horas necesitas y la fecha de inicio para cotizarte o agendar tu cita.")
        return {
            "respuesta": "\n".join(lineas),
            "modo_motor": "determinista_nlp",
            "tools_invocadas": tools_invocadas,
            "tarjetas": tarjetas,
            "maquina_activa": None,
            "abrir_formulario_cita": False,
        }

    # Si hay máquina identificada, podemos ejecutar una o varias tools combinadas
    if maquina is not None:
        id_maq = int(maquina["id_maquinaria"])
        partes_respuesta: list[str] = []

        if quiere_ficha:
            tools_invocadas.append("consultar_ficha_tecnica")
            ficha_data = motor_comercial.consultar_ficha_tecnica(id_maq)
            tarjetas["ficha_tecnica"] = ficha_data
            specs_txt = ", ".join(
                f"{fila['etiqueta']}: {fila['valor']}" for fila in ficha_data["ficha_tecnica"][:5]
            )
            if not specs_txt:
                specs_txt = f"Capacidad: {ficha_data['capacidad']}. {ficha_data['descripcion']}"
            partes_respuesta.append(
                f"📋 **Ficha técnica — {ficha_data['nombre_completo']} (`{ficha_data['placa']}`):** {specs_txt}."
            )

        if quiere_disp or quiere_agendar:
            fecha_consulta_ini = f_ini or (dt.date.today() + dt.timedelta(days=1)).isoformat()
            fecha_consulta_fin = f_fin or fecha_consulta_ini
            tools_invocadas.append("verificar_disponibilidad_y_prediccion")
            disp = motor_comercial.verificar_disponibilidad_y_prediccion(
                id_maquinaria=id_maq,
                fecha_inicio=fecha_consulta_ini,
                fecha_fin=fecha_consulta_fin,
            )
            tarjetas["disponibilidad"] = disp
            ml = disp["prediccion_ml"]
            if disp["disponible"]:
                aviso_ml = (
                    f"⚠️ El modelo predictivo proyecta **demanda {ml['nivel_demanda']}** ({ml['porcentaje_ocupacion']}% prob. de ocupación), por lo que te recomiendo confirmar tu cita pronto."
                    if ml["nivel_demanda"] == "alta"
                    else f"📊 Pronóstico ML de demanda: **{ml['nivel_demanda']}** ({ml['porcentaje_ocupacion']}% prob. de ocupación histórica)."
                )
                partes_respuesta.append(
                    f"✅ **{disp['nombre_maquina']}** está **DISPONIBLE** del `{disp['fecha_inicio']}` al `{disp['fecha_fin']}`. {aviso_ml}"
                )
            else:
                motivos = " ".join(disp["motivos_bloqueo"])
                alt_txt = ""
                if disp["alternativas_sugeridas"]:
                    nombres_alt = ", ".join(a["nombre_completo"] for a in disp["alternativas_sugeridas"])
                    alt_txt = f" Equipos alternativos disponibles en la misma categoría: **{nombres_alt}**."
                partes_respuesta.append(
                    f"⛔ **{disp['nombre_maquina']}** no está disponible entre `{disp['fecha_inicio']}` y `{disp['fecha_fin']}` ({motivos}).{alt_txt}"
                )

        if quiere_cotizar or quiere_agendar:
            horas_calc = horas or 8.0
            tools_invocadas.append("calcular_cotizacion")
            cot = motor_comercial.calcular_cotizacion(
                id_maquinaria=id_maq,
                horas=horas_calc,
                aditamento=aditamento,
                incluye_transporte=incluye_transporte,
            )
            tarjetas["cotizacion"] = cot
            tr_txt = (
                f" + transporte ({_fmt_cop(cot['costo_transporte_cop'])})"
                if cot["incluye_transporte"] and cot["costo_transporte_cop"] > 0
                else " (sin transporte)"
            )
            partes_respuesta.append(
                f"💰 **Cotización exacta ({cot['horas']:g} h con {cot['aditamento']}):** "
                f"{_fmt_cop(cot['tarifa_hora_cop'])}/h × {cot['horas']:g} h = {_fmt_cop(cot['subtotal_horas_cop'])}{tr_txt} "
                f"→ Subtotal: {_fmt_cop(cot['subtotal_cop'])} + IVA (19%): {_fmt_cop(cot['iva_cop'])} = **Total: {_fmt_cop(cot['total_cop'])}**."
            )

        if quiere_agendar:
            disp_ok = tarjetas.get("disponibilidad", {}).get("disponible", True)
            if disp_ok:
                partes_respuesta.append(
                    "📅 Ya dejé pre-cargado el formulario de **Confirmar Cita** aquí abajo con esta máquina, fechas y cotización. Completa tu nombre, correo y teléfono para bloquear la reserva."
                )

        # Si solo mencionó la máquina sin especificar acción, darle ficha resumida + tarifas
        if not partes_respuesta:
            tools_invocadas.append("consultar_ficha_tecnica")
            ficha_data = motor_comercial.consultar_ficha_tecnica(id_maq)
            tarjetas["ficha_tecnica"] = ficha_data
            t_balde = ficha_data["tarifas"].get("balde") or ficha_data["tarifas"].get("estandar") or {}
            t_mart = ficha_data["tarifas"].get("martillo") or {}
            t_trans = ficha_data["tarifas"].get("transporte") or {}
            resumen_t = []
            if t_balde.get("tarifa_cop"):
                resumen_t.append(f"Balde/Estándar: **{_fmt_cop(t_balde['tarifa_cop'])}/h**")
            if t_mart.get("tarifa_cop"):
                resumen_t.append(f"Martillo: **{_fmt_cop(t_mart['tarifa_cop'])}/h**")
            if t_trans.get("tarifa_cop"):
                resumen_t.append(f"Transporte cama baja: **{_fmt_cop(t_trans['tarifa_cop'])}**")
            partes_respuesta.append(
                f"Excelente elección: **{ficha_data['nombre_completo']}** ({ficha_data['categoria']} · `{ficha_data['placa']}`). "
                f"{ficha_data['descripcion']}\n"
                + " | ".join(resumen_t)
                + "\n¿Para qué fecha y cuántas horas deseas verificar disponibilidad, cotizar o agendar tu cita?"
            )

        return {
            "respuesta": "\n\n".join(partes_respuesta),
            "modo_motor": "determinista_nlp",
            "tools_invocadas": tools_invocadas,
            "tarjetas": tarjetas,
            "maquina_activa": {
                "id_maquinaria": maquina["id_maquinaria"],
                "nombre_completo": maquina["nombre_completo"],
                "placa": maquina["placa"],
            },
            "abrir_formulario_cita": bool(quiere_agendar and tarjetas.get("disponibilidad", {}).get("disponible", True)),
        }

    # Saludo o consulta abierta sin máquina seleccionada aún
    tools_invocadas.append("listar_catalogo_comercial")
    destacadas = motor_comercial.listar_catalogo_comercial(solo_disponibles=True)[:4]
    tarjetas["catalogo"] = destacadas

    if quiere_agendar or quiere_cotizar:
        texto = (
            "¡Con gusto te ayudo a **cotizar y agendar tu cita** en segundos! "
            "Selecciona una máquina de las tarjetas inferiores o escríbeme por ejemplo:\n"
            "• *«Cotizar Komatsu PC60 por 16 horas con martillo para mañana»*\n"
            "• *«¿Está disponible la Kobelco SK140LC el 2026-12-18?»*\n"
            "• *«Necesito una excavadora para zanja urbana»*"
        )
    else:
        texto = (
            "¡Hola! Soy el **Asistente Comercial IA de Maquiservicio Pérez S.A.S.** en Bogotá. "
            "Puedo ayudarte en tiempo real a:\n"
            "1. Consultar **fichas técnicas** y recomendar maquinaria según tu obra.\n"
            "2. Verificar **disponibilidad** y el **pronóstico ML de ocupación** por fechas.\n"
            "3. Calcular tu **cotización exacta** (Balde, Martillo y Transporte) y **agendar tu cita** sin llamadas ni esperas."
        )

    return {
        "respuesta": texto,
        "modo_motor": "determinista_nlp",
        "tools_invocadas": tools_invocadas,
        "tarjetas": tarjetas,
        "maquina_activa": None,
        "abrir_formulario_cita": False,
    }


def procesar_mensaje_comercial(
    mensaje: str,
    sesion_chat: str = "web-anonimo",
    id_maquinaria_contexto: Optional[int] = None,
    historial: Optional[list[dict[str, str]]] = None,
) -> dict[str, Any]:
    """Punto de entrada principal del Agente Comercial con registro de telemetría."""
    inicio = time.perf_counter()
    maquina_ctx = (
        motor_comercial.resolver_maquina(id_maquinaria_contexto)
        if id_maquinaria_contexto
        else None
    )

    resultado = _intentar_llm_openai(
        mensaje=mensaje,
        historial=historial or [],
        maquina_ctx=maquina_ctx,
    )
    if resultado is None:
        resultado = _responder_determinista_nlp(
            mensaje=mensaje,
            maquina_ctx=maquina_ctx,
        )

    maq_act = resultado.get("maquina_activa")
    nombre_maq = maq_act["nombre_completo"] if maq_act else "Komatsu PC60"
    sugerencias = [
        f"Cotizar {nombre_maq} 16 horas con balde",
        f"Cotizar {nombre_maq} 24 horas con martillo",
        f"Disponibilidad de {nombre_maq} para mañana",
        f"Agendar cita para {nombre_maq}",
    ]
    if not maq_act:
        sugerencias = [
            "Ver excavadoras disponibles",
            "Excavadora para zanja urbana",
            "Cotizar Komatsu PC60 16 horas con martillo",
            "Disponibilidad Kobelco SK140LC para mañana",
        ]

    latencia_ms = round((time.perf_counter() - inicio) * 1000.0, 2)
    _registrar_telemetria(
        sesion_chat=sesion_chat,
        mensaje_usuario=mensaje,
        tools_invocadas=resultado.get("tools_invocadas", []),
        modo_motor=resultado.get("modo_motor", "determinista_nlp"),
        latencia_ms=latencia_ms,
        exito=True,
    )

    resultado["sugerencias"] = sugerencias
    resultado["latencia_ms"] = latencia_ms
    return resultado
