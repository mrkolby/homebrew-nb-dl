# nb-dl

Last ned skannede sider fra Nettbiblioteket som PDF, JPEG-bilder, CBZ eller
OCR-behandlet Markdown. Med standardinnstillingene lagres PDF-en i mappen du
står i når du kjører kommandoen.

## Installering

Pakken distribueres via `mrkolby/homebrew-nb-dl`, en egen Homebrew-tap
uten oppføring i `homebrew/core`.

```sh
brew install mrkolby/nb-dl/nb-dl
nb-dl --version
nb-dl --help
```

Bruk `brew upgrade mrkolby/nb-dl/nb-dl` etter at en ny versjon er publisert.
Homebrew installerer Python som avhengighet.

## Grunnleggende bruk

```text
nb-dl [VALG] LENKE_ELLER_ID [SIDER]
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
| `--output-format FORMAT` | `pdf` (standard), `images` (JPEG-filer), `cbz` eller `markdown`. |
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
| `--retries N` | Antall nye forsøk per bildeadresse ved midlertidige feil. Standard er 3. |
| `--nb-cookie COOKIE` | Bruk en oppgitt cookie. Den skjulte prompten eller `NB_COOKIE` unngår å legge verdien i kommandolinjen. |
| `--progress MODUS` | `auto` (standard) og `plain` viser tekst på standardfeil. `json` skriver fremdrift som JSONL. `none` slår av fremdrift. Sammendrag og feilmeldinger vises separat. |
| `-q`, `--quiet` | Skjul fremdrift. Sluttsammendrag og feil vises fortsatt. |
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

## Vedlikehold av Homebrew-tapen

Kjør kommandoene i denne delen fra kildekatalogen `nbno-skills`.

### Test lokalt før publisering

```sh
versjon=0.3.6
tap_dir=$(mktemp -d /tmp/nb-dl-tap.XXXXXX)
python3 homebrew-tap/prepare.py "$tap_dir" "$versjon" --local
git -C "$tap_dir" init -q
git -C "$tap_dir" add Formula README.md LICENSE
git -C "$tap_dir" -c user.name='Local test' -c user.email='local@example.invalid' \
  commit -qm 'Test nb-dl locally'
brew tap nb-dl-local/nb-dl "$tap_dir"
brew trust --formula nb-dl-local/nb-dl/nb-dl
brew install nb-dl-local/nb-dl/nb-dl
brew test nb-dl-local/nb-dl/nb-dl
nb-dl --version
```

Behold `$tap_dir` så lenge du vil kunne installere fra den lokale tapen.
Når testen er ferdig kan du avinstallere testpakken med
`brew uninstall nb-dl-local/nb-dl/nb-dl` og fjerne tapen med
`brew untap nb-dl-local/nb-dl`.

Kjør regresjonstestene med
`PYTHONPATH=plugins/nb-archive-downloader/src python3 -m unittest discover -s homebrew-tap/tests`.

### Klargjør en GitHub-utgivelse

Klon `mrkolby/homebrew-nb-dl` ved siden av `nbno-skills` og velg et ledig
versjonsnummer. Skriptet klargjør formelen, dokumentasjonen, Python-modulene
og kildearkivet. Formelen peker på arkivet i GitHub-utgivelsen og verifiserer
SHA-256.

```sh
versjon=0.3.6
python3 homebrew-tap/prepare.py ../homebrew-nb-dl \
  https://github.com/mrkolby/homebrew-nb-dl.git "$versjon"
git -C ../homebrew-nb-dl add Formula/nb-dl.rb README.md LICENSE nb_archive_downloader
git -C ../homebrew-nb-dl commit -m "Release nb-dl $versjon"
git -C ../homebrew-nb-dl tag "v$versjon"
git -C ../homebrew-nb-dl push origin HEAD "v$versjon"
gh release create "v$versjon" "../homebrew-nb-dl/nb-dl-$versjon.tar.gz" \
  --repo mrkolby/homebrew-nb-dl --verify-tag --generate-notes
```

La gamle tagger og utgivelsesarkiver ligge når du publiserer en ny versjon.

- [Homebrews veiledning om egne taps](https://docs.brew.sh/How-to-Create-and-Maintain-a-Tap)
