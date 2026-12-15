#!/usr/bin/env python3
"""Monitor restock PS5 sul negozio ufficiale Sony (playstation.com/it-it).

Ogni volta che parte fa UN giro di controlli (il ciclo è nel workflow):
  1. scarica in parallelo le pagine dei prodotti scelti in config.json;
  2. legge il pulsante d'acquisto: prezzo = acquistabile,
     "Non disponibile per l'acquisto" = esaurito;
  3. se un prodotto diventa acquistabile lo ricontrolla dopo pochi secondi e,
     se è confermato, manda l'avviso su Telegram;
  4. ogni tanto legge il catalogo Sony: se compare un prodotto PS5 che non è
     né tra quelli scelti né tra quelli ignorati, avvisa e lo controlla anche lui.

Cosa NON usare come segnale (imparato sul campo):
  - stockLevelStatus / schema.org "InStock": dicono disponibile anche quando
    è esaurito;
  - la frase "Scorte attualmente esaurite": fa parte della descrizione del
    prodotto e resta nella pagina anche durante un restock vero.

File:
  config.json  prodotti da controllare e prodotti da ignorare
  state.json   prodotti attualmente in vendita e prodotti nuovi scoperti
               (salvato su GitHub, serve a non mandare avvisi doppi)
  cache.json   dati temporanei (errori, catalogo): NON salvato su GitHub

Variabili d'ambiente:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID  se mancano, stampa e basta
  DRY_RUN=1                             non invia notifiche e non salva nulla
  TEST_NOTIFICA=true                    manda solo un messaggio di prova
"""

from __future__ import annotations

import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
STATE_PATH = ROOT / "state.json"
CACHE_PATH = ROOT / "cache.json"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
SITE = "https://www.playstation.com"
CATALOG_URL = SITE + "/it-it/consoles/ps5/shop-all/"
REDIRECT_URL = SITE + "/api/pdp-redirect/?locale=it-it&id={pid}"
PRODUCT_LINK = re.compile(r"(/it-it/ps5/[a-z0-9-]+/product/[A-Za-z0-9_-]+/)")
CATALOG_ID = re.compile(r"pdp-redirect/\?locale=it-it(?:&amp;|&|\\u0026)id=(PSD\d+-[A-Z0-9_]+-[A-Z0-9]+)")
CTA = re.compile(r'data-qa="mfeCtaMain#offer0#finalPrice"[^>]*>([^<]*)<')

CONFIRM_DELAY = 5          # secondi prima del controllo di conferma
# I restock Sony arrivano a ondate: per qualche minuto il pulsante passa più
# volte da acquistabile a esaurito. Il 🔴 parte solo se il prodotto resta
# esaurito per tutto questo tempo; se torna acquistabile prima, è la stessa
# ondata e non arriva un altro 🟢.
SOLD_OUT_WAIT = 180        # secondi
FAILS_BEFORE_ALERT = 15    # giri falliti di fila prima dell'avviso (~6 minuti)
HEARTBEAT_DAYS = 20        # vedi README: evita che GitHub sospenda il workflow
WORKERS = 6                # pagine scaricate in contemporanea


# --------------------------------------------------------------------------
# Utilità


