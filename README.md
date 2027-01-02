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
| `ADMIN_SID`, `ADMIN_SID_BACKUP` | Identyfikatory `sub` głównych administratorów katalogu. |

Miniatury w `images/thumbnails/` są odtwarzalne. Aplikacja używa osobnej wersji miniatury po zmianie pliku źródłowego. Starsze wersje można usunąć podczas postoju aplikacji.

### Instalacja obsługi mapy

Mapa i jej testy integracyjne wymagają Pythona z obsługą rozszerzeń SQLite oraz systemowego modułu SpatiaLite. W Debianie i Ubuntu zainstaluj go na serwerze aplikacji przed wdrożeniem.

```sh
sudo apt install libsqlite3-mod-spatialite
```

Przed aktualizacją wykonaj kopię bazy. Pierwsze wywołanie `/api/mapa` tworzy w transakcji metadane SpatiaLite, tabelę `wzor_geometria` oraz indeksy przestrzenne RTree. Kolumna `punkt` przechowuje pozycję aparatu (POINT), a `widok` opcjonalne pole widzenia (POLYGON). Obie używają WGS84 (EPSG 4326). Bez modułu API mapy zwróci 503, a pozostałe strony katalogu pozostaną dostępne.

## Moje konto

Po zalogowaniu kliknij swój login w menu „Moje konto”, aby otworzyć własny profil (`/profile`). Zobaczysz rolę w katalogu, dostawcę tożsamości i pola przekazane przez Auth0 przy ostatnim logowaniu (`openid profile email`). Nazwy pól są widoczne również w oryginale. Zakres danych zależy od dostawcy i konfiguracji Auth0.

Logowanie prowadzi przez Auth0 do Google (połączenie `google-oauth2`). Zdjęcie z pola `picture` pojawia się obok loginu i w profilu. Czasy `iat` i `exp` są podane w strefie Europe/Warsaw. Profil pomija `nonce`, `sid` i tokeny logowania.

Tabela `users` przechowuje lokalny identyfikator `user_id`, unikalny identyfikator konta Auth0 `sub`, nazwę i e-mail. Aplikacja aktualizuje dane przy logowaniu. Zmiana adresu e-mail nie zmienia uprawnień. Starsze sesje trafiają do tabeli przy pierwszym użyciu konta po aktualizacji.

## Administratorzy źródeł

1. Osoba, której chcesz przyznać uprawnienia, musi się wcześniej zalogować.
2. Jako główny administrator otwórz **Źródła → Edytuj** i wybierz konto w polu **Administrator źródła**. Wybór „Bez administratora” odbiera uprawnienia do tego źródła.
3. Administrator źródła może przeciągać pliki na listę pocztówek lub używać własnych tokenów importu. Przy kilku źródłach domyślnie wybrane jest to o najniższym ID. Można je zmienić na liście lub przekazać w polu formularza `zrodlo_id` w API. Kod `&Nazwa_źródła` w nazwie rewersu ma pierwszeństwo. Próba importu do cudzego źródła wycofuje całą paczkę.
4. Administrator źródła może edytować i kadrować tylko własne wydania w aktualnie zarządzanych źródłach. Dane wzoru może zmienić, jeśli ma prawo edycji wszystkich jego wydań. Zmiana źródła istniejącego wydania, zarządzanie słownikami i usuwanie duplikatów należą do głównego administratora. Usunięcie duplikatu pozostawia wzór w katalogu.

## Metadane wydania

Import zapisuje datę dodania w UTC (`added_at`) oraz konto użytkownika lub właściciela tokenu (`added_by`). W widoku pocztówki data jest podana w czasie polskim. Osobę dodającą widzi tylko ona sama i główny administrator. Dla wcześniejszych wydań oba pola pozostają puste.

Publiczny licznik `visits` zaczyna się od zera. Przeglądarka zgłasza otwarcie wydania po wyświetleniu jego danych, również przy przejściu strzałkami. Pomija odświeżenia i ponowne pobranie danych po zapisie. Serwer wyklucza głównych administratorów i osobę, która dodała wydanie. Powrót do wydania po obejrzeniu innego liczy się jako kolejna wizyta.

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
Jeśli baza ma już mapę, eksport wymaga modułu SpatiaLite i pomija obiekty generowane przez `map_data.create_map_schema`. Powstaną ponownie przy pierwszym użyciu mapy. Eksport schematu nie jest kopią danych.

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

