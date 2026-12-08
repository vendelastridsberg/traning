# Träning – min träningsdashboard

Hämtar min data från Garmin Connect (officiella Personal API) varje timme kl. 05–23, räknar fram belastning och återhämtning och visar allt på en sida via GitHub Pages.

**Datan är krypterad.** Repot och sidan är publika, men datafilen är krypterad (AES-256) med mitt lösenord och låses upp i webbläsaren. Garmin-nyckeln ligger som hemlig nyckel i GitHub och syns aldrig. Skriptet skriver aldrig ut några värden i Actions-loggen.

## Engångsinställning

1. **Secrets:** Settings → Secrets and variables → Actions → New repository secret
   - `DATA_PASSWORD`: lösenordet jag låser upp sidan med (långt och unikt)
   - `GARMIN_API_KEY`: från connect.garmin.com (webben) → Inställningar → Personal API Key. Utan den visas exempeldata.
   - `TP_ICAL_URL` (valfri): kalenderlänken från TrainingPeaks (Settings → Calendar sync / iCal). Kräver TrainingPeaks Premium. Ger planerade pass och veckoöversikt planerat mot genomfört.
2. **Pages:** Settings → Pages → Source: **GitHub Actions**
3. **Kör:** Actions → "Uppdatera träningsdata" → Run workflow
4. Öppna sidan (länken under Settings → Pages), lås upp och lägg den på hemskärmen (Dela → Lägg till på hemskärmen).

## Bra att veta

- **Hämta nu:** knappen på sidan öppnar workflowen. Tryck "Run workflow", så är datan uppdaterad efter ett par minuter.
- **Nyckeln går ut** efter 30/90/180/365 dagar (det du valde). Garmin mejlar en vecka innan. Skapa då en ny och byt värdet på `GARMIN_API_KEY`.
- **Byta lösenord:** ändra `DATA_PASSWORD` och kör workflowen.
- **Om Garmin strular** avbryts körningen och den senaste fungerande versionen ligger kvar.
- **Belastning:** Garmins träningsbelastning per pass. Fitness (CTL, 42 dagar), Trötthet (ATL, 7 dagar), Form (TSB = CTL − ATL).

Filer: `scripts/fetch.py` (hämtning och beräkningar), `site/index.html` (sidan), `.github/workflows/update.yml` (schemat).
