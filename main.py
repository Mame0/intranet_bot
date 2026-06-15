"""
Atenea Intranet Detector
=========================
Monitoriza las ofertas de trabajo (resorts) publicadas en la intranet de
intercambio cultural "Atenea" y avisa por Telegram cuando hay novedades.

QUÉ DETECTA (no solo altas):
- 🚨 Ofertas NUEVAS.
- 🔄 Ofertas ACTUALIZADAS (cambió el PDF de una oferta existente).
- ❌ Ofertas CERRADAS / retiradas (desaparecieron de la cuadrícula).

ALERTAS RICAS:
- Adjunta el PDF de la oferta al mensaje de Telegram.
- Envía el logo del resort.
- Lee el PDF y agrega una vista previa con los datos principales.

RESILIENCIA:
- Si la sesión se cae, avisa por Telegram para que entres a re-loguearte.
- Si Chrome se cierra/crashea, reabre y se reconecta solo.

ARQUITECTURA (importante):
La plataforma protege el login con reCAPTCHA v2 y usa una cookie de sesión que
NO sobrevive al cierre del navegador. Por eso lanzamos TU Chrome real (sin
marcas de automatización, para que el captcha no se quede "cargando") y
Playwright se CONECTA a él vía CDP. El script corre en un BUCLE INTERNO:
inicias sesión UNA vez y revisa cada 15–20 min (aleatorio) con el navegador
abierto.

Cómo obtiene el PDF de cada tarjeta:
Cada tarjeta es <img class="tede" id="NNNN" title="Nombre">. Al hacer clic, el
JS hace POST a crudPuestos.php con el id y el servidor devuelve el nombre del
PDF (que vive en /public/documentos/puestos/). Aquí replicamos ese POST.

Uso:
    python main.py     (o doble clic en iniciar_monitor.bat)
Detener:
    Ctrl + C
"""

import base64
import io
import json
import os
import random
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

import requests
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

# pypdf es opcional: si no está instalado, simplemente no se genera vista previa.
try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

# ---------------------------------------------------------------------------
# Rutas y constantes del proyecto
# ---------------------------------------------------------------------------

DIR_BASE = Path(__file__).resolve().parent
DIR_SESION = DIR_BASE / "sesion_atenea"            # Perfil/cookies de Chrome
ARCHIVO_VISTAS = DIR_BASE / "ofertas_vistas.json"  # Estado de ofertas conocidas

# Puerto de depuración para conectar Playwright a tu Chrome real.
PUERTO_CDP = 9222

# Rutas habituales de Chrome en Windows.
RUTAS_CHROME = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

# Rango de espera entre revisiones (minutos). Cada ciclo elige un valor al azar
# dentro de este rango para dar un poco de aleatoriedad (ej. 15, 17, 18 min...).
INTERVALO_MIN_MINUTOS = 2
INTERVALO_MAX_MINUTOS = 3

# Tiempo máximo (segundos) que esperamos a que el humano se logee a mano.
SEGUNDOS_ESPERA_LOGIN = 120


# ---------------------------------------------------------------------------
# A) Configuración
# ---------------------------------------------------------------------------

def cargar_configuracion() -> dict:
    """Carga las variables del archivo .env y valida que existan."""
    load_dotenv(DIR_BASE / ".env")

    config = {
        "url_login": os.getenv("URL_LOGIN"),
        "telegram_token": os.getenv("TELEGRAM_TOKEN"),
        "telegram_chat_id": os.getenv("TELEGRAM_CHAT_ID"),
    }

    faltantes = [clave for clave, valor in config.items() if not valor]
    if faltantes:
        raise SystemExit(
            f"[ERROR] Faltan variables en el archivo .env: {', '.join(faltantes)}"
        )
    return config


# ---------------------------------------------------------------------------
# B) Telegram (mensajes, documentos y fotos)
# ---------------------------------------------------------------------------

