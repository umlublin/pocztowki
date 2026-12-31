# Repozytorium pocztówek

[Demo](https://pocztowki.online/)

## Uruchomienie lokalne

Z katalogu repozytorium, na Pythonie 3.10 lub nowszym:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
DEMO_ROOT="$(mktemp -d)/pocztowki"
.venv/bin/python demo_data.py "$DEMO_ROOT"
DATA_ROOT="$DEMO_ROOT" .venv/bin/python server.py
```

Katalog będzie dostępny pod `http://localhost:5000`. Skrypt tworzy przykładową bazę z 12 wydaniami i dwoma obrazami JPEG w nowym katalogu. Do publicznego przeglądania nie trzeba konfigurować Auth0. Aplikacja korzysta z modułu `sqlite3` dostarczanego z Pythonem i nie wymaga funkcji `concat()` dostępnej dopiero w nowszych wydaniach SQLite. Wersję biblioteki można odczytać przez `.venv/bin/python -c "import sqlite3; print(sqlite3.sqlite_version)"`.

| Ustawienie środowiska lub `.env` | Zastosowanie |
| --- | --- |
| `DATA_ROOT` | Katalog zawierający `instance/pocztowki.db` oraz `images/`. Domyślnie bieżący katalog roboczy. |
| `LOG_ROOT` | Istniejący katalog na log aplikacji, domyślnie bieżący katalog roboczy. |
| `MY_URL` | Bazowy URL, np. `http://localhost:5000`. Zarejestruj w Auth0 adres powrotu `http://localhost:5000/callback` i adres po wylogowaniu `http://localhost:5000/`. |
| `AUTH0_DOMAIN`, `AUTH0_CLIENT_ID`, `AUTH0_CLIENT_SECRET`, `APP_SECRET_KEY` | Konfiguracja Auth0 oraz sekret sesji Flask. `AUTH0_DOMAIN` to nazwa hosta bez protokołu. |
| `ADMIN_SID`, `ADMIN_SID_BACKUP` | Identyfikatory `sub` użytkowników dopuszczonych do edycji. |

Miniatury w `images/thumbnails/` są odtwarzalne. Aplikacja używa osobnej wersji miniatury po zmianie pliku źródłowego. Starsze wersje można usunąć podczas postoju aplikacji.

## Eksport schematu aktualnej bazy

Z katalogu repozytorium uruchom na maszynie mającej dostęp do właściwej bazy:

```sh
python3 export_schema.py /sciezka/do/instance/pocztowki.db schema.sql
```

Skrypt otwiera bazę wyłącznie do odczytu. Zapisuje definicje tabel (z kolumnami
i ograniczeniami), indeksów, widoków i wyzwalaczy; pomija rekordy i wewnętrzne
obiekty `sqlite_*`. Nie nadpisuje istniejącego pliku wyjściowego.
Definicje SQL mogą zawierać komentarze i wartości domyślne — sprawdź plik przed
udostępnieniem. Udostępnij wygenerowany `schema.sql` w czacie lub dodaj go do
repozytorium, aby można było sprawdzić rzeczywisty schemat, w tym pole `aliases`.
Eksport bazy demonstracyjnej opisuje tylko bazę demonstracyjną.

## Testy automatyczne

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Testy tworzą osobny katalog tymczasowy i obejmują stronicowanie, filtry, sąsiadów wydania, uprawnienia, transakcję edycji oraz tworzenie i odświeżanie miniatur. Sesje są ustawiane przez klienta testowego Flask.

## Zakres katalogowania

### Fotografowie

Odnośnik „Fotografowie” w nawigacji prowadzi do publicznej listy `/photographers`,
z wyszukiwaniem po nazwisku lub aliasie. Nazwisko prowadzi do listy „Wzory” z filtrem fotografa.
Administrator może edytować imię i nazwisko (`autor_nazwa`), nazwę widoczną na
pocztówce (`alias`), daty urodzenia i śmierci (`autor_lata`, tekst pozwalający także
na daty niepełne) oraz internetowy link do biogramu (`autor_url`, HTTP/HTTPS).
Pola poza imieniem i nazwiskiem są opcjonalne. Zmiana dotyczy istniejącego rekordu
w tabeli `autorzy`, więc zachowuje powiązania z pocztówkami. Po zapisie formularz
wraca do listy z poprzednim wyszukiwaniem. Licznik przy nazwisku pokazuje liczbę
różnych wzorów z przynajmniej jednym wydaniem. Administrator może usunąć fotografa tylko przy zerowym liczniku.
Wzory bez wydań pozostają wtedy w bazie bez przypisanego autora.

Nowe dane demonstracyjne zawierają już kolumnę `alias`. Dla istniejącej bazy
zatrzymaj aplikację, wykonaj kopię zapasową pliku bazy i uruchom jednorazowo:

```sh
.venv/bin/python migrate_authors.py /sciezka/do/instance/pocztowki.db
```

Migracja dodaje brakującą kolumnę `alias TEXT` bez zmiany istniejących rekordów.
Można ją bezpiecznie powtórzyć. Wykonaj ją przed wejściem na nową listę fotografów.

### Miejscowości

Lista `/towns` pokazuje liczbę różnych wzorów z przynajmniej jednym wydaniem przy każdej miejscowości. Kliknięcie nazwy otwiera listę „Wzory” z filtrem miejscowości. Wyszukiwarka obejmuje nazwę główną i alternatywne nazwy z pola `miasta.aliases`, bez rozróżniania wielkości liter.

Administrator może dodać miejscowość, zmienić jej nazwę i wpisać dawne nazwy, warianty pisowni lub skróty oddzielone przecinkami. Jeśli kolumny `aliases` brakuje, aplikacja doda ją przy pierwszym zapisie tego pola. Usunięcie jest możliwe tylko przy zerowej liczbie pocztówek. Wzory bez wydań pozostają w bazie bez przypisanej miejscowości.

### Serie

Na stronie „Serie” (`/publishers`) można wyszukać serię po ID do importu, numerze lub nazwie. Licznik przy nazwie pokazuje liczbę wydań, a nazwa prowadzi do przefiltrowanego katalogu. Kolumna „Daty skrajne” pokazuje zakres lat lub jedyną znaną datę.

Administrator może dodać serię, zmienić jej dane i opcjonalnie podać rok początkowy i końcowy w osobnych polach. ID do importu (`wydawca_id`) jest tekstem wykorzystywanym podczas importu i filtrowania. Zmiana ID aktualizuje powiązane wzory. Numer serii (`wydawca_key`) zachowuje pisownię z pocztówki. Na przykład przy ID `007`, numerze serii `P. 07` i wzorze `12` import używa `007-12`, a katalog pokazuje `P. 07-12`.

Usunięcie serii jest dostępne wyłącznie przy zerowej liczbie wydań. Wzory bez wydań pozostają w bazie bez przypisanej serii. Jeśli w tabeli `wydawcy` brakuje kolumn dat skrajnych, aplikacja doda je przy pierwszym zapisie formularza.

### Wzory

Po zalogowaniu na stronie „Wzory” czerwona ramka oznacza wydanie, dla którego istnieje inne wydanie z identycznym numerem, nakładem, pełnym oznaczeniem cenzury, numerem zamówienia i rokiem. Porównanie działa tak jak przy imporcie i obejmuje cały katalog. Pasujące wydania są widoczne również poza limitem pięciu kafelków. Link „Porównaj” otwiera drugie wydanie w nowej karcie.

Administrator może wybrać „Usuń duplikat”. Po potwierdzeniu serwer ponownie porównuje wskazaną parę w transakcji. Usuwa tylko wybrane wydanie. Wzór, pliki skanów i drugie wydanie pozostają bez zmian.

### Pocztówki

Administrator może edytować istniejące wydanie i jego wzór, w tym nakład, tekstowe oznaczenie cenzury, numer cenzury ze słownika i numer wzoru. Zmiana numeru wzoru obejmuje wszystkie jego wydania. Przyciski „Dodaj miasto”, „Dodaj autora” i „Dodaj serię” zapisują wpis słownikowy od razu i wybierają go w formularzu. Przypisanie do wzoru następuje po zapisaniu pocztówki. Nazwy różniące się tylko wielkością liter zwracają istniejący wpis. Przy dodawaniu serii podaj też ID do importu i numer serii.

Lista pozwala filtrować po roku, numerze cenzury i pełnej nazwie tagu. Wielkość liter w tagu nie ma znaczenia. Aby dodać tag do wyszukiwarki i formularza edycji, dopisz go do listy `AVAILABLE_TAGS` w pliku `server.py` i uruchom aplikację ponownie.

### Automatyczny import pocztówek

Po zalogowaniu jako administrator wybierz **Moje konto → Tokeny importu** i podaj nazwę integracji. Skopiuj token od razu do magazynu sekretów. W skrypcie udostępnij go jako zmienną środowiskową `POCZTOWKI_TOKEN`. Ustaw `MY_URL` na adres aplikacji z HTTPS bez ukośnika na końcu.

```bash
curl --fail-with-body \
  -H "Authorization: Bearer $POCZTOWKI_TOKEN" \
  -F "files=@prl_1337 Fragment parku.jpg" \
  -F "files=@prl_1338 27-6 5k A-43 +Puławy @E.Hartwig.jpg" \
  "$MY_URL/api/cards/import"
```

Wyślij pary plików JPG w polach `files`. Serwer sortuje skany według numeru w nazwie i łączy kolejne dwa jako awers i rewers. Dostosuj ID serii do importu, znak cenzury, miejscowość i podpis autora do wpisów w bazie.

Serwer pomija duplikaty, także w tej samej paczce. Porównuje łącznie numer wydania, nakład, pełne oznaczenie cenzury, numer zamówienia i rok wydania. Pusty nakład lub rok traktuje jak 0. Opis wzoru, autor, miejscowość i tagi nie wpływają na porównanie. Serwer nie zapisuje skanów duplikatu ani nie zmienia istniejącego wydania.

Jeśli dodano przynajmniej jedno wydanie, odpowiedź ma status HTTP 201. Jeśli wszystkie pary były duplikatami, serwer zwraca HTTP 200 i pustą listę `wydania`. Pole `wydania` zawiera wyłącznie ID nowych wydań, a `warnings` zawiera ostrzeżenia dla pominiętych par. Dla każdej takiej pary `wydanie_id` wskazuje istniejący rekord. Przykład odpowiedzi dla paczki z jednym nowym wydaniem i jednym duplikatem:

```json
{
  "wydania": [124],
  "warnings": [
    {
      "code": "duplicate",
      "wydanie_id": 87,
      "wydanie_numer": "27-6",
      "awers": "prl_1337 Fragment parku.jpg",
      "rewers": "prl_1338 27-6 5k A-43 +Puławy @E.Hartwig.jpg"
    }
  ]
}
```

Skrypt `local_import.py` korzysta ze zmiennych `IMPORT_PATH` (katalog ze skanami), `MY_TOKEN` i `MY_URL`. Wysyła po jednej parze. Przy duplikacie wypisuje ostrzeżenie i zapisuje istniejący identyfikator w polu `id` lokalnego pliku JSON.

Token działa tylko dla `POST /api/cards/import` przez 90 dni i wymaga zachowania uprawnień administratora przez właściciela. Możesz go wcześniej unieważnić na stronie tokenów. Tabela `import_tokens` powstaje automatycznie w bazie SQLite. Zawiera skróty SHA-256 tokenów. Nie wpisuj tokenu do adresu URL ani do repozytorium.