def now() -> datetime:
    return datetime.now(timezone.utc)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def norm(url: str) -> str:
    """Stesso prodotto = stessa chiave (senza parametri, con la barra finale)."""
    u = urllib.parse.urlsplit(url)
    path = u.path if u.path.endswith("/") else u.path + "/"
    return SITE + path


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def fetch(url: str, timeout: int = 20) -> tuple[str, str]:
    """Scarica una pagina: restituisce (contenuto, indirizzo finale)."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": "it-IT,it;q=0.9,en;q=0.5",
            "Accept-Encoding": "gzip",
            "Cache-Control": "no-cache",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
        return data.decode("utf-8", errors="replace"), resp.geturl()


def fetch_many(urls: list[str]) -> dict[str, tuple[str, str] | Exception]:
    def get(u):
        try:
            return fetch(u)
        except Exception as e:  # noqa: BLE001
            return e

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        return dict(zip(urls, ex.map(get, urls)))


# --------------------------------------------------------------------------
# Lettura della pagina prodotto


def parse_product(html: str) -> dict:
    """Restituisce titolo, prezzo, se è acquistabile e i link ad altri prodotti."""
    m = CTA.search(html)
    if not m:
        raise ValueError("pulsante d'acquisto non trovato (pagina cambiata o bloccata?)")
    button = unescape(m.group(1)).strip()
    price_match = re.search(r"€\s*([\d.]+,\d{2})", button)
    price = float(price_match.group(1).replace(".", "").replace(",", ".")) if price_match else None
    available = price is not None and "non disponibile" not in button.lower()

    title = ""
    for block in re.finditer(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", html, re.S):
        try:
            data = json.loads(block.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("@type") == "Product" and data.get("name"):
            title = data["name"]
            break
    if not title:
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
        title = re.sub(r"<[^>]+>", "", h1.group(1)).strip() if h1 else "Prodotto PlayStation"

    links = {SITE + p for p in PRODUCT_LINK.findall(html)}
    return {"title": unescape(title), "price": price, "available": available, "button": button, "links": links}


# --------------------------------------------------------------------------
# Telegram

TELEGRAM_HINTS = {
    401: "il token è sbagliato: ricopialo da @BotFather nel secret TELEGRAM_BOT_TOKEN.",
    404: "il token è sbagliato o incompleto: ricopialo da @BotFather nel secret TELEGRAM_BOT_TOKEN.",
    400: "il chat id è sbagliato, oppure non hai mai premuto Avvia nella chat del bot.",
    403: "hai bloccato il bot su Telegram: aprilo e premi Riavvia.",
}


def telegram_send(token: str, chat_id: str, text: str, html: bool = True) -> tuple[str, str]:
    """Esiti: ok / forse (risposta lenta, quasi certamente arrivato) / rifiutato / errore."""
    params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
    if html:
        params["parse_mode"] = "HTML"
    body = urllib.parse.urlencode(params).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    last_error = ""
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=45) as r:
                r.read()
            return "ok", ""
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                last_error = f"HTTP {e.code}"
            else:
                return "rifiutato", f"errore {e.code}: {TELEGRAM_HINTS.get(e.code, 'errore sconosciuto.')}"
        except urllib.error.URLError as e:
            last_error = str(e.reason)  # non partito: si può riprovare
        except (TimeoutError, OSError) as e:
            # Arrivato ma risposta lenta: riprovare creerebbe un doppione.
            return "forse", f"risposta di Telegram troppo lenta ({e})"
        time.sleep(3 * attempt)
    return "errore", last_error


def send_telegram(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if os.environ.get("DRY_RUN") or not token or not chat_id:
        print("[notifica non inviata]\n" + text + "\n")
        return False
    esito, dettaglio = telegram_send(token, chat_id, text)
    if esito != "ok":
        print(f"Telegram: {esito} {dettaglio}", file=sys.stderr)
    return esito in ("ok", "forse")


def test_notification() -> bool:
    print("=== Notifica di prova ===")
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    missing = [n for n, v in (("TELEGRAM_BOT_TOKEN", token), ("TELEGRAM_CHAT_ID", chat_id)) if not v]
    if missing:
        print(f"❌ Secret mancanti: {', '.join(missing)}.")
        print("   Aggiungili in Settings → Secrets and variables → Actions (i nomi devono essere identici).")
        return False
    esito, dettaglio = telegram_send(
        token, chat_id, "✅ Test riuscito! Il monitor Sony PS5 è collegato: qui riceverai gli avvisi.", html=False
    )
    if esito in ("ok", "forse"):
        print("✅ Messaggio di prova inviato: controlla Telegram.")
        return True
    print(f"❌ Invio non riuscito ({esito}): {dettaglio}")
    return False


def model_name(title: str) -> str:
    t = title.lower()
    if re.search(r"\bpro\b", t):
        return "PS5 Pro"
    if "digital" in t:
        return "PS5 Digital"
    return "PS5 con lettore"


# --------------------------------------------------------------------------
# Giro di controllo


def check_catalog(cache: dict, known: set[str]) -> set[str]:
    """Legge il catalogo e restituisce le pagine prodotto non ancora conosciute."""
    html, _ = fetch(CATALOG_URL)
    ids = list(dict.fromkeys(CATALOG_ID.findall(html)))
    if not ids:
        raise ValueError("nessun prodotto nel catalogo (pagina cambiata?)")
    id_map: dict = cache.setdefault("catalogo_id", {})
    unknown = [pid for pid in ids if pid not in id_map]
    if unknown:  # solo i codici mai visti: all'avvio sono tutti, poi quasi mai
        for pid, res in fetch_many([REDIRECT_URL.format(pid=pid) for pid in unknown]).items():
            if not isinstance(res, Exception):
                id_map[pid.split("id=")[-1]] = norm(res[1])
    return {u for u in id_map.values() if u not in known}


def main() -> int:
    if os.environ.get("TEST_NOTIFICA", "").lower() == "true":
        return 0 if test_notification() else 1

    cfg = load_json(CONFIG_PATH, None)
    if cfg is None:
        print("config.json mancante o non valido", file=sys.stderr)
        return 1
    dry = bool(os.environ.get("DRY_RUN"))
    state = load_json(STATE_PATH, {})
    old_state = json.dumps(state, sort_keys=True)
    cache = load_json(CACHE_PATH, {})

    in_stock: dict = state.setdefault("in_vendita", {})
    new_products: dict = state.setdefault("nuovi_prodotti", {})
    failures: dict = cache.setdefault("errori", {})

    chosen = {norm(p["url"]): p["nome"] for p in cfg["prodotti"]}
    ignored = {norm(p["url"]) for p in cfg.get("ignorati", [])}
    watch = dict(chosen)
    watch.update({u: v["title"] for u, v in new_products.items() if u not in ignored})
    known = set(watch) | ignored

    # 1. Pagine da controllare, tutte insieme.
    t0 = time.time()
    results = fetch_many(list(watch))
    pages: dict[str, dict] = {}
    discovered: set[str] = set()
    for url, res in results.items():
        name = watch[url]
        try:
            if isinstance(res, Exception):
                raise res
            info = parse_product(res[0])
        except Exception as e:  # noqa: BLE001
            n = failures.get(url, 0) + 1
            failures[url] = n
            print(f"✗ {name}: {e} (errori di fila: {n})")
            if n == FAILS_BEFORE_ALERT:
                send_telegram(f"⚠️ Il sito Sony non risponde da {n} controlli per <b>{esc(name)}</b>.\n"
                              f"Errore: {esc(str(e))[:200]}")
            continue
        if failures.pop(url, 0) >= FAILS_BEFORE_ALERT:
            send_telegram(f"✅ Sito Sony di nuovo raggiungibile ({esc(name)}).")
        pages[url] = info
        discovered |= {norm(link) for link in info["links"]} - known
        price = f"{info['price']:.2f}€" if info["price"] is not None else "-"
        stato = "IN VENDITA" if info["available"] else "esaurito"
        print(f"  {stato:10} {price:>9}  {info['title'][:80]}")
    print(f"({len(pages)}/{len(watch)} pagine lette in {time.time() - t0:.1f} s)")

    # Se Sony blocca tutte le richieste, rallenta un po' per non peggiorare.
    if watch and not pages:
        print("Nessuna pagina letta: pausa extra di 2 minuti")
        if not dry:
            time.sleep(120)

    # 2. Restock: conferma e avviso.
    candidates = [u for u, i in pages.items() if i["available"] and u not in in_stock]
    if candidates:
        time.sleep(CONFIRM_DELAY)
        for url, res in fetch_many(candidates).items():
            try:
                if isinstance(res, Exception):
                    raise res
                info = parse_product(res[0])
            except Exception as e:  # noqa: BLE001
                print(f"  conferma non riuscita per {watch[url]} ({e}): riprovo al prossimo giro")
                continue
            if not info["available"]:
                print(f"  {watch[url]}: non confermato al secondo controllo")
                continue
            print(f"  ✔ {info['title']}: confermato, invio l'avviso")
            send_telegram(
                f"🟢 <b>{model_name(info['title'])} disponibile sul sito Sony!</b>\n"
                f"{esc(info['title'])}\n"
                f"💶 <b>{info['price']:.2f} €</b>\n{url}"
            )
            in_stock[url] = {"title": info["title"], "price": info["price"],
                             "since": now().isoformat(timespec="seconds")}

    # 3. Tornati esauriti (solo se la pagina è stata letta in questo giro).
    for url in list(in_stock):
        if url not in watch:
            in_stock.pop(url)  # prodotto tolto dalla configurazione
            continue
        if url not in pages:
            continue
        v = in_stock[url]
        if pages[url]["available"]:
            if v.pop("esaurito_da", None):
                print(f"  {v.get('title', '')}: di nuovo acquistabile (stessa ondata, nessun nuovo avviso)")
            continue
        if "esaurito_da" not in v:
            v["esaurito_da"] = now().isoformat(timespec="seconds")
            print(f"  {v.get('title', '')}: esaurito, aspetto {SOLD_OUT_WAIT // 60} minuti prima del 🔴")
            continue
        try:
            sold_out_at = datetime.fromisoformat(v["esaurito_da"])
        except ValueError:
            sold_out_at = now()
        if (now() - sold_out_at).total_seconds() < SOLD_OUT_WAIT:
            continue
        in_stock.pop(url)
        try:
            mins = int((sold_out_at - datetime.fromisoformat(v["since"])).total_seconds() // 60)
            durata = " dopo meno di un minuto" if mins < 1 else f" dopo circa {mins} minut{'o' if mins == 1 else 'i'}"
        except (KeyError, ValueError):
            durata = ""
        send_telegram(f"🔴 <b>Di nuovo esaurita</b>{durata}: {esc(v.get('title', ''))}.")

    # 4. Prodotti nuovi: dal catalogo (ogni tot minuti) e dai link nelle pagine.
    every = cfg.get("controlla_catalogo_ogni_minuti", 10) * 60
    if time.time() - cache.get("ultimo_catalogo", 0) >= every:
        try:
            discovered |= check_catalog(cache, known)
            cache["ultimo_catalogo"] = time.time()
            failures.pop("catalogo", None)
        except Exception as e:  # noqa: BLE001
            failures["catalogo"] = failures.get("catalogo", 0) + 1
            print(f"✗ Catalogo: {e}")
    if discovered:
        for url, res in fetch_many(sorted(discovered)).items():
            if isinstance(res, Exception):
                continue
            final = norm(res[1])
            if final in known:
                continue
            try:
                info = parse_product(res[0])
            except Exception:  # noqa: BLE001
                continue
            known.add(final)
            new_products[final] = {"title": info["title"], "found": now().isoformat(timespec="seconds")}
            print(f"  🆕 nuovo prodotto: {info['title']}")
            stato = "è già in vendita!" if info["available"] else "per ora è esaurito."
            send_telegram(
                f"🆕 <b>Nuovo prodotto PS5 sul sito Sony</b>\n{esc(info['title'])}\n"
                f"Da adesso lo controllo anche lui; {stato}\n{final}\n\n"
                f"Se non ti interessa, aggiungilo a \"ignorati\" in config.json."
            )

    # 5. Salvataggio.
    beat = state.get("heartbeat")
    if not beat or (now() - datetime.fromisoformat(beat)).days >= HEARTBEAT_DAYS:
        state["heartbeat"] = now().isoformat(timespec="seconds")
    if not dry:
        save_json(CACHE_PATH, cache)
        if json.dumps(state, sort_keys=True) != old_state:
            save_json(STATE_PATH, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