def _post_telegram(config: dict, metodo: str, data: dict, files: dict | None = None) -> bool:
    """Llama a un método de la API de Telegram. Devuelve True si fue OK."""
    url = f"https://api.telegram.org/bot{config['telegram_token']}/{metodo}"
    try:
        respuesta = requests.post(url, data=data, files=files, timeout=30)
        if respuesta.ok:
            return True
        print(f">>> [ERROR] Telegram ({metodo}) {respuesta.status_code}: {respuesta.text}")
    except requests.RequestException as exc:
        print(f">>> [ERROR] Fallo de red con Telegram ({metodo}): {exc}")
    return False


def enviar_mensaje(config: dict, texto: str) -> bool:
    """Envía un mensaje de texto simple."""
    return _post_telegram(config, "sendMessage", {
        "chat_id": config["telegram_chat_id"],
        "text": texto,
        "disable_web_page_preview": True,
    })


def enviar_foto(config: dict, contenido: bytes, nombre: str, caption: str) -> bool:
    """Envía una imagen (logo) con pie de foto."""
    return _post_telegram(
        config, "sendPhoto",
        {"chat_id": config["telegram_chat_id"], "caption": caption[:1024]},
        {"photo": (nombre, contenido)},
    )


def enviar_documento(config: dict, contenido: bytes, nombre: str, caption: str) -> bool:
    """Envía un archivo (el PDF de la oferta) con pie de descripción."""
    return _post_telegram(
        config, "sendDocument",
        {"chat_id": config["telegram_chat_id"], "caption": caption[:1024]},
        {"document": (nombre, contenido)},
    )


# ---------------------------------------------------------------------------
# C) Login y control de sesión
# ---------------------------------------------------------------------------

def en_pantalla_de_login(page) -> bool:
    """
    True si NO hay sesión activa. Señales: volvimos a index.php o hay un campo
    de contraseña visible.
    """
    try:
        if "index.php" in (page.url or ""):
            return True
        return page.query_selector("input[type='password']") is not None
    except Exception:
        return False


def esperar_login_manual(page) -> bool:
    """Pausa hasta que el usuario inicie sesión y resuelva el captcha a mano."""
    print(
        "\n>>> Sesión no detectada. Inicia sesión y resuelve el captcha "
        f"manualmente en la ventana de Chrome (tienes {SEGUNDOS_ESPERA_LOGIN}s)...\n"
    )
    limite = time.time() + SEGUNDOS_ESPERA_LOGIN
    while time.time() < limite:
        if not en_pantalla_de_login(page):
            print(">>> ¡Login detectado! Continuando...\n")
            page.wait_for_timeout(2000)
            return True
        page.wait_for_timeout(2000)

    print(">>> [ERROR] Se agotó el tiempo de espera para el login manual.")
    return False


def cargar_cuadricula(page) -> bool:
    """
    Refresca y carga la cuadrícula de ofertas haciendo una navegación REAL al
    menú "Puestos de Trabajo" (así los datos llegan frescos del servidor).
    NO pasa por index.php, para no resucitar el login/captcha en cada ciclo.

    Usamos 'domcontentloaded' (no 'networkidle'): el sitio mantiene conexiones
    abiertas —analytics, reCAPTCHA— y 'networkidle' nunca se cumple. Devuelve
    True si aparecieron las tarjetas.
    """
    # Intento 1: clic directo en "Puestos de Trabajo" (si el submenú ya está
    # abierto, esto fuerza una recarga limpia de la cuadrícula).
    try:
        page.get_by_text("Puestos de Trabajo", exact=False).first.click(timeout=6000)
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        # Intento 2: expandir el menú padre y luego el hijo.
        try:
            page.get_by_text("Pasos para postular", exact=False).first.click(timeout=6000)
            page.get_by_text("Puestos de Trabajo", exact=False).first.click(timeout=6000)
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception as exc:
            print(f">>> [AVISO] No se pudo abrir 'Puestos de Trabajo': {exc}")

    try:
        page.wait_for_selector("img.tede", timeout=10000)
        return True
    except PlaywrightTimeout:
        return False


