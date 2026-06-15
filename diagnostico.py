"""
Diagnóstico temporal: navega a "Puestos de Trabajo" reutilizando la sesión ya
guardada y vuelca la estructura de la página para descubrir cómo están hechas
las tarjetas de los resorts. NO envía nada a Telegram.
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

DIR_BASE = Path(__file__).resolve().parent
DIR_SESION = DIR_BASE / "sesion_atenea"

load_dotenv(DIR_BASE / ".env")
URL_LOGIN = os.getenv("URL_LOGIN")


def esperar_login(page):
    """Si aparece el login, espera hasta 90s a que el usuario entre a mano."""
    import time
    if not page.query_selector("input[type='password']"):
        print(">>> Sesión activa, no hace falta login.")
        return
    print("\n>>> Inicia sesión y resuelve el captcha en la ventana (90s)...\n")
    limite = time.time() + 90
    while time.time() < limite:
        if not page.query_selector("input[type='password']"):
            print(">>> Login detectado.")
            page.wait_for_timeout(2000)
            return
        page.wait_for_timeout(2000)


def navegar_a_puestos(page):
    for texto in ["Pasos para postular", "Puestos de Trabajo"]:
        try:
            page.get_by_text(texto, exact=False).first.click(timeout=8000)
            page.wait_for_load_state("networkidle", timeout=15000)
            print(f">>> Navegado a: '{texto}'")
        except Exception as exc:
            print(f">>> [AVISO] No se pudo clicar '{texto}': {exc}")


def main():
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(DIR_SESION),
            headless=False,  # Visible: la sesión persiste mejor y permite login.
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(URL_LOGIN, wait_until="networkidle")
            esperar_login(page)
            navegar_a_puestos(page)

            print(f"\n>>> URL actual: {page.url}\n")

            # PRUEBA: replicar el POST AJAX que hace el JS al clicar cada tarjeta.
            tarjetas = page.query_selector_all("img.tede")
            print(f"===== {len(tarjetas)} tarjetas detectadas (img.tede) =====")

            datos = [
                {"id": t.get_attribute("id"), "nombre": t.get_attribute("title")}
                for t in tarjetas
            ]

            # Ejecutamos el fetch dentro de la página (usa la sesión autenticada).
            resultado = page.evaluate(
                """async (items) => {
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
                            out.push({id: it.id, nombre: it.nombre, archivo, url});
                        } catch (e) {
                            out.push({id: it.id, nombre: it.nombre, error: String(e)});
                        }
                    }
                    return out;
                }""",
                datos,
            )

            for r in resultado:
                print(f"  [{r.get('nombre')}] (id={r.get('id')}) -> {r.get('url') or r.get('error')}")

        finally:
            context.close()
            print("\n>>> Diagnóstico finalizado.")


if __name__ == "__main__":
    main()
