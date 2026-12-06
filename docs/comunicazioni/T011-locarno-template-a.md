# T011 · Comunicazione Formale alla Città di Locarno (Template A · Risolve C-02)

- **Stato:** Bozza pronta per invio umano (spuntare `T011` in `docs/spec/14-tasks-build-roadmap.md` solo dopo spedizione effettiva).
- **Destinatario:** Segretario comunale / Cancelleria comunale e Servizio Finanze della Città di Locarno (`Piazza Grande 18, 6600 Locarno` · `cancelleria@locarno.ch` / `finanze@locarno.ch`).
- **Motivo tecnico:** `www.locarno.ch/robots.txt` dichiara `Disallow: /files/`. Nel rispetto assoluto del Guardrail `C-02`, `LocarnoConnector` indicizza solo metadati HTML e non scarica mai PDF da `/files/`.

---

## Testo Email Pronto all'Invio

**Oggetto:** Osservatorio civico Finanze Comunali del Locarnese (MCA2) – Richiesta permesso di accesso tecnico ai fascicoli contabili pubblici (`/files/`) o fornitura export strutturato

Gentile Segretario comunale,
Spettabile Cancelleria comunale e Servizio Finanze della Città di Locarno,

sto realizzando l'**Osservatorio delle Finanze Comunali del Locarnese (OFCL)**, un portale civico pubblico, gratuito e senza scopo di lucro dedicato alla consultazione trasparente e comparata dei conti Preventivi e Consuntivi secondo il modello MCA2 dei 19 Comuni del Distretto di Locarno, con open data scaricabili per cittadini, consiglieri comunali, ricercatori e giornalisti.

Nel pieno rispetto delle direttive tecniche dei portali istituzionali, abbiamo rilevato che il file `robots.txt` del portale `www.locarno.ch` include la regola generica `Disallow: /files/`, cartella nella quale risiedono anche i PDF pubblici dei Preventivi, dei Consuntivi e dei Messaggi Municipali già pubblicati sul sito. Per correttezza deontologica, il nostro sistema automatizzato si astiene rigorosamente dallo scaricare qualsiasi file soggetto a tale direttiva.

Con la presente Vi chiediamo cortesemente:

1. l'autorizzazione ad acquisire periodicamente (con frequenza massima settimanale — ogni lunedì alle 04:00 CET — crawl-delay cautelativo di 10s e carico trascurabile) i soli fascicoli PDF pubblici di Preventivo, Consuntivo, Piano Finanziario e Messaggi Municipali finanziari esposti nelle sezioni `/it/finanze` e `/it/messaggi-municipali` (eventualmente tramite whitelist del nostro User-Agent identificato `OFCL-Bot/1.0`);
2. in alternativa o a complemento, qualora il Vostro sistema gestionale lo consenta agevolmente, la possibilità di ricevere o scaricare l'esportazione tabellare (CSV/Excel/XML MCA2) dei conti approvati dal Consiglio comunale per gli esercizi **2022–2026** (inclusi gli allegati ex art. 22 RGFCC e i conti degli enti autonomi LEA e Istituto San Carlo).

Ogni dato pubblicato riporta il rinvio diretto alla pagina esatta del documento ufficiale della Città e l'avvertenza ex art. 192 LOC. Tutti i fascicoli contenenti dati personali (nLPD/LPDP) sono esclusi preventivamente. Resto volentieri a disposizione per presentarVi in anteprima la scheda dedicata alla Città di Locarno.

Con i migliori saluti,

**[Nome Cognome]**
Osservatorio Finanze Comunali del Locarnese (OFCL)
**[Email / Telefono / URL progetto]**