def asegurar_sesion(page, config, estado) -> bool:
    """
    Garantiza estar logueado y con la cuadrícula de puestos cargada (fresca).

    Clave: SOLO vamos a index.php (la página de login) la PRIMERA vez o si la
    sesión realmente se cayó. En las revisiones normales refrescamos navegando
    el menú dentro de la sesión, sin volver al login (eso era lo que hacía
    reaparecer el captcha cada pocos minutos).
    """
    # 1) Primera vez (o tras reabrir Chrome): partir desde el login.
    if not estado.get("logueado_alguna_vez"):
        page.goto(config["url_login"], wait_until="domcontentloaded")
        if en_pantalla_de_login(page) and not esperar_login_manual(page):
            return False

    # 2) Refrescar/cargar la cuadrícula navegando dentro de la sesión.
    cargo = cargar_cuadricula(page)

    # 3) Si no cargó y el sitio nos mandó al login, la sesión se cayó.
    if not cargo and en_pantalla_de_login(page):
        if estado.get("logueado_alguna_vez") and not estado.get("drop_notificado"):
            enviar_mensaje(
                config,
                "⚠️ Se cerró la sesión de Atenea.\n"
                "Abre la ventana de Chrome del monitor e inicia sesión + captcha "
                "para seguir recibiendo alertas.",
            )
            estado["drop_notificado"] = True
        estado["logueado_alguna_vez"] = False
        if not esperar_login_manual(page):
            return False
        cargar_cuadricula(page)

    if page.query_selector_all("img.tede"):
        estado["logueado_alguna_vez"] = True
        estado["drop_notificado"] = False
        return True
    return False


# ---------------------------------------------------------------------------
# D) Extracción de ofertas (replica el POST AJAX que hace el JS al clicar)
# ---------------------------------------------------------------------------

_JS_RESOLVER_PDFS = """
async (items) => {
    const out = [];
    for (const it of items) {
        try {
            const resp = await fetch(
                '../controladores/php/mantenimiento/crudPuestos.php',
                {
                    method: 'POST',
                    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                    body: 'action=R&idpuesto=' + encodeURIComponent(it.id)
                }
            );
            const archivo = (await resp.text()).trim();
            const url = new URL('../../public/documentos/puestos/' + archivo, location.href).href;
            out.push({id: it.id, nombre: it.nombre, url, logo: it.logo});
        } catch (e) {
            out.push({id: it.id, nombre: it.nombre, url: '', logo: it.logo});
        }
    }
    return out;
}
"""

# JS para descargar un recurso (PDF o imagen) como base64 usando la sesión
# autenticada de la página (mismo origen -> se incluyen las cookies).
_JS_DESCARGAR_B64 = """
async (url) => {
    try {
        const r = await fetch(url);
        if (!r.ok) return null;
        const buf = await r.arrayBuffer();
        const bytes = new Uint8Array(buf);
        let binario = '';
        const trozo = 0x8000;
        for (let i = 0; i < bytes.length; i += trozo) {
            binario += String.fromCharCode.apply(null, bytes.subarray(i, i + trozo));
        }
        return btoa(binario);
    } catch (e) { return null; }
}
"""


def extraer_ofertas(page) -> dict:
    """
    Devuelve un diccionario {id: {id, nombre, url, logo}} con todas las ofertas
    visibles en la cuadrícula.
    """
    tarjetas = page.query_selector_all("img.tede")
    if not tarjetas:
        print(">>> [AVISO] No se encontraron tarjetas (img.tede).")
        return {}

    datos = []
    for t in tarjetas:
        logo_rel = t.get_attribute("src") or ""
        datos.append({
            "id": t.get_attribute("id"),
            "nombre": (t.get_attribute("title") or "").strip(),
            "logo": urllib.parse.urljoin(page.url, logo_rel) if logo_rel else "",
        })

    resultado = page.evaluate(_JS_RESOLVER_PDFS, datos)
    ofertas = {r["id"]: r for r in resultado if r.get("id") and r.get("url")}

    print(f">>> Se detectaron {len(ofertas)} ofertas en la página.")
    return ofertas


