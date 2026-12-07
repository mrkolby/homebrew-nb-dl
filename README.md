# nb-dl

Last ned skannede sider fra Nettbiblioteket til Nasjonalbiblioteket som PDF,
JPEG-bilder, CBZ eller OCR-behandlet Markdown. Du kan også eksportere NBs egen OCR-tekst der den er
tilgjengelig. Med standardinnstillingene lagres PDF-en i mappen du står i når
du kjører kommandoen.

## Installering

Pakken distribueres via `mrkolby/homebrew-nb-dl`, en egen Homebrew-tap
uten oppføring i `homebrew/core`.

For direkte installasjon bruker du det fulle formelnavnet.

```sh
brew install mrkolby/nb-dl/nb-dl
```

Hvis du vil bruke kortnavnet, legg til tapen og godkjenn formelen én gang.

```sh
brew tap mrkolby/nb-dl
brew trust --formula mrkolby/nb-dl/nb-dl
```

Deretter kan du installere med kortnavnet.

```sh
brew install nb-dl
```

Kjør `nb-dl --version` for å sjekke installasjonen og `nb-dl --help` for
bruksvalg. Bruk `brew upgrade nb-dl` etter at en ny versjon er publisert.
Homebrew installerer Python som avhengighet.

## Grunnleggende bruk

```text
nb-dl [VALG] LENKE_ELLER_ID [SIDER]
nb-dl [VALG] --batch-file FIL
```

```sh
nb-dl 'https://www.nb.no/items/0000004ee44611385504a9d4f0639552'
nb-dl 'https://www.nb.no/items/0000004ee44611385504a9d4f0639552' 0
nb-dl 'https://www.nb.no/items/0000004ee44611385504a9d4f0639552' 0-1 -o salten.pdf
```

Kopier lenken til selve dokumentet i NB-leseren og sett den i enkle
anførselstegn, særlig hvis den inneholder `?` eller `&`. Du kan også bruke
en lenke uten `https://`, en innlimt Markdown-lenke, en 32-tegns dokument-ID,
en URN, en lenke fra `urn.nb.no` eller en dokument- eller manifestlenke fra
NBs API. Kilde-URL-en i PDF-en og loggen bruker den kanoniske NB-lenken og
utelater søke- og sporingsparametere.

### Velg sider

Lesersidetall starter på **0**. Oppgi én side, et intervall eller en
kommaseparert liste som `0,2,5-7`. Sider du oppgir etter lenken eller med
`--pages` har forrang. Ellers velger `nb-dl` slik:

1. En lenke med `searchText` velger sider med treff i NBs OCR-indeks.
   Hver nedlastbare treffside tas med én gang, i dokumentrekkefølge.
2. En lenke med bare `?page=N` velger leserside N.
3. En dokumentlenke uten sidevalg laster ned alle tilgjengelige sider.

```sh
nb-dl 'https://www.nb.no/items/0000004ee44611385504a9d4f0639552?page=0&searchText=Fauske' --dry-run
nb-dl 'https://www.nb.no/items/0000004ee44611385504a9d4f0639552' --list-pages
```

`--dry-run` viser sidevalget og filnavnet uten å hente bilder.
`--list-pages` viser lesersidetall, manifestnummer og etikett uavhengig av
søket eller sidetallet i lenken. Ved null OCR-treff avslutter `nb-dl` uten
å laste ned sider. Søk kan mangle treff hvis siden mangler OCR eller teksten
er feiltolket. `nb-dl` varsler når NB når grensen på 1 000 tekstfragmenter,
eller når et treff ikke kan kobles til et nedlastbart bilde.

### Last ned fra en liste

Legg én NB-lenke, URN eller dokument-ID per linje i en UTF-8-fil.
Tomme linjer og linjer som begynner med `#` hoppes over. Skriv lenkene
direkte i filen uten skallanførselstegn.

```sh
nb-dl --batch-file lenker.txt --dry-run
nb-dl --batch-file lenker.txt
```

Lenkene behandles i filrekkefølge. Et sidevalg i en lenke gjelder for
den lenken, og `--pages` kan angi samme sidevalg for alle. Utdata får
vanlige filnavn i arbeidsmappen. Et eksplisitt `--output` eller
`--image-dir` kan brukes ved enkeltkjøringer.

