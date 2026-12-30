# ADR-010 — Arquitectura de dos canales: Telegram (entrada) + WhatsApp (salida)

**Estado:** Decidido  
**Fecha:** 2026-07-20  
**Reemplaza:** ADR-004 (que planteaba un solo canal con adaptador)  
**Parcialmente reemplazado por:** ADR-011 (agrega un asistente de solo lectura para socios; ver nota en la sección "Canal de salida" más abajo)

---

## Contexto

El sistema tiene dos tipos de comunicación con propósitos completamente distintos:

1. **El operador (tesorero) da órdenes al bot** — conversacional, con estado, con IA, con confirmación.
2. **El sistema notifica a los socios** — transaccional, sin diálogo, sin IA, push puro.

Unificarlos en un solo canal introduciría complejidad innecesaria y acoplaría la lógica conversacional con la de notificaciones.

## Decisión

**Dos canales separados, con propósitos y direcciones distintas. No se unifican.**

### Canal de entrada — Telegram

Uso exclusivo del tesorero (un solo usuario). Aquí vive todo el flujo conversacional:
- Recibe notas de voz y texto.
- Mantiene estado del diálogo (máquina de estados).
- Corre Whisper + LLM para NLU.
- Pide confirmación explícita antes de cada commit.
- Responde con texto y envía el comprobante en PDF.

### Canal de salida — WhatsApp Cloud API

Canal de notificación a los socios. Sin diálogo, sin estado, sin IA:
- Envía recibos en PDF al/los socios involucrados en cada operación.
- Envía recordatorios de cuota próxima/vencida (job programado).
- Si un socio responde, se ignora o se responde con mensaje fijo ("Consulte al tesorero"). **Actualizado por ADR-011:** cuando el socio escribe primero, se abre además un asistente de solo lectura y sin IA (menú de botones fijo) que responde con su saldo de aportes, sus créditos y sus próximos pagos — nunca datos de otro socio. Fuera de ese menú, sigue aplicando el mensaje fijo.

**Restricciones operativas aceptadas:**
- Cuenta sin verificar por Meta: límite de 250 destinatarios únicos por 24 horas. Con ~50 socios, sobra.
- Número dedicado via eSIM, no registrado en la app normal de WhatsApp.
- Los mensajes proactivos requieren plantillas de utilidad aprobadas por Meta.

## Interfaz `Notificador` y sus implementaciones

La interfaz fue simplificada respecto al diseño inicial: en lugar de plantillas y parámetros,
la API renderiza el texto antes de guardarlo en `notificaciones_whatsapp`, y el bot solo
necesita enviar texto plano. No se usan plantillas en el código del bot.

```python
# packages/contracts/src/coop_contracts/notificador.py

from typing import Protocol
from pydantic import BaseModel

class ResultadoEnvio(BaseModel):
    exitoso: bool
    canal: str        # "cloud_api" | "wa_me_link" | "mock"
    wa_me_url: str | None = None
    error: str | None = None

class Notificador(Protocol):
    def enviar(self, numero_e164: str, texto: str) -> ResultadoEnvio: ...
```

**Tres implementaciones** (todas en `packages/bot/`, responsabilidad de Dev B):

| Implementación | Cuándo se usa |
|---------------|---------------|
| `CloudApiNotificador` | Producción con Meta Cloud API configurada |
| `WaMeLinkNotificador` | Fallback: genera un enlace `wa.me?text=...` que el tesorero abre y envía desde su teléfono. `exitoso=True` significa que el link se generó; el mensaje no está enviado hasta que el tesorero lo abra. |
| `MockNotificador` | Desarrollo y tests. No envía nada; registra en `enviados: list[dict]`. |

**Composición en producción:** `NotificadorConFallback(CloudApiNotificador, WaMeLinkNotificador)`.
Si no hay credenciales de Meta configuradas, se usa `WaMeLinkNotificador` directamente.

**El fallback `WaMeLinkNotificador` no es opcional.** Es el plan de contingencia si Meta restringe la cuenta y también permite operar desde el día uno mientras se configura Cloud API.

## Plantillas WhatsApp necesarias

Deben estar redactadas en tono transaccional para evitar clasificación como marketing por Meta:

| Nombre plantilla | Cuándo se envía | Adjunto |
|-----------------|-----------------|---------|
| `recibo_operacion` | Tras registrar aporte, retiro, pago o combinado | PDF del recibo |
| `liquidacion_credito` | Tras crear un crédito nuevo | PDF de la tabla de amortización |
| `recordatorio_cuota_proxima` | 5 días antes del vencimiento de una cuota | No |
| `recordatorio_cuota_vencida` | Al día siguiente del vencimiento (y cada 7 días) | No |

### Actualización 2026-12-29: plantillas con los datos del recibo

El mensaje de un comprobante lleva ahora el recibo **como imagen** (WhatsApp no deja controlar la
miniatura de un PDF y muchos socios no notaban que había un documento), un texto corto con lo clave y un
botón «Descargar PDF».

| Tipo | Plantilla en Meta | Documento |
|------|-------------------|-----------|
| `aporte` | `recibo_aporte` | Recibo |
| `pago` | `recibo_pago` | Recibo |
| `pago_varios` (más de una letra) | `recibo_pago_varios` | Recibo |
| `combinado` | `recibo_combinado` | Recibo |
| `retiro` | `recibo_retiro` | Recibo |
| `credito` | `liquidacion_credito` | Liquidación |

- **Textos:** `coop_api/mensajes_recibo.py`. Deben ser idénticos a los registrados en Meta.
- **Activación:** `WHATSAPP_PLANTILLAS_RECIBO` en el bot (`aporte:recibo_aporte,...`). Los tipos que
  no estén ahí, y los que Meta rechace, salen con la plantilla sencilla (`WHATSAPP_PLANTILLA`).
- **Botón:** trae `doc:<id de la notificación>`. El asistente solo manda el PDF si esa notificación
  fue para ese número y el documento sigue siendo del mismo socio (los números de recibo se
  reutilizan al borrar). Necesita el webhook del asistente activo (ver ADR-011).

### Firma del tesorero

Los recibos de aporte, pago y combinado salen firmados si la API tiene `FIRMA_TESORERO_PNG` (PNG
transparente en base64). **La firma nunca se sube al repositorio, que es público.** Se estampa solo
en el PDF, no en el Excel. Cómo preparar el valor: `coop_api/recibos/firma.py`.

## Cambios al modelo de datos

```sql
-- Agregar a tabla socios:
ALTER TABLE socios ADD COLUMN whatsapp_e164 TEXT;       -- ej: "+573001234567"
ALTER TABLE socios ADD COLUMN optin_whatsapp_fecha DATE; -- fecha de consentimiento (exigido por Meta)

-- Nueva tabla de registro de envíos (texto pre-renderizado, sin sistema de plantillas):
CREATE TABLE notificaciones_whatsapp (
    id               INTEGER PRIMARY KEY,
    socio_id         INTEGER NOT NULL REFERENCES socios(id),
    numero_e164      TEXT NOT NULL,              -- destino de WhatsApp
    texto            TEXT NOT NULL,              -- mensaje ya renderizado
    estado           TEXT NOT NULL DEFAULT 'pendiente', -- pendiente | enviada | fallida
    intentos         INTEGER NOT NULL DEFAULT 0,
    created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    ultimo_intento_at TIMESTAMP,
    error            TEXT
);
```

> **Nota de implementación:** el diseño original usaba `plantilla` + `parametros` JSONB para
> renderizado en el bot. Se simplificó: la API renderiza el texto antes de insertar en la tabla,
> y el bot solo necesita `numero_e164` y `texto`. Esto elimina la dependencia del bot en el
> sistema de plantillas de Meta y simplifica la interfaz `Notificador`.

## Flujo de notificación post-operación

```
Bot (Telegram)
  │
  │ POST /operaciones/aportes → response con recibo_id + socios_a_notificar
  │
  ▼
API guarda en notificaciones_whatsapp (estado='pendiente') para cada socio
  │
  ▼
Bot consulta GET /notificaciones/pendientes
  │
  ├── Para cada notificación pendiente:
  │     Bot genera PDF (si aplica)
  │     Bot llama CloudApiNotificador.enviar(...)
  │     Si falla → WaMeLinkNotificador.enviar(...) o registra error
  │     Bot llama PATCH /notificaciones/{id} con estado resultante
```