def descargar_bytes(page, url: str) -> bytes | None:
    """Descarga un recurso del sitio (PDF/imagen) usando la sesión autenticada."""
    if not url:
        return None
    try:
        b64 = page.evaluate(_JS_DESCARGAR_B64, url)
        return base64.b64decode(b64) if b64 else None
    except Exception as exc:
        print(f">>> [AVISO] No se pudo descargar {url}: {exc}")
        return None


def vista_previa_pdf(contenido: bytes) -> str:
    """Extrae un resumen de texto del PDF (mejor esfuerzo). '' si no se puede."""
    if not contenido or PdfReader is None:
        return ""
    try:
        lector = PdfReader(io.BytesIO(contenido))
        texto = ""
        for pagina in lector.pages[:2]:
            texto += (pagina.extract_text() or "") + " "
        texto = " ".join(texto.split())  # normaliza espacios/saltos
        return texto[:400]
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# E) Estado persistente y comparación (nuevas / cambiadas / cerradas)
# ---------------------------------------------------------------------------

def cargar_ofertas_vistas() -> dict:
    """
    Lee ofertas_vistas.json como dict {id: {...}}. Migra el formato antiguo
    (lista) si hace falta. Devuelve {} si no existe o está corrupto.
    """
    if not ARCHIVO_VISTAS.exists():
        return {}
    try:
        with open(ARCHIVO_VISTAS, "r", encoding="utf-8") as f:
            datos = json.load(f)
    except (json.JSONDecodeError, OSError):
        print(">>> [AVISO] ofertas_vistas.json ilegible. Se reinicia vacío.")
        return {}

    # Migración desde el formato antiguo (lista de ofertas).
    if isinstance(datos, list):
        return {o["id"]: o for o in datos if o.get("id")}
    return datos if isinstance(datos, dict) else {}


def guardar_ofertas_vistas(ofertas: dict) -> None:
    """Guarda el estado completo de ofertas conocidas en disco."""
    with open(ARCHIVO_VISTAS, "w", encoding="utf-8") as f:
        json.dump(ofertas, f, ensure_ascii=False, indent=2)


def comparar(actuales: dict, vistas: dict) -> tuple[list, list, list]:
    """
    Compara el estado actual con el guardado.
    Devuelve (nuevas, cambiadas, cerradas) como listas de ofertas.
    - nueva: id que no estaba.
    - cambiada: mismo id pero cambió la URL del PDF o el nombre.
    - cerrada: id que estaba y ya no aparece.
    """
    nuevas, cambiadas, cerradas = [], [], []

    for id_, of in actuales.items():
        if id_ not in vistas:
            nuevas.append(of)
        elif of.get("url") != vistas[id_].get("url") or of.get("nombre") != vistas[id_].get("nombre"):
            cambiadas.append(of)

    for id_, of in vistas.items():
        if id_ not in actuales:
            cerradas.append(of)

    return nuevas, cambiadas, cerradas


# ---------------------------------------------------------------------------
# F) Envío de alertas (con PDF, logo y vista previa)
# ---------------------------------------------------------------------------

def alertar_oferta(config, page, oferta, encabezado: str) -> bool:
    """
    Envía una alerta rica de una oferta (nueva o actualizada):
    logo (si hay) + PDF adjunto + vista previa de texto.
    Si no se puede descargar el PDF, manda al menos el mensaje con el enlace.
    """
    nombre = oferta.get("nombre", "(sin nombre)")
    url_pdf = oferta.get("url", "")
    nombre_archivo = url_pdf.split("/")[-1] or "oferta.pdf"

    pdf_bytes = descargar_bytes(page, url_pdf)
    previa = vista_previa_pdf(pdf_bytes) if pdf_bytes else ""

    caption = (
        f"{encabezado}\n"
        f"🏨 Empleador: {nombre}\n"
        f"📄 PDF: {url_pdf}"
    )
    if previa:
        caption += f"\n\n📝 Vista previa:\n{previa}"

    # 1) Logo del resort (mejor esfuerzo, no bloquea si falla).
    logo_bytes = descargar_bytes(page, oferta.get("logo", ""))
    if logo_bytes:
        enviar_foto(config, logo_bytes, "logo.jpg", f"{encabezado} — {nombre}")

    # 2) PDF adjunto con la descripción; si no hay PDF, mensaje con enlace.
    if pdf_bytes:
        ok = enviar_documento(config, pdf_bytes, nombre_archivo, caption)
    else:
        ok = enviar_mensaje(config, caption)

    if ok:
        print(f">>> Alerta enviada: {nombre}")
    return ok


