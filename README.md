# Quality and Growth Screener

Statisk aktiescreening som rankar svenska (NASDAQ Stockholm, >1 mdr) och
amerikanska (2-50 mdr USD) bolag med två signaler:

- **Kvalitetsspread (spread)** = (ROIC − riskfri ränta) × omsättningstillväxt (3-årig CAGR)
- **Bruttovinstavkastning × tillväxt (qEV)** = tillväxt × bruttomarginal × omsättning / börsvärde = tillväxt × bruttovinst / börsvärde
- **kombinerad** = rank-summa av de två, lägre är bättre

Filter: positiv tillväxt, ROIC > riskfri ränta, positivt investerat kapital.
Svenska bolag: minst 100 MSEK omsättning.

## Arkitektur

    GitHub Actions (månadscron) -> scripts/screen.py + scripts/backtest.py
        -> data.json + backtest.json -> GitHub Pages (index.html)

Data hämtas en gång per månad från Yahoo Finance (inofficiellt API) och committas
till repot. Sidan är ren HTML/JS och läser data.json (screening) och
backtest.json (månadsrotation). Kostnad: 0 kr.

## Backtesten (fliken "Backtest")

Månadsrotation: vid varje månadsskifte rankas universumet på nytt (börsvärde
uppdateras, fundament från senaste tillgängliga räkenskapsår, tillgängligt från
april året därpå), topp-n hålls en månad och roteras. n = 2..20 visas med
totalavkastning, CAGR, träffsäkerhet, maxnedgång, ekvitorkurva mot universum och
index, samt komplett månadshistorik: vilka aktier som köptes och såldes.

Perioden begränsas av Yahoo:s fundamenthistorik (ca 3 räkenskapsår), vilket vid
skrivandet ger 31 rotationer (2024-04 till 2026-10). Fler år kräver Börsdata
eller annan källa med längre historik.

## Kom igång

1. Skapa ett nytt GitHub-repo och ladda upp allt i denna mapp.
2. Settings -> Actions -> tillåt workflows. Den första körningen kan du trigga
   manuellt: Actions -> Monthly screening refresh -> Run workflow.
3. Settings -> Pages -> Deploy from branch -> main / (root). Public URL: https://<användarnamn>.github.io/<repo>/
4. Ändra inte data.json manuellt, nästa körning skriver över den.

## Kör lokalt

    python scripts/screen.py            # hämtar färsk data, skriver data.json (ca 20-40 min)
    python -m http.server 8000          # öppna http://localhost:8000

Stdlib only, inga pip-beroenden.

## Kända begränsningar (vara ärlig mot dig själv när du läser listorna)

- SE- och US-universumen mäter olika storleksdjup: SE är alla STO-bolag över
  1 mdr SEK (inklusive småbolag), US är midcaps 2-50 mdr USD. Jämför
  kolumner inom marknaden, inte mellan marknaderna.
- En bruten universumhämtning (pagineringsfel) kan tyst krympa urvalet.
  backtest.py avbryter därför om poolen ligger under MIN_UNIVERSE
  (SE 300, US 500).

- Yahoo-data är inofficiell och innehåller fel, särskilt för små bolag.
- Ingen survivorship-hantering: universumet är dagens, döda bolag saknas.
- EV approximeras med börsvärde (skulder ej i hosting-versionen).
- Ingen transaktionskostnad, ingen likviditetsviktning: topp-listan domineras
  ofta av små bolag med extremvärden i datan. Detta är ett screeningverktyg,
  inte en köplista.
