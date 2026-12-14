(() => {
    const drawer = document.getElementById("agente-comercial-drawer");
    if (!drawer) return;

    const mensajesEl = document.getElementById("agente-chat-mensajes");
    const chatForm = document.getElementById("agente-chat-form");
    const chatInput = document.getElementById("agente-chat-input");
    const sendBtn = document.getElementById("agente-send-btn");
    const sugerenciasEl = document.getElementById("agente-sugerencias");
    const ctxBadge = document.getElementById("agente-contexto-badge");
    const ctxNombre = document.getElementById("agente-contexto-nombre");
    const ctxLimpiar = document.getElementById("agente-contexto-limpiar");

    const citaPanel = document.getElementById("agente-cita-panel");
    const citaForm = document.getElementById("agente-cita-form");
    const citaCerrar = document.getElementById("agente-cita-cerrar");
    const citaAbrirBtn = document.getElementById("agente-abrir-form-cita");
    const citaSelectMaquina = document.getElementById("cita-maquina");
    const citaFechaIni = document.getElementById("cita-fecha-inicio");
    const citaFechaFin = document.getElementById("cita-fecha-fin");
    const citaHoras = document.getElementById("cita-horas");
    const citaAditamento = document.getElementById("cita-aditamento");
    const citaTransporte = document.getElementById("cita-transporte");
    const citaEstadoMsg = document.getElementById("cita-estado-msg");

    let historial = [];
    let maquinaActivaId = null;
    let catalogoCargado = [];

    function fechaMananaISO() {
        const d = new Date();
        d.setDate(d.getDate() + 1);
        return d.toISOString().slice(0, 10);
    }

    if (citaFechaIni && !citaFechaIni.value) {
        citaFechaIni.value = fechaMananaISO();
        citaFechaFin.value = fechaMananaISO();
    }

    function fmtCOP(valor) {
        return "$" + Math.round(Number(valor || 0)).toLocaleString("es-CO") + " COP";
    }

    function setContextoMaquina(id, nombre) {
        maquinaActivaId = id ? Number(id) : null;
        if (maquinaActivaId && nombre) {
            ctxNombre.textContent = nombre;
            ctxBadge.hidden = false;
            if (citaSelectMaquina) {
                citaSelectMaquina.value = String(maquinaActivaId);
            }
        } else {
            ctxNombre.textContent = "";
            ctxBadge.hidden = true;
        }
    }

    async function cargarCatalogoSiFalta() {
        if (catalogoCargado.length > 0) return;
        try {
            const resp = await fetch("/api/agente-comercial/catalogo", { credentials: "same-origin" });
            if (!resp.ok) return;
            const data = await resp.json();
            catalogoCargado = data.maquinas || [];
            if (citaSelectMaquina) {
                citaSelectMaquina.innerHTML = "";
                for (const m of catalogoCargado) {
                    const opt = document.createElement("option");
                    opt.value = String(m.id_maquinaria);
                    opt.textContent = `${m.nombre_completo} (${m.placa})`;
                    citaSelectMaquina.appendChild(opt);
                }
                if (maquinaActivaId) {
                    citaSelectMaquina.value = String(maquinaActivaId);
                }
            }
        } catch (_) {
            // Silencioso en caso de falla puntual
        }
    }

    function abrirDrawer(idMaq = null, nombreMaq = null, promptInicial = null) {
        drawer.hidden = false;
        cargarCatalogoSiFalta();
        if (idMaq) {
            setContextoMaquina(idMaq, nombreMaq || `Equipo #${idMaq}`);
        }
        if (promptInicial) {
            enviarMensaje(promptInicial);
        } else {
            chatInput.focus();
        }
    }

    function cerrarDrawer() {
        drawer.hidden = true;
    }

    document.querySelectorAll("[data-agente-abrir]").forEach((btn) => {
        btn.addEventListener("click", () => {
            const id = btn.getAttribute("data-maquina-id");
            const nombre = btn.getAttribute("data-maquina-nombre");
            const prompt = btn.getAttribute("data-agente-prompt");
            abrirDrawer(id, nombre, prompt);
        });
    });

    document.querySelectorAll("[data-agente-cerrar]").forEach((btn) => {
        btn.addEventListener("click", cerrarDrawer);
    });

    if (ctxLimpiar) {
        ctxLimpiar.addEventListener("click", () => setContextoMaquina(null, null));
    }

    if (citaCerrar) {
        citaCerrar.addEventListener("click", () => {
            citaPanel.hidden = true;
        });
    }

    if (citaAbrirBtn) {
        citaAbrirBtn.addEventListener("click", async () => {
            await cargarCatalogoSiFalta();
            citaPanel.hidden = !citaPanel.hidden;
        });
    }

    function agregarBurbuja(rol, textoHtml, tarjetas = null) {
        const cont = document.createElement("div");
        cont.className = `agente-msg ${rol === "user" ? "agente-msg--user" : "agente-msg--bot"}`;

        const burb = document.createElement("div");
        burb.className = "agente-msg__burbuja";
        burb.innerHTML = textoHtml
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
            .replace(/`([^`]+)`/g, "<code>$1</code>");
        cont.appendChild(burb);

        if (tarjetas && rol === "bot") {
            if (tarjetas.cotizacion) {
                const c = tarjetas.cotizacion;
                const card = document.createElement("div");
                card.className = "agente-tarjeta";
                card.innerHTML = `
                    <div class="agente-tarjeta__titulo">Cotización · ${c.nombre_maquina}</div>
                    <div class="agente-tarjeta__fila"><span>Servicio (${c.aditamento}) × ${c.horas} h</span><strong>${fmtCOP(c.subtotal_horas_cop)}</strong></div>
                    <div class="agente-tarjeta__fila"><span>Transporte</span><strong>${fmtCOP(c.costo_transporte_cop)}</strong></div>
                    <div class="agente-tarjeta__fila"><span>IVA (19%)</span><strong>${fmtCOP(c.iva_cop)}</strong></div>
                    <div class="agente-tarjeta__fila"><span>Total estimado</span><strong>${fmtCOP(c.total_cop)}</strong></div>
                    <button type="button" class="agente-tarjeta__btn">Agendar esta cotización</button>
                `;
                card.querySelector("button").addEventListener("click", () => {
                    prellenarFormularioDesdeCotizacion(c, tarjetas.disponibilidad);
                });
                cont.appendChild(card);
            } else if (Array.isArray(tarjetas.catalogo) && tarjetas.catalogo.length > 0) {
                const card = document.createElement("div");
                card.className = "agente-tarjeta";
                card.innerHTML = `<div class="agente-tarjeta__titulo">Equipos sugeridos</div>`;
                for (const m of tarjetas.catalogo.slice(0, 4)) {
                    const fila = document.createElement("div");
                    fila.className = "agente-tarjeta__fila";
                    const t = m.tarifas?.balde?.tarifa_cop || m.tarifas?.estandar?.tarifa_cop || 0;
                    fila.innerHTML = `<span>${m.nombre_completo}</span><strong>${t ? fmtCOP(t) + "/h" : "Cotizar"}</strong>`;
                    fila.style.cursor = "pointer";
                    fila.addEventListener("click", () => {
                        setContextoMaquina(m.id_maquinaria, m.nombre_completo);
                        enviarMensaje(`Ver ficha técnica y disponibilidad de ${m.nombre_completo}`);
                    });
                    card.appendChild(fila);
                }
                cont.appendChild(card);
            }
        }

        mensajesEl.appendChild(cont);
        mensajesEl.scrollTop = mensajesEl.scrollHeight;
    }

    function prellenarFormularioDesdeCotizacion(cot, disp) {
        cargarCatalogoSiFalta().then(() => {
            if (citaSelectMaquina) citaSelectMaquina.value = String(cot.id_maquinaria);
            if (citaAditamento) citaAditamento.value = cot.aditamento || "balde";
            if (citaHoras) citaHoras.value = String(cot.horas || 8);
            if (citaTransporte) citaTransporte.checked = Boolean(cot.incluye_transporte);
            if (disp && disp.fecha_inicio) {
                citaFechaIni.value = disp.fecha_inicio;
                citaFechaFin.value = disp.fecha_fin || disp.fecha_inicio;
            }
            citaPanel.hidden = false;
        });
    }

    function actualizarSugerencias(lista) {
        if (!Array.isArray(lista) || lista.length === 0) return;
        sugerenciasEl.innerHTML = "";
        for (const s of lista) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "agente-chip";
            btn.textContent = s;
            btn.addEventListener("click", () => enviarMensaje(s));
            sugerenciasEl.appendChild(btn);
        }
    }

    sugerenciasEl.querySelectorAll("[data-agente-prompt]").forEach((btn) => {
        btn.addEventListener("click", () => enviarMensaje(btn.getAttribute("data-agente-prompt")));
    });

    async function enviarMensaje(texto) {
        const msg = (texto || "").trim();
        if (!msg) return;
        agregarBurbuja("user", msg);
        chatInput.value = "";
        sendBtn.disabled = true;

        try {
            const resp = await fetch("/api/agente-comercial/chat", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                credentials: "same-origin",
                body: JSON.stringify({
                    mensaje: msg,
                    id_maquinaria: maquinaActivaId,
                    historial: historial.slice(-6),
                }),
            });
            const data = await resp.json();
            if (!resp.ok) {
                agregarBurbuja("bot", data.detail || "Ocurrió un error al consultar el asistente.");
                return;
            }
            if (data.maquina_activa) {
                setContextoMaquina(data.maquina_activa.id_maquinaria, data.maquina_activa.nombre_completo);
            }
            agregarBurbuja("bot", data.respuesta, data.tarjetas);
            actualizarSugerencias(data.sugerencias);
            historial.push({ role: "user", content: msg }, { role: "assistant", content: data.respuesta });

            if (data.abrir_formulario_cita && data.tarjetas?.cotizacion) {
                prellenarFormularioDesdeCotizacion(data.tarjetas.cotizacion, data.tarjetas.disponibilidad);
            }
        } catch (_) {
            agregarBurbuja("bot", "No fue posible conectar con el Agente Comercial en este momento.");
        } finally {
            sendBtn.disabled = false;
            chatInput.focus();
        }
    }

    chatForm.addEventListener("submit", (e) => {
        e.preventDefault();
        enviarMensaje(chatInput.value);
    });

    if (citaForm) {
        citaForm.addEventListener("submit", async (e) => {
            e.preventDefault();
            citaEstadoMsg.textContent = "Confirmando disponibilidad y registrando cita...";
            citaEstadoMsg.style.color = "#52525b";

            const payload = {
                id_maquinaria: Number(citaSelectMaquina.value),
                nombre_cliente: document.getElementById("cita-nombre").value,
                email_cliente: document.getElementById("cita-email").value,
                telefono_cliente: document.getElementById("cita-telefono").value,
                ubicacion_obra: document.getElementById("cita-ubicacion").value,
                fecha_inicio: citaFechaIni.value,
                fecha_fin: citaFechaFin.value || citaFechaIni.value,
                horas_estimadas: Number(citaHoras.value),
                aditamento: citaAditamento.value,
                incluye_transporte: citaTransporte.checked,
            };

            try {
                const resp = await fetch("/api/agente-comercial/agendar", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    credentials: "same-origin",
                    body: JSON.stringify(payload),
                });
                const data = await resp.json();
                if (!resp.ok) {
                    citaEstadoMsg.textContent = data.detail || "No se pudo agendar la cita.";
                    citaEstadoMsg.style.color = "#dc2626";
                    return;
                }
                citaEstadoMsg.textContent = `Cita confirmada: ${data.folio}`;
                citaEstadoMsg.style.color = "#15803d";
                agregarBurbuja(
                    "bot",
                    `🎉 **¡Cita confirmada con éxito!**\nFolio: **${data.folio}**\nEquipo: **${data.cotizacion.nombre_maquina}**\nFechas: \`${data.fecha_inicio}\` al \`${data.fecha_fin}\`\nTotal estimado (IVA incl.): **${fmtCOP(data.cotizacion.total_cop)}**`
                );
                citaPanel.hidden = true;
            } catch (_) {
                citaEstadoMsg.textContent = "Error de red al confirmar la cita.";
                citaEstadoMsg.style.color = "#dc2626";
            }
        });
    }
})();
