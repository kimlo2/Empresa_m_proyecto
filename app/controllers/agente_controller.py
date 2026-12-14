"""
Controlador HTTP (FastAPI) para el Agente Comercial de Clientes ("Agendar Cita").

Expone:
- `GET  /api/agente-comercial/catalogo`: resumen de máquinas, categorías y tarifas vigentes.
- `POST /api/agente-comercial/chat`: interacción conversacional con Tool Calling + predicción ML.
- `POST /api/agente-comercial/agendar`: confirmación transaccional de cita comercial sin sobre-reserva.
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.services import agente_comercial, motor_comercial
from app.services.predictor_ocupacion import predictor_flota

router = APIRouter(prefix="/api/agente-comercial", tags=["Agente Comercial IA"])


class TurnoHistorial(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class SolicitudChatComercial(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    mensaje: str = Field(min_length=1, max_length=1500)
    id_maquinaria: Optional[int] = Field(default=None, gt=0)
    historial: list[TurnoHistorial] = Field(default_factory=list, max_length=12)


class SolicitudAgendarCita(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    id_maquinaria: int = Field(gt=0)
    nombre_cliente: str = Field(min_length=2, max_length=120)
    email_cliente: str = Field(
        max_length=254,
        pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$",
    )
    telefono_cliente: str = Field(
        min_length=7,
        max_length=24,
        pattern=r"^\+?[0-9](?:[ ()-]*[0-9]){6,14}$",
    )
    ubicacion_obra: str = Field(default="Bogotá", min_length=2, max_length=160)
    fecha_inicio: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    fecha_fin: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    horas_estimadas: float = Field(default=8.0, gt=0, le=720)
    aditamento: Literal["balde", "martillo", "estandar"] = "balde"
    incluye_transporte: bool = True
    notas: str = Field(default="", max_length=1000)


def _obtener_id_sesion_chat(request: Request) -> str:
    if "chat_comercial_id" not in request.session:
        request.session["chat_comercial_id"] = f"chat-{uuid.uuid4().hex[:12]}"
    return str(request.session["chat_comercial_id"])


@router.get("/catalogo")
def obtener_catalogo_agente(categoria: Optional[str] = None) -> dict[str, Any]:
    maquinas = motor_comercial.listar_catalogo_comercial(
        categoria=categoria,
        solo_disponibles=False,
    )
    return {
        "total": len(maquinas),
        "maquinas": maquinas,
        "modelo_ml": predictor_flota.obtener_metricas_validacion(),
    }


@router.post("/chat")
def conversar_con_agente(datos: SolicitudChatComercial, request: Request) -> dict[str, Any]:
    sesion_id = _obtener_id_sesion_chat(request)
    id_ctx = datos.id_maquinaria or request.session.get("agente_id_maquinaria")

    resultado = agente_comercial.procesar_mensaje_comercial(
        mensaje=datos.mensaje,
        sesion_chat=sesion_id,
        id_maquinaria_contexto=id_ctx,
        historial=[t.model_dump() for t in datos.historial],
    )

    maq_activa = resultado.get("maquina_activa")
    if maq_activa and maq_activa.get("id_maquinaria"):
        request.session["agente_id_maquinaria"] = int(maq_activa["id_maquinaria"])

    return resultado


@router.post("/agendar", status_code=201)
def confirmar_cita_comercial(datos: SolicitudAgendarCita, request: Request) -> dict[str, Any]:
    inicio = time.perf_counter()
    sesion_id = _obtener_id_sesion_chat(request)
    try:
        cita = motor_comercial.agendar_cita_alquiler(
            id_maquinaria=datos.id_maquinaria,
            nombre_cliente=datos.nombre_cliente,
            email_cliente=datos.email_cliente,
            telefono_cliente=datos.telefono_cliente,
            fecha_inicio=datos.fecha_inicio,
            fecha_fin=datos.fecha_fin,
            horas_estimadas=datos.horas_estimadas,
            aditamento=datos.aditamento,
            incluye_transporte=datos.incluye_transporte,
            ubicacion_obra=datos.ubicacion_obra,
            notas=datos.notas,
        )
        lat_ms = (time.perf_counter() - inicio) * 1000.0
        agente_comercial._registrar_telemetria(
            sesion_chat=sesion_id,
            mensaje_usuario=f"[AGENDAR_CITA] id_maquinaria={datos.id_maquinaria} {datos.fecha_inicio}",
            tools_invocadas=["verificar_disponibilidad_y_prediccion", "calcular_cotizacion", "agendar_cita_alquiler"],
            modo_motor="transaccional_directo",
            latencia_ms=lat_ms,
            exito=True,
        )
        return cita
    except LookupError as err:
        raise HTTPException(status_code=404, detail=str(err))
    except ValueError as err:
        lat_ms = (time.perf_counter() - inicio) * 1000.0
        agente_comercial._registrar_telemetria(
            sesion_chat=sesion_id,
            mensaje_usuario=f"[AGENDAR_RECHAZADA] id_maquinaria={datos.id_maquinaria} {datos.fecha_inicio}",
            tools_invocadas=["verificar_disponibilidad_y_prediccion"],
            modo_motor="transaccional_directo",
            latencia_ms=lat_ms,
            exito=False,
        )
        raise HTTPException(status_code=409, detail=str(err))
