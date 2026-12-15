# Monitor Sony PS5

> ⚠️ **Attenzione:** usare GitHub Actions per tenere acceso questo monitor 24 ore su 24 ha fatto segnalare l'account come spam (dicembre 2026). Questa copia è conservata solo come archivio.

Controlla il negozio ufficiale Sony (playstation.com/it-it) **ogni 20–30 secondi**, e **ogni 10–15 secondi dalle 8:30 alle 10:30** (ora italiana), la fascia in cui finora sono avvenuti tutti i restock. Manda un messaggio Telegram quando una PS5 torna acquistabile.

## Prodotti controllati

Quelli in `"prodotti"` dentro `config.json`:
- PS5 1TB (con lettore)
- PS5 1TB + 2 DualSense
- PS5 Digital 825 GB
- PS5 Digital 825 GB + 2 DualSense
- PS5 Pro

Gli altri prodotti presenti oggi sul sito (vecchi modelli "slim", bundle con giochi, edizioni limitate) sono in `"ignorati"`.

**Prodotti nuovi:** ogni 10 minuti il monitor legge il catalogo Sony, e a ogni giro guarda i link nelle pagine prodotto. Se compare una PS5 che non è né tra i prodotti né tra gli ignorati, ti manda **🆕 Nuovo prodotto** e da quel momento controlla anche quella. Se non ti interessa, copiala in `"ignorati"`.

## Messaggi che ricevi

- **🟢 Disponibile**: modello, prezzo e link. Parte solo se il prodotto risulta acquistabile anche 5 secondi dopo, così i falsi allarmi momentanei vengono scartati.
- **🔴 Di nuovo esaurita**: con la durata del restock. I restock Sony arrivano a ondate (il pulsante passa più volte da acquistabile a esaurito per qualche minuto): il 🔴 parte solo dopo **3 minuti di fila** da esaurito, e se nel frattempo torna acquistabile non ricevi un altro 🟢.
- **🆕 Nuovo prodotto** sul sito Sony.
- **⚠️ Il sito Sony non risponde** dopo circa 6 minuti di errori di fila; poi **✅** quando torna a funzionare.

## Come capisce se è disponibile

Legge **solo il pulsante d'acquisto**: se mostra il prezzo il prodotto si può comprare, se dice "Non disponibile per l'acquisto" è esaurito. Altri dati della pagina sono inaffidabili:
- il campo "InStock" dice disponibile anche quando è esaurito;
- la frase "Scorte attualmente esaurite" fa parte della descrizione e resta anche durante un restock.

## Setup

1. Su github.com crea un nuovo repository **pubblico** (es. `MonitorSony`).
2. **Add file → Upload files**: carica `monitor.py`, `config.json`, `README.md`.
3. **Add file → Create new file**: come nome scrivi `.github/workflows/monitor.yml`, incolla il contenuto del file e premi **Commit changes**.
4. **Settings → Secrets and variables → Actions → New repository secret**: `TELEGRAM_BOT_TOKEN` e `TELEGRAM_CHAT_ID` (gli stessi dell'altro monitor vanno benissimo).
5. **Actions → Monitor Sony PS5 → Run workflow**, spuntando "Invia una notifica di prova su Telegram".

Da lì in poi ogni esecuzione dura circa 5 ore e 40 minuti e, prima di chiudersi, avvia da sola la successiva.

## Personalizzare

- **Velocità**: `PAUSA_SECONDI` (resto del giorno), `PAUSA_MATTINA`, `MATTINA_DALLE` e `MATTINA_ALLE` in `.github/workflows/monitor.yml`. Se Sony iniziasse a bloccare le richieste (ti arriva ⚠️), alzala a 45–60.
- **Aggiungere un prodotto**: spostalo da `"ignorati"` a `"prodotti"`.
- **Catalogo**: `controlla_catalogo_ogni_minuti` in `config.json`.

## Provarlo sul Mac

```bash
SSL_CERT_FILE=/etc/ssl/cert.pem DRY_RUN=1 python3 monitor.py
```
