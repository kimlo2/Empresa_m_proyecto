"""Pruebas del Agente Comercial (clientes), motor determinista y predictor ML."""
from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app import create_app, database
from app.services import motor_comercial
from app.services.predictor_ocupacion import predictor_flota


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MONGODB_TIMEOUT_MS", "100")
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "prueba_agente.db")
    monkeypatch.setattr(database.Database, "_instance", None)
    predictor_flota._cache_key = None
    motor_comercial._mongo_circuit_until = 1e12  # Evitar esperas de MongoDB en pruebas unitarias
    app = create_app()

    # Sembrar 50 filas en bitacora_horometros para validar entrenamiento real scikit-learn
    conn = database.get_connection()
    id_maq = conn.execute(
        "SELECT id_maquinaria FROM maquinarias WHERE placa = 'MC112258'"
    ).fetchone()["id_maquinaria"]
    base_date = dt.date(2026, 7, 1)
    with database.transaccion() as db:
        db.execute(
            """
            INSERT OR REPLACE INTO tarifas_aditamentos (id_maquinaria, tipo_servicio, tarifa_cop, unidad)
            VALUES (?, 'balde', 160000, 'hora'),
                   (?, 'martillo', 220000, 'hora'),
                   (?, 'transporte', 1200000, 'viaje')
            """,
            (id_maq, id_maq, id_maq),
        )
        for i in range(50):
            f_iso = (base_date + dt.timedelta(days=i)).isoformat()
            ocup = (i % 3 != 0)
            h = 8.0 if ocup else 0.0
            h_ini = 1000.0 + i * 6.0
            h_fin = h_ini + h
            estado = "operativa" if ocup else "inactiva"
            db.execute(
                """
                INSERT INTO bitacora_horometros (
                    id_maquinaria, fecha, horometro_inicial, horometro_final,
                    horas_trabajadas, estado_dia, origen
                )
                VALUES (?, ?, ?, ?, ?, ?, 'excel_etl')
                """,
                (id_maq, f_iso, h_ini, h_fin, h, estado),
            )

    with TestClient(app) as c:
        yield c


def test_interfaz_web_muestra_boton_y_drawer_agendar_cita(client):
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "Agendar cita" in r_home.text
    assert 'id="agente-comercial-drawer"' in r_home.text

    r_maq = client.get("/maquinas")
    assert r_maq.status_code == 200
    assert "Agendar Cita" in r_maq.text

    id_pc60 = database.get_connection().execute(
        "SELECT id_maquinaria FROM maquinarias WHERE placa = 'MC112258'"
    ).fetchone()["id_maquinaria"]
    r_det = client.get(f"/maquina/{id_pc60}")
    assert r_det.status_code == 200
    assert "Agendar cita con IA" in r_det.text


def test_modelo_ml_entrena_y_detecta_anomalias(client):
    metricas = predictor_flota.obtener_metricas_validacion()
    assert metricas["entrenado"] is True
    assert metricas["total_muestras"] == 50

    id_pc60 = database.get_connection().execute(
        "SELECT id_maquinaria FROM maquinarias WHERE placa = 'MC112258'"
    ).fetchone()["id_maquinaria"]
    pred = predictor_flota.predecir(id_pc60, "2026-12-20")
    assert 0.0 <= pred.probabilidad_ocupacion <= 1.0
    assert pred.origen_modelo == "random_forest_sklearn"

    anom_ok = predictor_flota.detectar_anomalia_horometro(1000.0, 1008.0, 8.0)
    assert anom_ok["es_anomalia"] is False
    anom_mal = predictor_flota.detectar_anomalia_horometro(1000.0, 990.0, 8.0)
    assert anom_mal["es_anomalia"] is True


def test_chat_agente_comercial_cotiza_y_registra_telemetria(client):
    cat_resp = client.get("/api/agente-comercial/catalogo")
    assert cat_resp.status_code == 200
    assert cat_resp.json()["total"] >= 13

    r_chat = client.post(
        "/api/agente-comercial/chat",
        json={"mensaje": "Cotizar Komatsu PC60 16 horas con martillo para 2026-12-22"},
    )
    assert r_chat.status_code == 200
    data = r_chat.json()
    assert "calcular_cotizacion" in data["tools_invocadas"]
    assert "verificar_disponibilidad_y_prediccion" in data["tools_invocadas"]

    cot = data["tarjetas"]["cotizacion"]
    # 16 * 220.000 + 1.200.000 = 4.720.000; + 19% IVA = 5.616.800
    assert cot["subtotal_cop"] == pytest.approx(4720000.0)
    assert cot["total_cop"] == pytest.approx(5616800.0)

    tele = database.get_connection().execute(
        "SELECT COUNT(*) FROM telemetria_agente WHERE canal = 'comercial'"
    ).fetchone()[0]
    assert tele >= 1


def test_agendar_cita_y_prevenir_sobre_reserva(client):
    id_pc60 = database.get_connection().execute(
        "SELECT id_maquinaria FROM maquinarias WHERE placa = 'MC112258'"
    ).fetchone()["id_maquinaria"]

    payload = {
        "id_maquinaria": id_pc60,
        "nombre_cliente": "Constructora Norte",
        "email_cliente": "compras@norte.co",
        "telefono_cliente": "3105551234",
        "ubicacion_obra": "Bogotá - Usaquén",
        "fecha_inicio": "2026-12-22",
        "fecha_fin": "2026-12-24",
        "horas_estimadas": 16,
        "aditamento": "balde",
        "incluye_transporte": True,
    }
    r1 = client.post("/api/agente-comercial/agendar", json=payload)
    assert r1.status_code == 201
    cita = r1.json()
    assert cita["folio"].startswith("CITA-")
    assert cita["cotizacion"]["total_cop"] == pytest.approx((16 * 160000 + 1200000) * 1.19)

    # Intento de sobre-reserva en fechas traslapadas debe retornar 409 Conflict
    r2 = client.post(
        "/api/agente-comercial/agendar",
        json={**payload, "fecha_inicio": "2026-12-23", "fecha_fin": "2026-12-25"},
    )
    assert r2.status_code == 409

    # Máquina reportada en reparación tampoco debe poder agendarse
    id_cat = database.get_connection().execute(
        "SELECT id_maquinaria FROM maquinarias WHERE placa = 'MSP-001'"
    ).fetchone()["id_maquinaria"]
    with database.transaccion() as db:
        db.execute(
            """
            INSERT INTO bitacora_horometros (id_maquinaria, fecha, horas_trabajadas, estado_dia, origen)
            VALUES (?, '2026-12-26', 0, 'reparacion', 'admin')
            """,
            (id_cat,),
        )
    r3 = client.post(
        "/api/agente-comercial/agendar",
        json={**payload, "id_maquinaria": id_cat, "fecha_inicio": "2026-12-26", "fecha_fin": "2026-12-26"},
    )
    assert r3.status_code == 409
