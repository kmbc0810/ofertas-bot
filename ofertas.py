# pip install requests beautifulsoup4
import json, re, time, requests
from bs4 import BeautifulSoup

# 1) Falabella: páginas que quieres vigilar (ofertas, categorías, búsquedas)
URLS = [
    "https://www.falabella.com.pe/falabella-pe/search?Ntt=oferta",
]

# Oechsle, Plaza Vea y Promart: usan la API pública de catálogo de su plataforma (VTEX).
# Escribe qué buscar; se revisan los productos con mayor descuento de cada búsqueda.
TIENDAS_VTEX = {
    "Oechsle":    "www.oechsle.pe",        # mixta
    "Plaza Vea":  "www.plazavea.com.pe",   # mixta
    "Promart":    "www.promart.pe",        # hogar
    "Estilos":    "www.estilos.com.pe",    # moda, belleza, hogar
    "Topitop":    "www.topitop.pe",        # moda
    "Footloose":  "www.footloose.pe",      # calzado
    "Shopstar":   "www.shopstar.pe",       # tecnología y mixta
    "Cassinelli": "www.cassinelli.com",    # acabados, baño y cocina
}
BUSQUEDAS = ["televisor", "laptop", "celular", "refrigeradora",   # tecnología
             "zapatillas", "casaca", "jean",                       # moda
             "perfume", "maquillaje",                              # belleza
             "colchon", "sarten", "porcelanato", "griferia"]       # hogar
MAX_AVISOS_POR_RONDA = None   # None = sin tope (avisa todas). Un número, p. ej. 20, manda solo las mejores
ARCHIVO_VISTAS = "ofertas_vistas.json"   # se guarda junto a este script
PRODUCTOS_POR_BUSQUEDA = 50   # máximo 50 por petición en esta API

# Mercado Libre (opcional, API oficial). Necesita una app propia creada en
# https://developers.mercadolibre.com.pe . Déjalo vacío para no usarlo.
ML_CLIENT_ID = ""
ML_CLIENT_SECRET = ""

DESCUENTO_MIN = 60          # porcentaje mínimo
DESCUENTO_MAX = 95          # más que esto suele ser un "precio antes" inflado: se ignora
SOLO_VENDEDOR_DIRECTO = True   # ignora productos de terceros en el marketplace (cuando se puede saber)
CADA_MINUTOS = 10

# 2) Datos de tu bot de Telegram (créalo con @BotFather)
# El token y el chat ID NO van en el código:
#  - En GitHub Actions se leen de los secretos TG_TOKEN y TG_CHAT_ID.
#  - En tu computadora se leen de ofertas_telegram.json, en tu carpeta de usuario (fuera del repositorio).
import os
def leer_telegram():
    tok, chat = os.environ.get("TG_TOKEN"), os.environ.get("TG_CHAT_ID")
    ruta = os.path.join(os.path.expanduser("~"), "ofertas_telegram.json")
    if not (tok and chat) and os.path.exists(ruta):
        with open(ruta, encoding="utf-8") as f: d = json.load(f)
        tok, chat = tok or d.get("TG_TOKEN"), chat or d.get("TG_CHAT_ID")
    if not (tok and chat):
        raise SystemExit("Faltan TG_TOKEN y TG_CHAT_ID: configúralos como secretos de GitHub "
                         "o en ofertas_telegram.json en tu carpeta de usuario.")
    return str(tok).strip(), str(chat).strip()
TG_TOKEN, TG_CHAT_ID = leer_telegram()
HEADERS = {"User-Agent": "Mozilla/5.0 (ofertas-bot personal)"}

import os
RUTA_VISTAS = os.path.join(os.path.dirname(os.path.abspath(__file__)), ARCHIVO_VISTAS)

def cargar_vistas():
    """Devuelve (ofertas ya vistas, es_primera_vez)."""
    if not os.path.exists(RUTA_VISTAS): return set(), True
    with open(RUTA_VISTAS, encoding="utf-8") as f: return set(json.load(f)), False

def guardar_vistas():
    tmp = RUTA_VISTAS + ".tmp"   # se escribe aparte y luego se reemplaza, para no dejar el archivo a medias
    with open(tmp, "w", encoding="utf-8") as f: json.dump(sorted(vistos), f, ensure_ascii=False)
    os.replace(tmp, RUTA_VISTAS)