Hvis én lenke feiler, går kommandoen videre til neste. Sammendraget viser
linjenumrene som lyktes eller feilet. Statuskoden er 6 hvis en eller flere
oppføringer feilet. Ctrl-C stopper hele listen.

### Last ned PDF og OCR fra en liste

Lagre disse to linjene i `lenker.txt`. Hver lenke velger én leserside.

```text
https://www.nb.no/items/0ae0ff20467bfdc47f51010bcb9dc8fe?page=7
https://www.nb.no/items/0000004ee44611385504a9d4f0639552?page=0
```

Kjør kommandoen fra mappen der du vil lagre filene.

```sh
nb-dl --batch-file lenker.txt --with-ocr --no-overwrites
```

Du får en PDF per lenke og en `-ocr.txt`-fil der NB tilbyr sidetekst.
Kjører du samme kommando på nytt, hoppes eksisterende filer over.
Hvis PDF-en allerede finnes og OCR-filen mangler, kan `nb-dl` fortsatt
hente OCR-teksten.

### Last ned innhold med tilgangskrav

Hvis en bilde- eller flisforespørsel til NB avvises med HTTP 401 eller 403,
kan `nb-dl` be om en innloggingscookie i en interaktiv terminal.

1. Åpne dokumentet i nettleseren mens du er innlogget.
2. Åpne utviklerverktøyenes nettverkspanel og finn en vellykket bilde- eller
   flisforespørsel til NB.
3. Kopier verdien fra forespørselens `Cookie`-header. Lim den inn i den skjulte
   terminalprompten. Du kan også lime inn hele `Cookie:`-linjen.

Kommandoen prøver én gang til med cookien. Den skriver ikke cookien til
loggen eller disken. Ved kjøring fra et skript kan du sende inn cookien via
miljøvariabelen `NB_COOKIE`. Nettleserøkten må ha tilgang til dokumentet.
Hvis bare høyoppløste fliser er utilgjengelige, kan PDF-en bruke de
tilgjengelige helsidebildene.

### Eksporter NBs egen OCR-tekst

Bruk `--with-ocr` for å lagre PDF-en og NBs tilgjengelige OCR-tekst fra samme
sideutvalg i én kjøring.

```sh
nb-dl 'https://www.nb.no/items/0ae0ff20467bfdc47f51010bcb9dc8fe' 7-8 \
  --with-ocr -o peer-gynt.pdf
```

Dette gir `peer-gynt.pdf` og `peer-gynt-ocr.txt`. Hvis OCR-teksten mangler
eller ikke kan lagres, beholder du PDF-en og får beskjed i terminalen.
For å eksportere bare teksten bruker du `--output-format nb-ocr`.

```sh
nb-dl 'https://www.nb.no/items/0ae0ff20467bfdc47f51010bcb9dc8fe' 7-8 \
  --output-format nb-ocr -o peer-gynt.txt
```

`nb-ocr` henter ALTO-tekst fra lenkene NB oppgir i dokumentets manifest og
lagrer én UTF-8-fil med en overskrift per leserside. Sidevalg og
`searchText` fungerer på samme måte som for PDF. Kommandoen trenger
verken sidebilder eller Tesseract. Bruk `--dry-run` for å se hvilke
sider som er valgt og hvor mange som har en ALTO-lenke.

Hvis en valgt side mangler brukbar OCR, oppgir `nb-dl` sidetallet og årsaken.
Den lagrer sidene som har tekst. Hvis ingen valgte sider har tilgjengelig
tekst, oppretter den ingen fil og avslutter med statuskode 6. Eksporten
bruker ALTO-lenkene som er tilgjengelige uten innlogging. Med
`--output-format markdown` kan du i stedet kjøre Tesseract lokalt på
sidebilder du har tilgang til.