### Źródła

Każde wydanie ma własne źródło. Przy pierwszym połączeniu po aktualizacji aplikacja tworzy brakujące tabele `zrodla` i `users`, dodaje metadane wydań, a wydania bez źródła przypisuje do źródła nr 1 „Kolekcja prywatna” (https://pocztowki.online). Migrację można też wykonać przed uruchomieniem serwera poleceniem `python migrate_sources.py instance/pocztowki.db`. Ponowne uruchomienie zachowuje przypisania.

Na stronie „Źródła” (`/sources`) liczba wydań prowadzi do przefiltrowanej listy pocztówek. Administrator może dodawać i edytować źródła oraz usuwać te, do których nie przypisano żadnego wydania. Źródło nr 1 jest chronione przed usunięciem. Źródło wydania można zmienić w edycji pocztówki.

Aby zaimportować egzemplarz z muzeum, dodaj źródło „Muzeum Narodowe” i skopiuj jego kod z listy do nazwy rewersu.

```text
st1001 Deutsches Haus.jpg
st1002 STENG-87414-gM1 %1942 &Muzeum_Narodowe.jpg
```

Kod powstaje z nazwy źródła. Spacje i znaki interpunkcyjne między słowami zastępuje podkreślenie. Wielkość liter nie ma znaczenia. Zmiana nazwy może zmienić kod do kolejnych importów. U głównego administratora domyślnym źródłem jest kolekcja prywatna. Nieznany kod, samo `&` lub kilka kodów na jednym rewersie powoduje wycofanie całej paczki.

W „Kompletności” czerwona ramka oznacza wzór występujący wyłącznie w źródłach zewnętrznych. „Statystyka” podaje sumy dla całego katalogu, a poniżej liczbę wydań z innych źródeł i liczbę ich unikalnych wzorów. Wzór występujący również w kolekcji prywatnej wlicza się do tej drugiej grupy raz.

### Wzory

Po zalogowaniu na stronie „Wzory” czerwona ramka oznacza wydanie, dla którego istnieje inne wydanie z tego samego źródła z identycznym numerem, nakładem, pełnym oznaczeniem cenzury, numerem zamówienia i rokiem. Porównanie obejmuje cały katalog, także egzemplarze z korespondencją. Przed usunięciem sprawdź rewersy i opisy. Pasujące wydania są widoczne również poza limitem pięciu kafelków. Link „Porównaj” otwiera drugie wydanie w nowej karcie.

Administrator może wybrać „Usuń duplikat”. Po potwierdzeniu serwer ponownie porównuje wskazaną parę w transakcji. Usuwa tylko wybrane wydanie. Wzór, pliki skanów i drugie wydanie pozostają bez zmian.

### Mapa wzorów

Na liście **Wzory** wiersz „Lokalizacja” zawiera pinezkę prowadzącą do mapy. Przy kilku miejscach widać też ich liczbę. Gdy nie ma jeszcze punktów, osoba z prawem edycji może kliknąć **dodaj**, a pozostali widzą „brak”. Do mapy można też przejść z widoku pocztówki. W „Statystyce” każdy wzór z co najmniej jedną lokalizacją liczy się jako jedno zdjęcie z lokalizacją.

Zmiany dotyczą wszystkich wydań wzoru. Zapisywać może główny administrator lub administrator źródła z prawem do edycji każdego wydania tego wzoru.

1. Kliknij miejsce wykonania zdjęcia. Położenie możesz poprawić, przeciągając znacznik lub wpisując współrzędne.
2. Opcjonalnie wybierz **Wskaż kierunek** i kliknij fotografowany obiekt. Aplikacja wyznaczy azymut od północy zgodnie z ruchem wskazówek zegara i odległość. Przeciągnij okrągły uchwyt na łuku stożka, aby zmienić kierunek i zasięg bez przesuwania aparatu. Kwadratowe uchwyty na końcach łuku oraz suwak w panelu zmieniają sam kąt widzenia. W formularzu możesz też wpisać azymut, kąt widzenia (1–180°) i zasięg (1–50 000 m). Aby pozostawić sam punkt, wyczyść azymut.
3. Dla kolejnego ujęcia wybierz **Dodaj miejsce wykonania zdjęcia**. Każde może mieć osobny opis. Numerowane przyciski przełączają ujęcia. Na końcu kliknij **Zapisz lokalizacje**.

Kliknij miniaturę na mapie lub liście, by otworzyć zdjęcie na pełnym ekranie. Kliknij ponownie, wybierz × lub naciśnij Esc, aby wrócić do tego samego widoku bez utraty zmian.

W trybie **Mapa → Do oznaczenia** administrator widzi tylko wzory bez lokalizacji, które ma prawo edytować. Można ograniczyć listę np. do miejscowości i serii, kliknąć nazwę dowolnego wzoru lub zacząć od pierwszego wzoru. Po kliknięciu miejsca na mapie użyj **Zapisz i przejdź dalej**. Wzór znika z kolejki, a następny otwiera się z zachowaniem filtrów. **Pomiń** pozostawia wzór na liście.

Gdy wzór nie ma punktów, mapa otwiera się na przypisanej miejscowości, a w razie jej braku na miejscowości domyślnej. Wyśrodkowanie mapy nie zapisuje lokalizacji. Dla miejscowości spoza wykazu aplikacja wykorzystuje średnie współrzędne ujęć innych wzorów z tej samej miejscowości. Jeśli to niemożliwe, próbuje miejscowości domyślnej, a w ostateczności pokazuje całą Polskę.

Wykaz `data/geonames-pl.tsv` zawiera orientacyjne środki polskich miejscowości z [GeoNames](https://www.geonames.org/) na licencji [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Z danych `cities500` pakietu `geonamescache` 3.0.2 wybrano nazwy i współrzędne dla Polski. Przy identycznej nazwie przyjęto miejscowość o największej liczbie ludności. Odczyt jest lokalny i nie zmienia słownika miejscowości.

Publiczna **Mapa** (`/mapa`) pokazuje wzory z lokalizacjami. Wybierz znacznik lub wynik na liście, by otworzyć podgląd i przejść do wydania. Filtry obejmują opis, numer wzoru, nazwę miejscowości, fotografa, serię i zakres lat. Wystarczy jedno wydanie z podanego okresu. Rok wydania może się różnić od roku zrobienia zdjęcia.

Po wskazaniu punktu na mapie możesz znaleźć ujęcia, których pole widzenia go obejmuje, lub miejsca wykonania zdjęć w promieniu 50 m, 200 m lub 1 km. Stożki są przybliżone i nie uwzględniają przeszkód.

**Nałóż plan historyczny** pozwala dopasować skan JPG, PNG lub WebP z północą u góry. Wskaż lewy górny i prawy dolny róg planu na mapie i dostosuj krycie. Plik pozostaje w przeglądarce do przeładowania strony. Aplikacja udostępnia lokalnie Leaflet 1.9.4, a przeglądarka pobiera podkład z serwera [OpenStreetMap](https://www.openstreetmap.org/copyright).

### Pocztówki

W trybie edycji wybierz **Przytnij awers** lub **Przytnij rewers**. Zaznacz prostokąt, a następnie przeciągnij jego środek, bok lub narożnik. Przeciągnięcie poza zaznaczeniem rozpoczyna nowy kadr. Dopiero **Przytnij i zapisz** zmienia skan i tworzy kopię poprzedniej wersji.

Administrator może edytować istniejące wydanie i jego wzór, w tym nakład, tekstowe oznaczenie cenzury, numer cenzury ze słownika i numer wzoru. Zmiana numeru wzoru obejmuje wszystkie jego wydania. Przyciski „Dodaj miasto”, „Dodaj autora” i „Dodaj serię” zapisują wpis słownikowy od razu i wybierają go w formularzu. Przypisanie do wzoru następuje po zapisaniu pocztówki. Nazwy różniące się tylko wielkością liter zwracają istniejący wpis. Przy dodawaniu serii podaj też ID do importu i numer serii.

Lista pozwala filtrować po roku, numerze cenzury i pełnej nazwie tagu. Wielkość liter w tagu nie ma znaczenia. Aby dodać tag do wyszukiwarki i formularza edycji, dopisz go do listy `AVAILABLE_TAGS` w pliku `server.py` i uruchom aplikację ponownie.

### Transkrybcja

Publiczna lista „Transkrybcja” (`/transkrybcja`) obejmuje wyłącznie wydania z tagiem `text`. Wyszukiwanie uwzględnia podsumowanie, opis i numer wzoru. Reset filtrów zachowuje ograniczenie do tego tagu.

Administrator wpisuje podsumowanie, np. „List pielęgniarki do domu”, w edycji pocztówki nad edytorem Markdown. Tekst dotyczy tylko danego wydania i pojawia się pod nazwiskiem fotografa w kolumnie „Dane wzoru”. Aby włączyć do listy starszy egzemplarz, zaznacz tag `text` w edycji i zapisz zmiany.

W starszej bazie aplikacja doda kolumnę `wydanie.wydanie_podsumowanie TEXT` przy pierwszym imporcie lub zapisie opisu bądź podsumowania. Można ją też dodać wcześniej skryptem `sql/05_wydanie_podsumowanie.sql`, jeśli jeszcze nie istnieje.

### Opis wydania w Markdown

Na stronach „Pocztówki”, „Wzory” i „Transkrybcja” administrator może przeciągnąć plik `.md` razem z parą skanów. Przykład dla serii o ID `STENG` przy ustawionej domyślnej miejscowości

```text
st1001.md
st1001 Deutches Haus.jpg
st1002 STENG-87414-gM1 %1942.jpg
```

Opis z `st1001.md` trafi do `wydanie.wydanie_markdown` wydania `STENG-87414-gM1` z 1942 r. Tekst z nazwy awersu nadal służy jako opis nowego wzoru.

- Plik Markdown jest opcjonalny. Nazwa bez `.md` musi odpowiadać całemu prefiksowi awersu lub rewersu, włącznie z zerami wiodącymi. Wielkość liter nie ma znaczenia. W tym przykładzie można użyć też nazwy `st1002.md`.
- Na parę przypada najwyżej jeden opis (UTF-8, również z BOM, do 1 MiB). Brak pasującego skanu lub dwa opisy tej samej pary powodują błąd. Serwer wycofuje całą paczkę przy błędzie importu.
- W API przekaż plik jako kolejne pole `files`. Skrypt `local_import.py` dołącza pasujący plik z katalogu skanów. Skrypt pomija pary z zapisanym już ID w lokalnym pliku JSON. Dla kolejnego egzemplarza użyj nowych numerów skanów.
- Opis jest publiczny i widoczny pod skanami i danymi wydania. W trybie „Edytuj” administrator może wpisać lub wkleić Markdown, skorzystać z przycisków formatowania i podglądu, a następnie zapisać zmiany. Wyczyszczenie pola usuwa opis wyłącznie z tego wydania. Surowy HTML jest wyświetlany jako tekst, obrazy z Markdown nie są pobierane.

Przed uruchomieniem zaktualizuj zależności przez `.venv/bin/pip install -r requirements.txt`. W starszej bazie aplikacja doda brakującą kolumnę `wydanie_markdown TEXT` w transakcji przy pierwszym imporcie lub zapisie tego pola. Skrypt `sql/04_wydanie_markdown.sql` pozwala dodać tę kolumnę ręcznie przed wdrożeniem, jeśli jeszcze jej nie ma.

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

Po znaku `+` możesz podać nazwę główną lub jedną z nazw alternatywnych z pola `miasta.aliases`, oddzielonych przecinkami. Import pomija wielkość liter i traktuje spację, `_` i `-` jako równoważne separatory. Przykładowo alias „Kazimierz nad Wisłą” pasuje do `+Kazimierz_nad_Wisłą` oraz `+Kazimierz-nad-Wisłą`. Dokładna nazwa główna ma pierwszeństwo. Jeśli pozostałe dopasowania wskazują różne miejscowości, import zwraca błąd i wycofuje paczkę. Bez `+` nadal obowiązuje miejscowość domyślna.

Jeśli para skanów ma **niepusty tekst Markdown**, serwer zapisuje osobny egzemplarz z własnymi skanami i dodaje tag `#text` (w bazie `text`). Dotyczy to także ponownego przesłania identycznej treści. Poprzedni egzemplarz pozostaje bez zmian.

Bez tekstu Markdown serwer pomija duplikaty w obrębie tego samego źródła, także w tej samej paczce. Sam tag `#text` lub plik zawierający tylko białe znaki nie wyłącza sprawdzania duplikatów. Serwer porównuje łącznie numer wydania, nakład, pełne oznaczenie cenzury, numer zamówienia i rok wydania. Pusty nakład lub rok traktuje jak 0. Opis wzoru, autor, miejscowość i tagi nie wpływają na porównanie. Serwer nie zapisuje skanów duplikatu ani nie zmienia istniejącego wydania.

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