vistos, primera_vez = cargar_vistas()
nuevas = {}   # ofertas nuevas encontradas en la revisión actual: clave -> (descuento, texto)

def a_numero(p):
    if isinstance(p, list): p = p[0] if p else None
    if p is None: return None
    try: return float(re.sub(r"[^\d.]", "", str(p).replace(",", "")))
    except ValueError: return None

def buscar_productos(nodo, encontrados):
    if isinstance(nodo, dict):
        if "prices" in nodo and ("displayName" in nodo or "name" in nodo):
            encontrados.append(nodo)
        for v in nodo.values(): buscar_productos(v, encontrados)
    elif isinstance(nodo, list):
        for v in nodo: buscar_productos(v, encontrados)

def avisar(texto):
    r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      data={"chat_id": TG_CHAT_ID, "text": texto}, timeout=30)
    ok = r.ok and r.json().get("ok")
    if not ok: print("Telegram rechazó el mensaje:", r.status_code, r.json().get("description"))
    return ok

def revisar(url):
    r = requests.get(url, headers=HEADERS, timeout=30)
    html = r.text
    if r.status_code == 403 or "Attention Required! | Cloudflare" in html:
        print(f"Falabella (Cloudflare) bloqueó la petición: HTTP {r.status_code} en {url}"); return
    tag = BeautifulSoup(html, "html.parser").find("script", id="__NEXT_DATA__")
    if not tag: print(f"No encontré datos en {url} (HTTP {r.status_code})"); return
    productos = []
    buscar_productos(json.loads(tag.string), productos)
    for p in productos:
        precios = [a_numero(x.get("price")) for x in p.get("prices", []) if isinstance(x, dict)]
        precios = [x for x in precios if x]
        if len(precios) < 2: continue
        oferta("Falabella", p.get("displayName") or p.get("name"), max(precios), min(precios), p.get("url", ""))

def oferta(tienda, nombre, antes, ahora, link, directo=None):
    """Anota la oferta si su descuento está entre el mínimo y el máximo y nunca se vio antes.
    directo: True = la vende la propia tienda; None = no se puede saber (se prioriza menos)."""
    if not antes or not ahora or ahora >= antes: return
    desc = round((1 - ahora / antes) * 100)
    if not (DESCUENTO_MIN <= desc <= DESCUENTO_MAX): return
    clave = f"{nombre}-{ahora}"   # Oechsle, Plaza Vea y Promart comparten marketplace: evita avisos repetidos
    if clave not in vistos and (clave not in nuevas or (directo and not nuevas[clave][0])):
        nuevas[clave] = (bool(directo), desc,
                         f"🔥 {desc}% OFF · {tienda}\n{nombre}\nAntes S/ {antes:,.2f} → Ahora S/ {ahora:,.2f}\n{link}")

def normalizar(t):
    return re.sub(r"[^a-z0-9]", "", (t or "").lower())

# Tiendas conocidas: si una vende dentro del marketplace de otra (p. ej. Plaza Vea en Oechsle), cuenta como directa.
TIENDAS_CONOCIDAS = {normalizar(n) for n in TIENDAS_VTEX} | {"oechsle", "plazavea", "promart", "footloose", "estilosperu"}

def es_vendedor_directo(s):
    return str(s.get("sellerId")) == "1" or normalizar(s.get("sellerName")) in TIENDAS_CONOCIDAS \
        or normalizar(s.get("sellerId")) in TIENDAS_CONOCIDAS

