/**
 * Recibe un PDF del bot y lo manda por correo a la impresora (Epson Connect).
 *
 * Se instala en script.google.com con la cuenta de Gmail que la impresora
 * acepta como remitente: Implementar > Nueva implementación > Aplicación web,
 * ejecutar como «Yo», acceso «Cualquier persona». La URL que da va en
 * IMPRESION_URL y la clave en IMPRESION_CLAVE (variables del bot).
 *
 * No subas al repositorio la clave ni el correo de la impresora: el repo es
 * público. Quien tenga la URL y la clave solo puede imprimir en esta impresora.
 */
const CORREO_IMPRESORA = 'PON_AQUI_EL_CORREO_DE_LA_IMPRESORA';
const CLAVE = 'PON_AQUI_LA_CLAVE';

function doPost(e) {
  try {
    const datos = JSON.parse(e.postData.contents);
    if (datos.clave !== CLAVE) return responder({ ok: false, error: 'clave incorrecta' });

    const bytes = Utilities.base64Decode(datos.pdf);
    const inicio = bytes.slice(0, 4).map((b) => String.fromCharCode(b)).join('');
    if (inicio !== '%PDF') return responder({ ok: false, error: 'no es un PDF' });

    const nombre = String(datos.nombre || 'recibo.pdf');
    MailApp.sendEmail({
      to: CORREO_IMPRESORA,
      subject: nombre,
      body: '',
      attachments: [Utilities.newBlob(bytes, 'application/pdf', nombre)],
    });
    return responder({ ok: true });
  } catch (error) {
    return responder({ ok: false, error: String(error) });
  }
}

/** Ejecútala una vez desde el editor para que Google pida el permiso de correo. */
function autorizar() {
  Logger.log('Correos disponibles hoy: ' + MailApp.getRemainingDailyQuota());
}

function responder(datos) {
  return ContentService.createTextOutput(JSON.stringify(datos)).setMimeType(ContentService.MimeType.JSON);
}