def alertar_cierre(config, oferta) -> bool:
    """Avisa que una oferta fue retirada/cerrada."""
    nombre = oferta.get("nombre", "(sin nombre)")
    ok = enviar_mensaje(
        config,
        "❌ Oferta retirada en Atenea\n"
        f"🏨 Empleador: {nombre}\n"
        "Esta oferta ya no aparece en la cuadrícula de puestos.",
    )
    if ok:
        print(f">>> Aviso de cierre enviado: {nombre}")
    return ok


# ---------------------------------------------------------------------------
# Ciclo de revisión
# ---------------------------------------------------------------------------

def revisar_una_vez(page, config, estado) -> None:
    """Una pasada completa: sesión, extracción, comparación y alertas."""
    if not asegurar_sesion(page, config, estado):
        print(">>> [AVISO] No hay sesión activa; se reintentará en el próximo ciclo.")
        return

    actuales = extraer_ofertas(page)
    if not actuales:
        return

    vistas = cargar_ofertas_vistas()
    nuevas, cambiadas, cerradas = comparar(actuales, vistas)

    if not (nuevas or cambiadas or cerradas):
        print(">>> Sin novedades desde la última revisión.")
        return

    print(
        f">>> Novedades -> nuevas: {len(nuevas)}, "
        f"actualizadas: {len(cambiadas)}, cerradas: {len(cerradas)}"
    )

    # Trabajamos sobre una copia del estado; solo confirmamos lo notificado.
    estado_nuevo = dict(vistas)

    for of in nuevas:
        if alertar_oferta(config, page, of, "🚨 ¡Nueva oferta de trabajo en Atenea!"):
            estado_nuevo[of["id"]] = of

    for of in cambiadas:
        if alertar_oferta(config, page, of, "🔄 Oferta actualizada en Atenea"):
            estado_nuevo[of["id"]] = of

    for of in cerradas:
        if alertar_cierre(config, of):
            estado_nuevo.pop(of["id"], None)

    guardar_ofertas_vistas(estado_nuevo)
    print(">>> Estado actualizado.")


# ---------------------------------------------------------------------------
# Arranque del navegador (Chrome real + conexión CDP)
# ---------------------------------------------------------------------------

def encontrar_chrome() -> str | None:
    """Devuelve la ruta del Chrome instalado, o None si no se encuentra."""
    for ruta in RUTAS_CHROME:
        if os.path.exists(ruta):
            return ruta
    return None


def lanzar_chrome_real():
    """
    Lanza TU Chrome real con el puerto de depuración abierto y el perfil
    persistente. Es un Chrome NORMAL (sin marcas de automatización) para que el
    reCAPTCHA no se quede "cargando". Devuelve el Popen del proceso.
    """
    chrome = encontrar_chrome()
    if not chrome:
        raise SystemExit("[ERROR] No se encontró Chrome. Ajusta RUTAS_CHROME.")

    # Limpia un posible bloqueo de perfil de un Chrome anterior caído.
    for lock in ["SingletonLock", "SingletonCookie", "SingletonSocket"]:
        try:
            (DIR_SESION / lock).unlink(missing_ok=True)
        except OSError:
            pass

    proceso = subprocess.Popen([
        chrome,
        f"--remote-debugging-port={PUERTO_CDP}",
        f"--user-data-dir={DIR_SESION}",
        "--no-first-run",
        "--no-default-browser-check",
    ])

    for _ in range(30):  # esperar el endpoint de depuración (~15s máx)
        try:
            urllib.request.urlopen(f"http://localhost:{PUERTO_CDP}/json/version", timeout=1)
            return proceso
        except Exception:
            time.sleep(0.5)

    raise SystemExit("[ERROR] Chrome no abrió el puerto de depuración a tiempo.")