def cerrar_revision():
    """Al final de cada revisión: la primera vez solo guarda; después avisa las nuevas (máximo 20)."""
    global primera_vez
    if primera_vez:
        if not nuevas:   # p. ej. sin internet: no se marca como hecha, para no avisar todo en la próxima
            print("Primera revisión sin ofertas encontradas; lo intento de nuevo en la próxima.")
            return
        vistos.update(nuevas); guardar_vistas(); primera_vez = False
        print(f"Primera revisión: guardé {len(nuevas)} ofertas actuales sin avisar.")
    else:
        # primero las que vende la propia tienda, luego por mayor descuento
        orden = sorted(nuevas.items(), key=lambda kv: (kv[1][0], kv[1][1]), reverse=True)
        tope = MAX_AVISOS_POR_RONDA or len(orden)
        enviar, sobran = orden[:tope], orden[tope:]
        for clave, (directo, desc, texto) in enviar:
            if avisar(texto): vistos.add(clave)   # si Telegram falla, se reintenta en la próxima revisión
            time.sleep(1)   # Telegram limita los mensajes seguidos a un mismo chat
        vistos.update(k for k, _ in sobran)    # las que no entraron en el top se descartan
        guardar_vistas()
        print(f"Revisión: {len(nuevas)} ofertas nuevas, avisé {len(enviar)}"
              + (f" (descarté {len(sobran)} con menor descuento)" if sobran else "") + ".")
    nuevas.clear()

def revisar_vtex(tienda, host, busqueda):
    r = requests.get(f"https://{host}/api/catalog_system/pub/products/search",
                     params={"ft": busqueda, "O": "OrderByBestDiscountDESC",
                             "_from": 0, "_to": PRODUCTOS_POR_BUSQUEDA - 1},
                     headers=HEADERS, timeout=30)
    if r.status_code not in (200, 206):
        print(f"{tienda}: HTTP {r.status_code} buscando '{busqueda}'"); return
    for p in r.json():
        for item in p.get("items", []):
            for s in item.get("sellers", []):
                o = s.get("commertialOffer", {})
                if o.get("AvailableQuantity", 0) <= 0: continue
                directo = es_vendedor_directo(s)
                if SOLO_VENDEDOR_DIRECTO and not directo: continue   # vendedor tercero del marketplace
                oferta(tienda, p.get("productName"), o.get("ListPrice"), o.get("Price"), p.get("link", ""), directo)

ml_token = {"valor": None, "vence": 0}
def token_ml():
    if ml_token["valor"] and time.time() < ml_token["vence"]: return ml_token["valor"]
    r = requests.post("https://api.mercadolibre.com/oauth/token", timeout=30,
                      data={"grant_type": "client_credentials",
                            "client_id": ML_CLIENT_ID, "client_secret": ML_CLIENT_SECRET})
    if not r.ok: print("Mercado Libre: no pude obtener token:", r.status_code, r.text[:200]); return None
    d = r.json()
    ml_token.update(valor=d["access_token"], vence=time.time() + d.get("expires_in", 21600) - 300)
    return ml_token["valor"]

def revisar_ml(busqueda):
    tok = token_ml()
    if not tok: return
    r = requests.get("https://api.mercadolibre.com/sites/MPE/search", timeout=30,
                     params={"q": busqueda, "limit": 50},
                     headers={"Authorization": f"Bearer {tok}"})
    if r.status_code in (401, 403):
        print(f"Mercado Libre: la API negó la búsqueda (HTTP {r.status_code}). Revisa los permisos de tu app."); return
    for it in r.json().get("results", []):
        oficial = bool(it.get("official_store_id"))   # tienda oficial de la marca; el resto son terceros
        if SOLO_VENDEDOR_DIRECTO and not oficial: continue
        oferta("Mercado Libre", it.get("title"), it.get("original_price"), it.get("price"), it.get("permalink", ""), oficial)

import sys
if "--prueba" in sys.argv:
    print("Mensaje de prueba enviado ✅" if avisar("✅ Prueba: el bot de ofertas funciona.") else "Falló el envío ❌")
    sys.exit()

while True:
    for u in URLS:
        try: revisar(u)
        except Exception as e: print("Error Falabella:", e)
    for b in BUSQUEDAS:
        for tienda, host in TIENDAS_VTEX.items():
            try: revisar_vtex(tienda, host, b)
            except Exception as e: print(f"Error {tienda}:", e)
            time.sleep(2)   # pausa corta entre peticiones para no cargar los sitios
        if ML_CLIENT_ID and ML_CLIENT_SECRET:
            try: revisar_ml(b)
            except Exception as e: print("Error Mercado Libre:", e)
    cerrar_revision()
    if "--una-vez" in sys.argv: break
    time.sleep(CADA_MINUTOS * 60)