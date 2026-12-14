PRAGMA foreign_keys = ON;


CREATE TABLE IF NOT EXISTS roles (
    id_rol  INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre  TEXT NOT NULL UNIQUE
);

INSERT OR IGNORE INTO roles (nombre) VALUES ('empresa');
INSERT OR IGNORE INTO roles (nombre) VALUES ('administrador');
INSERT OR IGNORE INTO roles (nombre) VALUES ('persona_natural');
INSERT OR IGNORE INTO roles (nombre) VALUES ('operario');


CREATE TABLE IF NOT EXISTS empresas (
    id_empresa      INTEGER PRIMARY KEY AUTOINCREMENT,
    nit             TEXT NOT NULL UNIQUE,
    nombre          TEXT NOT NULL,
    correo          TEXT NOT NULL UNIQUE,
    direccion       TEXT,
    contrasena_hash TEXT NOT NULL,
    fecha_registro  TEXT NOT NULL DEFAULT (datetime('now')),
    id_rol          INTEGER NOT NULL DEFAULT 1 REFERENCES roles(id_rol)
);


CREATE TABLE IF NOT EXISTS usuarios (
    id_usuario      INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre          TEXT NOT NULL,
    contrasena_hash TEXT NOT NULL,
    id_empresa      INTEGER REFERENCES empresas(id_empresa) ON DELETE SET NULL,
    id_rol          INTEGER NOT NULL REFERENCES roles(id_rol),
    fecha_registro  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_usuarios_id_empresa ON usuarios(id_empresa);
CREATE INDEX IF NOT EXISTS idx_usuarios_id_rol ON usuarios(id_rol);


CREATE TABLE IF NOT EXISTS personas_naturales (
    id_persona_natural INTEGER PRIMARY KEY AUTOINCREMENT,
    id_usuario         INTEGER NOT NULL UNIQUE REFERENCES usuarios(id_usuario) ON DELETE CASCADE,
    cedula             TEXT NOT NULL UNIQUE,
    correo             TEXT NOT NULL UNIQUE,
    telefono           TEXT
);


CREATE TABLE IF NOT EXISTS administradores (
    id_administrador INTEGER PRIMARY KEY AUTOINCREMENT,
    id_usuario       INTEGER NOT NULL UNIQUE REFERENCES usuarios(id_usuario) ON DELETE CASCADE
);


CREATE TABLE IF NOT EXISTS categorias (
    id_categoria     INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre_categoria TEXT NOT NULL UNIQUE
);


CREATE TABLE IF NOT EXISTS maquinarias (
    id_maquinaria   INTEGER PRIMARY KEY AUTOINCREMENT,
    marca           TEXT NOT NULL,
    descripcion     TEXT,
    capacidad       TEXT,
    modelo          TEXT,
    costo_por_hora  REAL NOT NULL CHECK (costo_por_hora >= 0),
    placa           TEXT NOT NULL UNIQUE,
    disponible      INTEGER NOT NULL DEFAULT 1 CHECK(disponible IN (0, 1)),
    id_categoria    INTEGER NOT NULL REFERENCES categorias(id_categoria) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_maquinarias_id_categoria ON maquinarias(id_categoria);


CREATE TABLE IF NOT EXISTS alquileres (
    id_alquiler       INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha_inicio      TEXT NOT NULL,
    fecha_fin         TEXT,
    estado_ocupacion  TEXT NOT NULL DEFAULT 'ocupada'
                          CHECK (estado_ocupacion IN ('ocupada', 'desocupada')),
    estado_aprobacion TEXT NOT NULL DEFAULT 'pendiente'
                          CHECK (estado_aprobacion IN ('pendiente', 'aprobado', 'rechazado')),
    id_usuario        INTEGER NOT NULL REFERENCES usuarios(id_usuario) ON DELETE CASCADE,
    id_maquinaria     INTEGER NOT NULL REFERENCES maquinarias(id_maquinaria) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_alquileres_id_usuario ON alquileres(id_usuario);
CREATE INDEX IF NOT EXISTS idx_alquileres_id_maquinaria ON alquileres(id_maquinaria);


CREATE TABLE IF NOT EXISTS facturas (
    id_factura    INTEGER PRIMARY KEY AUTOINCREMENT,
    numero        TEXT NOT NULL UNIQUE,
    cedula        TEXT NOT NULL,
    metodo_pago   TEXT NOT NULL,
    costo         REAL NOT NULL CHECK (costo >= 0),
    iva           REAL NOT NULL CHECK (iva >= 0),
    fecha         TEXT NOT NULL DEFAULT (datetime('now')),
    id_alquiler   INTEGER NOT NULL REFERENCES alquileres(id_alquiler) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_facturas_id_alquiler ON facturas(id_alquiler);



CREATE TABLE IF NOT EXISTS facturas_empresa (
    id_factura_empresa INTEGER PRIMARY KEY AUTOINCREMENT,
    nit           TEXT NOT NULL,
    correo        TEXT NOT NULL,
    metodo_pago   TEXT NOT NULL,
    costo         REAL NOT NULL CHECK (costo >= 0),
    fecha         TEXT NOT NULL DEFAULT (datetime('now')),
    id_alquiler   INTEGER NOT NULL REFERENCES alquileres(id_alquiler) ON DELETE RESTRICT,
    id_empresa    INTEGER NOT NULL REFERENCES empresas(id_empresa) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_facturas_empresa_id_alquiler ON facturas_empresa(id_alquiler);
CREATE INDEX IF NOT EXISTS idx_facturas_empresa_id_empresa ON facturas_empresa(id_empresa);


CREATE TABLE IF NOT EXISTS solicitudes_empresa (
    id_usuario INTEGER PRIMARY KEY REFERENCES personas_naturales(id_usuario) ON DELETE CASCADE,
    id_empresa INTEGER NOT NULL REFERENCES empresas(id_empresa) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS cotizaciones (
    id_cotizacion INTEGER PRIMARY KEY,
    id_maquinaria INTEGER NOT NULL REFERENCES maquinarias(id_maquinaria),
    nombre TEXT NOT NULL,
    email TEXT NOT NULL,
    telefono TEXT NOT NULL,
    mensaje TEXT NOT NULL,
    creada TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS registros_pendientes (
    token_hash TEXT PRIMARY KEY,
    correo TEXT NOT NULL UNIQUE,
    tipo TEXT NOT NULL CHECK(tipo IN ('persona', 'empresa')),
    datos TEXT NOT NULL,
    creado INTEGER NOT NULL,
    vence INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tarifas_aditamentos (
    id_tarifa       INTEGER PRIMARY KEY AUTOINCREMENT,
    id_maquinaria   INTEGER NOT NULL REFERENCES maquinarias(id_maquinaria) ON DELETE CASCADE,
    tipo_servicio   TEXT NOT NULL CHECK (tipo_servicio IN ('balde', 'martillo', 'transporte', 'estandar')),
    tarifa_cop      REAL NOT NULL CHECK (tarifa_cop >= 0),
    unidad          TEXT NOT NULL DEFAULT 'hora' CHECK (unidad IN ('hora', 'viaje')),
    UNIQUE (id_maquinaria, tipo_servicio)
);

CREATE TABLE IF NOT EXISTS bitacora_horometros (
    id_bitacora       INTEGER PRIMARY KEY AUTOINCREMENT,
    id_maquinaria     INTEGER NOT NULL REFERENCES maquinarias(id_maquinaria) ON DELETE CASCADE,
    fecha             TEXT NOT NULL,
    horometro_inicial REAL,
    horometro_final   REAL,
    horas_trabajadas  REAL NOT NULL DEFAULT 0 CHECK (horas_trabajadas >= 0),
    horas_extras      REAL NOT NULL DEFAULT 0 CHECK (horas_extras >= 0),
    horas_balde       REAL NOT NULL DEFAULT 0 CHECK (horas_balde >= 0),
    horas_martillo    REAL NOT NULL DEFAULT 0 CHECK (horas_martillo >= 0),
    combustible_gal   REAL NOT NULL DEFAULT 0 CHECK (combustible_gal >= 0),
    estado_dia        TEXT NOT NULL DEFAULT 'operativa'
                          CHECK (estado_dia IN ('operativa', 'inactiva', 'varada', 'reparacion', 'standby')),
    observacion       TEXT,
    origen            TEXT NOT NULL DEFAULT 'excel_etl'
                          CHECK (origen IN ('excel_etl', 'agente_operario', 'admin')),
    id_operario       INTEGER REFERENCES usuarios(id_usuario) ON DELETE SET NULL,
    creado_en         TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (id_maquinaria, fecha, origen)
);

CREATE INDEX IF NOT EXISTS idx_bitacora_maquina_fecha
    ON bitacora_horometros(id_maquinaria, fecha);

CREATE TABLE IF NOT EXISTS citas_comerciales (
    id_cita               INTEGER PRIMARY KEY AUTOINCREMENT,
    folio                 TEXT NOT NULL UNIQUE,
    id_maquinaria         INTEGER NOT NULL REFERENCES maquinarias(id_maquinaria) ON DELETE RESTRICT,
    nombre_cliente        TEXT NOT NULL,
    email_cliente         TEXT NOT NULL,
    telefono_cliente      TEXT NOT NULL,
    ubicacion_obra        TEXT NOT NULL DEFAULT 'Bogotá',
    fecha_inicio          TEXT NOT NULL,
    fecha_fin             TEXT NOT NULL,
    horas_estimadas       REAL NOT NULL CHECK (horas_estimadas > 0),
    aditamento            TEXT NOT NULL DEFAULT 'balde'
                              CHECK (aditamento IN ('balde', 'martillo', 'estandar')),
    incluye_transporte    INTEGER NOT NULL DEFAULT 1 CHECK (incluye_transporte IN (0, 1)),
    subtotal_cop          REAL NOT NULL CHECK (subtotal_cop >= 0),
    iva_cop               REAL NOT NULL CHECK (iva_cop >= 0),
    total_cop             REAL NOT NULL CHECK (total_cop >= 0),
    estado                TEXT NOT NULL DEFAULT 'pendiente'
                              CHECK (estado IN ('pendiente', 'confirmada', 'cancelada')),
    notas                 TEXT NOT NULL DEFAULT '',
    id_cotizacion         INTEGER REFERENCES cotizaciones(id_cotizacion) ON DELETE SET NULL,
    creada_en             TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_citas_maquina_fechas
    ON citas_comerciales(id_maquinaria, fecha_inicio, fecha_fin);

CREATE TABLE IF NOT EXISTS telemetria_agente (
    id_evento        INTEGER PRIMARY KEY AUTOINCREMENT,
    canal            TEXT NOT NULL DEFAULT 'comercial'
                         CHECK (canal IN ('comercial', 'operario')),
    sesion_chat      TEXT NOT NULL,
    mensaje_usuario  TEXT NOT NULL,
    tools_invocadas  TEXT NOT NULL DEFAULT '[]',
    modo_motor       TEXT NOT NULL DEFAULT 'determinista_nlp',
    latencia_ms      REAL NOT NULL DEFAULT 0 CHECK (latencia_ms >= 0),
    exito            INTEGER NOT NULL DEFAULT 1 CHECK (exito IN (0, 1)),
    creado_en        TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_telemetria_canal_fecha
    ON telemetria_agente(canal, creado_en);