def conectar_playwright(p):
    """Conecta Playwright al Chrome ya abierto y devuelve (browser, page)."""
    browser = p.chromium.connect_over_cdp(f"http://localhost:{PUERTO_CDP}")
    contexto = browser.contexts[0] if browser.contexts else browser.new_context()
    page = contexto.pages[0] if contexto.pages else contexto.new_page()
    return browser, page


def pagina_valida(page) -> bool:
    """True si la página/pestaña sigue abierta y usable."""
    try:
        return page is not None and not page.is_closed()
    except Exception:
        return False


def asegurar_navegador(p, browser, page, proceso_chrome, config, estado):
    """
    Garantiza un navegador y una pestaña utilizables antes de cada revisión.
    Cubre dos fallas distintas:
      1) Se cerró/crasheó TODO Chrome  -> reabrir y reconectar.
      2) Chrome vive pero cerraron la PESTAÑA -> recuperar/crear una página.
    Devuelve (browser, page, proceso_chrome) ya válidos.
    """
    # Caso 1: el navegador entero se fue.
    if browser is None or not browser.is_connected():
        print(">>> [AVISO] Se perdió la conexión con Chrome. Reabriendo...")
        enviar_mensaje(config, "⚠️ El navegador del monitor se cerró; reabriendo automáticamente.")
        proceso_chrome = lanzar_chrome_real()
        browser, page = conectar_playwright(p)
        estado["logueado_alguna_vez"] = False  # quizás haya que re-loguear
        return browser, page, proceso_chrome

    # Caso 2: el navegador sigue vivo, pero la pestaña se cerró.
    if not pagina_valida(page):
        print(">>> [AVISO] Se cerró la pestaña. Recuperando una nueva...")
        contexto = browser.contexts[0] if browser.contexts else browser.new_context()
        abiertas = [pg for pg in contexto.pages if pagina_valida(pg)]
        page = abiertas[0] if abiertas else contexto.new_page()
        estado["logueado_alguna_vez"] = False

    return browser, page, proceso_chrome


def main() -> None:
    config = cargar_configuracion()
    estado = {"logueado_alguna_vez": False, "drop_notificado": False}

    print(">>> Abriendo Chrome...")
    proceso_chrome = lanzar_chrome_real()

    with sync_playwright() as p:
        browser, page = conectar_playwright(p)

        print(
            f">>> Monitor de Atenea iniciado. Revisión cada "
            f"{INTERVALO_MIN_MINUTOS}–{INTERVALO_MAX_MINUTOS} min (aleatorio). "
            "(Ctrl+C para detener)\n"
            ">>> La primera vez, inicia sesión y resuelve el captcha en la ventana de Chrome.\n"
        )

        try:
            while True:
                hora = time.strftime("%Y-%m-%d %H:%M:%S")
                print(f"\n===== Revisión: {hora} =====")

                # Garantizar navegador + pestaña válidos (reabre Chrome si se
                # cerró del todo, o recupera la pestaña si la cerraron).
                try:
                    browser, page, proceso_chrome = asegurar_navegador(
                        p, browser, page, proceso_chrome, config, estado
                    )
                except Exception as exc:
                    print(f">>> [ERROR] No se pudo recuperar el navegador: {exc}")
                    time.sleep(60)
                    continue

                try:
                    revisar_una_vez(page, config, estado)
                except PlaywrightTimeout as exc:
                    print(f">>> [AVISO] Timeout en esta revisión: {exc}")
                except Exception as exc:
                    print(f">>> [ERROR] Fallo inesperado en la revisión: {exc}")

                espera = random.randint(
                    INTERVALO_MIN_MINUTOS * 60, INTERVALO_MAX_MINUTOS * 60
                )
                print(f">>> Próxima revisión en ~{espera // 60} min {espera % 60} s...")
                time.sleep(espera)

        except KeyboardInterrupt:
            print("\n>>> Detenido por el usuario (Ctrl+C).")
        finally:
            try:
                browser.close()
            except Exception:
                pass
            try:
                proceso_chrome.terminate()
            except Exception:
                pass
            print(">>> Navegador cerrado.")


if __name__ == "__main__":
    main()