[NBs veiledning om digital tekst](https://www.nb.no/tilgang/digital-tekst/)

### Filer, avbrudd og logg

Standardfilnavnet inneholder dokumenttittel, ID og valgte lesersider. Bruk
`-o` for å velge filnavn eller mappe. Når en PDF skrives, byttes en eventuell
eksisterende PDF først ut etter at den nye er ferdig.

Midlertidige bilder ligger under systemets midlertidige mappe, normalt
`$TMPDIR` på macOS. De ryddes bort etter kjøringen. Du kan velge å ta vare
på dem med `--keep-images` eller angi en mappe med `--image-dir`. Vedvarende
cache og ekstra kopi er av som standard. Ctrl-C avbryter nedlastingen.

| System | Standardlogg |
| --- | --- |
| macOS | `~/Library/Logs/nb-dl/nb-dl.jsonl` |
| Linux | `~/.local/state/nb-dl/nb-dl.jsonl` |

Loggen inneholder én JSON-post per linje, blant annet for sidehendelser,
feil og ferdige filer. For å følge loggen på macOS etter første nedlasting
kan du kjøre `tail -f ~/Library/Logs/nb-dl/nb-dl.jsonl`.

## Kommandoreferanse

### Sidevalg

| Valg | Virkning |
| --- | --- |
| `SIDER`, `--pages SIDER` | Nullbaserte lesersider, for eksempel `0,5-7`. Velg én av formene. |
| `--start-page N`, `--end-page N` | Første og siste manifest­side, fra 1. Bruk en ren dokumentlenke med disse valgene. |
| `--max-pages N` | Begrens antallet sider fra et intervall, standardvalget eller et OCR-søk. Kan ikke kombineres med `SIDER` eller `--pages`. |
| `--list-pages` | List tilgjengelige sider uten å hente bilder. |
| `--dry-run` | Vis planlagt sidevalg og utdatafil uten å hente bilder. |

### Utdata og kvalitet

| Valg | Virkning |
| --- | --- |
| `-o STI`, `--output STI` | Velg utdatafil. Bruk en mappe med `--output-format images`. |
| `--no-overwrites` | Hopp over eksisterende filer eller bildemapper. Med `--with-ocr` vurderes PDF og OCR-fil hver for seg. Hopp regnes som vellykket. |
| `--output-format FORMAT` | `pdf` (standard), `images` (JPEG-filer), `cbz`, `markdown` (lokal OCR) eller `nb-ocr` (NBs OCR som tekst). |
| `--with-ocr` | Lagre tilgjengelig NB OCR som en egen `-ocr.txt`-fil ved siden av PDF-en. |
| `--quality NIVÅ` | `highest` (standard), `balanced` eller `fast`. Påvirker hvilke bildestørrelser NB blir bedt om. |
| `--pdf-dpi DPI` | Fallback for fysisk sidestørrelse i PDF når manifestet mangler måledata. Standard er 300. |
| `--ocr-lang SPRÅK` | OCR-språk for Markdown, som `nor` (standard) eller `nor+eng`. Markdown krever Tesseract og valgte språkdata. |

### Lagring og logg

| Valg | Virkning |
| --- | --- |
| `--image-dir MAPPE` | Egen mappe for JPEG-bilder som brukes til å bygge utdata. |
| `--keep-images` | Behold bildene når `nb-dl` bruker en midlertidig bildemappe. Sluttsammendraget viser mappen. |
| `--resume` | Gjenbruk gyldige JPEG-bilder fra en tidligere kjøring, for eksempel sammen med `--image-dir`. |
| `--cache-dir MAPPE` | Slå på vedvarende cache for bilder og fliser i valgt mappe. |
| `--no-cache` | Deaktiver vedvarende cache. |
| `--log-file FIL` | Skriv JSONL-loggen til en annen fil. |
| `--downloads-dir MAPPE` | Legg en ekstra kopi av resultatet i valgt mappe. |
| `--no-downloads-copy` | Deaktiver ekstra kopi. |

### Nettverk, fremdrift og hjelp

| Valg | Virkning |
| --- | --- |
| `--timeout SEKUNDER` | Tidsgrense for en HTTP-forespørsel. Standard er 60 sekunder. |
| `--retries N` | Antall nye forsøk per nettforespørsel ved midlertidige feil. Standard er 3. Ventetiden øker mellom forsøk, med en grense på 60 sekunder per forsøk. Ved lengre `Retry-After` avslutter kommandoen forespørselen slik at den kan prøves igjen senere. |
| `--nb-cookie COOKIE` | Bruk en oppgitt cookie. Den skjulte prompten eller `NB_COOKIE` unngår å legge verdien i kommandolinjen. |
| `--progress MODUS` | `auto` (standard) og `plain` viser tekst på standardfeil. `json` skriver fremdrift som JSONL. `none` slår av fremdrift. Sammendrag og feilmeldinger vises separat. |
| `-q`, `--quiet` | Skjul fremdrift. Sluttsammendrag og feil vises fortsatt. |
| `--batch-file FIL` | Behandle én NB-lenke, URN eller dokument-ID per linje. |
| `-h`, `--help` | Vis syntaks, valg og eksempler. |
| `--version` | Vis installert versjon. |

| Statuskode | Betydning |
| --- | --- |
| `0` | Kommandoen fullførte. |
| `2` | Ugyldige kommandolinjeargumenter. |
| `6` | Kunne ikke velge sider eller fullføre nedlastingen. Meldingen forklarer årsaken. |
| `130` | Avbrutt med Ctrl-C. |

### Vanlige problemer

- **Skallet avviser lenken.** Sett hele URL-en i enkle anførselstegn.
- **Feil sidetall.** Bruk `--list-pages` og velg nummer fra kolonnen
  `reader_page`. Første side er vanligvis 0.
- **Ingen OCR-treff.** Sjekk søket i NB-leseren eller oppgi kjente sidetall direkte.
- **Tilgang avvist.** Sjekk om siden åpnes mens du er logget inn. Bruk en fersk
  cookie fra en vellykket forespørsel til NB.
- **Kan ikke skrive filen.** Sjekk mappen du står i og eventuelle stier du ga
  til `--output` og `--log-file`.

## Utvikling

Dette repoet inneholder kildekoden, Homebrew-formelen, testene og
utgivelsesskriptet. Kjør kommandoene fra roten av dette repoet med Python
3.11 eller nyere.

```sh
git clone https://github.com/mrkolby/homebrew-nb-dl.git
cd homebrew-nb-dl
python3 -m nb_dl --help
python3 -m unittest discover -s tests
```

### Test Homebrew-formelen lokalt

Generer en lokal testtap. Hvis en annen utgave av formelen allerede er
installert, bruk en separat testmaskin eller avinstaller den først.

```sh
tap_dir=$(mktemp -d /tmp/nb-dl-tap.XXXXXX)
python3 scripts/prepare_release.py --local "$tap_dir"
git -C "$tap_dir" init -q
git -C "$tap_dir" add Formula
git -C "$tap_dir" -c user.name='Local test' -c user.email='local@example.invalid' \
  commit -qm 'Test nb-dl locally'
brew tap nb-dl-local/nb-dl "$tap_dir"
brew trust --formula nb-dl-local/nb-dl/nb-dl
brew install nb-dl-local/nb-dl/nb-dl
brew test nb-dl-local/nb-dl/nb-dl
```

Behold `$tap_dir` så lenge du vil kunne installere fra testtapen.
Etter testen kan du kjøre `brew uninstall nb-dl-local/nb-dl/nb-dl` og
`brew untap nb-dl-local/nb-dl`.

### Publiser en ny versjon

Oppdater `version` i `pyproject.toml`, kjør testene og generer formelen og
kildearkivet. Arkivet ligger under `dist/`. Formelen installerer fra
GitHub-utgivelsen og kontrollerer SHA-256.

```sh
python3 -m unittest discover -s tests
python3 scripts/prepare_release.py
versjon=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
git add Formula README.md LICENSE pyproject.toml nb_dl scripts tests
git commit -m "Release nb-dl $versjon"
git tag "v$versjon"
git push origin "v$versjon"
gh release create "v$versjon" "dist/nb-dl-$versjon.tar.gz" \
  --repo mrkolby/homebrew-nb-dl --verify-tag --generate-notes
git push origin main
```

Behold gamle tagger og utgivelsesarkiver ved nye utgivelser.

- [Homebrews veiledning om egne taps](https://docs.brew.sh/How-to-Create-and-Maintain-a-Tap)
