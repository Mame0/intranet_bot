"""Debug: ver en qué estado queda la página al ir directo a los puestos."""
import os
from pathlib import Path
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

DIR_BASE = Path(__file__).resolve().parent
DIR_SESION = DIR_BASE / "sesion_atenea"
URL_PUESTOS = "https://intranet.ateneaintercambios.com/clientes/vistas/postulantepuestos.php"
load_dotenv(DIR_BASE / ".env")

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        user_data_dir=str(DIR_SESION),
        headless=False,
        args=["--disable-blink-features=AutomationControlled"],
    )
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(URL_PUESTOS, wait_until="networkidle")
        print(f"URL tras goto: {page.url}")
        print(f"password field?: {page.query_selector(\"input[type='password']\") is not None}")
        print(f"img.tede (inmediato): {len(page.query_selector_all('img.tede'))}")
        page.wait_for_timeout(3000)
        print(f"img.tede (tras 3s): {len(page.query_selector_all('img.tede'))}")
        # Texto visible inicial del body
        texto = page.evaluate("() => document.body ? document.body.innerText.slice(0, 600) : 'SIN BODY'")
        print("----- TEXTO VISIBLE (600) -----")
        print(texto)
        (DIR_BASE / "estado.html").write_text(page.content(), encoding="utf-8")
        print("\nHTML guardado en estado.html")
    finally:
        ctx.close()