**Las notificaciones NUNCA son bloqueantes.** Si fallan, la operación principal ya fue confirmada y persistida. El fallo queda en `notificaciones_whatsapp.estado = 'fallido'` para reintento manual.

## Flujo de recordatorios (job programado)

```
Job en api/ (cron diario, 8 am)
  │
  │ Consulta liquidaciones con fecha_vencimiento en los próximos 5 días
  │ o ya vencidas (y notif_prev_enviada/notif_venc_enviada = false)
  │
  ▼
Inserta filas en notificaciones_whatsapp (estado='pendiente')
  │
  ▼
Bot procesa la cola (igual que post-operación)
```

El job usa `notif_prev_enviada` y `notif_venc_enviada` de la tabla `liquidaciones` (ya existentes en el schema actual) para garantizar idempotencia: aunque el job corra dos veces el mismo día, no duplica el envío.

## División de responsabilidades

| Qué | Quién |
|-----|-------|
| Decidir quién se notifica y cuándo | Dev A (`core/` + job en `api/`) |
| Implementar `Notificador` (CloudAPI, WaMe, Mock) | Dev B (`bot/`) |
| Definir la interfaz `Notificador` y las plantillas | Dev A (`contracts/`) |
| Enviar la notificación efectivamente | Dev B (`bot/`) |

## Alternativas descartadas

| Alternativa | Por qué se descartó |
|-------------|---------------------|
| Un solo canal (WhatsApp para todo) | El tesorero necesita diálogo conversacional. WhatsApp con el modelo de plantillas aprobadas no permite flujos de confirmación libre. |
| Un solo canal (Telegram para todo) | Los socios no tienen Telegram. WhatsApp es el canal de facto en Colombia para comunicaciones de este tipo. |
| WhatsApp para todo con Business API verificada | El proceso de verificación de Meta requiere número empresarial y documentación legal. Ralentiza el lanzamiento. |

## Consecuencias

**Ganamos:**
- El tesorero usa el canal conversacional que permite NLU libre (Telegram).
- Los socios reciben notificaciones en el canal que ya usan (WhatsApp).
- El fallback `wa.me` permite operar desde el día uno sin depender de Meta.
- Las notificaciones nunca bloquean una operación.

**Perdemos:**
- Dos canales = dos configuraciones de deploy.
- Riesgo de que Meta restrinja la cuenta sin verificar (mitigado por fallback).
- Los socios sin `whatsapp_e164` registrado no reciben notificaciones automáticas.

## Actualización 2026-12-30: imprimir recibos y botones en Telegram

El bot puede mandar un PDF a la impresora de la cooperativa sin un computador prendido. La impresora imprime lo que le llega a su correo (Epson Connect). Como Railway bloquea SMTP, el bot entrega el PDF por HTTPS a un script de Google (`packages/bot/scripts/impresora.gs`), que lo reenvía por correo.

- Se activa con `IMPRESION_URL` e `IMPRESION_CLAVE`. Sin ellas no aparece nada de impresión.
- Cada PDF lleva debajo un botón «Imprimir»: un toque lo manda. Un doble toque no repite la hoja. Después de una operación va primero el recibo y de último la pregunta de WhatsApp.
- El PDF del recibo tiene la página del tamaño del recibo (se ve completo en el celular). Al imprimir, el bot lo pone en una carta vertical, en la mitad de arriba (`coop_bot.hoja`, con `pypdf`): caben dos por hoja.
- En Epson Connect (Email Print > Print Settings) hay que desmarcar «Print Sender's Information» y «Print Email Body»; si no, sale una hoja de más con los datos del correo.
- No se reintenta solo, para no repetir hojas. El bot sabe que el correo salió, no que el papel se imprimió.
- Las confirmaciones de sí/no llevan botones; escribir o decir la respuesta sigue funcionando. Un botón solo vale para la última pregunta: uno viejo no puede confirmar otra operación.

**Por qué el script y no un servicio de correo:** no exige dominio propio ni otra cuenta, y el correo sale de un remitente que la impresora ya acepta.
