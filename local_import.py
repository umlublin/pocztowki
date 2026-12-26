import re
from pathlib import Path

from server import SQLITE_MAX_INTEGER

IMPORT_PATH = "import"

SCAN_FILENAME = re.compile(r'.*?(?<![0-9])(?P<number>[0-9]{1,19})\s+(?P<metadata>.+)\.jpg', re.IGNORECASE)

def parse_kilo(text):
    if text[-1] == 'k':
        return int(text[:-1])*1000
    return int(text)

def parse_postcard_meta(text: str) -> dict:
  """
  Parsuje ciąg znaków z metadanymi pocztówki.
  Format: numer_wzoru naklad [cenzura] [zamowienie] [%rok] [@autor] [#tag ...] [+miejscowosc]
  """
  # 1. Rozdzielamy część pozycyjną (przed pierwszym znakiem %, @, # lub +)
  #    od części z parametrami dodatkowymi.
  match_extra = re.search(r"[%@#\+]", text)
  if match_extra:
    positional_part = text[: match_extra.start()].strip()
    extra_part = text[match_extra.start() :].strip()
  else:
    positional_part = text.strip()
    extra_part = ""

  # 2. Parsowanie parametrów pozycyjnych
  tokens = positional_part.split()
  result = {
      "wydawca_id": tokens[0].split("-")[0] if len(tokens) > 0 else None,
      "wzor_numer": tokens[0].split("-")[1] if len(tokens) > 0 else None,
      "wydanie_numer": tokens[0] if len(tokens) > 0 else None,
      "wydanie_naklad": parse_kilo(tokens[1]) if len(tokens) > 1 else 0,
      "cenzura_numer": "-".join(tokens[2].split("-")[0:2]) if len(tokens) > 2 else None,
      "wydanie_cenzura": tokens[2] if len(tokens) > 2 else None,
      "wydanie_zamowienie": tokens[3] if len(tokens) > 3 else None,
      "wydanie_rok": 0,
      "autor": None,
      "wydanie_tag": [],
      "miasto": None,
  }

  # 3. Parsowanie parametrów dodatkowych (łapie wszystko do kolejnego znacznika lub końca linii)
  #    Dzięki temu zadziałają też wartości ze spacjami, np. "@Jan Kowalski" czy "+Lublin Stare Miasto"
  pattern = r"([%@#\+])([^%@#\+]+)"
  for prefix, value in re.findall(pattern, extra_part):
    value = value.strip()
    if not value:
      continue

    if prefix == "%":
      result["wydanie_rok"] = int(value) if len(value) > 1 else 0
    elif prefix == "@":
      result["autor"] = value
    elif prefix == "#":
      result["wydanie_tag"].append(value)
    elif prefix == "+":
      result["miasto"] = value

  return result

def read_postcard_scans(files):
    if not files or len(files) % 2:
        raise ValueError('Upuść pary plików JPG: po jednym awersie i rewersie.')
    scans = []
    numbers = set()
    for file in files:
        # print(file.name)
        match = SCAN_FILENAME.fullmatch(file.name or '')
        if not match or not match['metadata'].strip():
            raise ValueError(f'Nieprawidłowa nazwa pliku: {file.name}.')
        number = int(match['number'])
        if number in numbers:
            raise ValueError(f'Powtarza się numer skanu {number}.')
        numbers.add(number)
        scans.append((number, file, match['metadata'].strip()))
    #0 - name, 1- filename, 2 - metadata
    scans.sort(key=lambda scan: scan[0])
    pairs = []
    for front, reverse in zip(scans[::2], scans[1::2]):
        metadata = parse_postcard_meta(reverse[2])
        print(metadata)
        if not metadata or not metadata['autor'].strip():
            raise ValueError(f'Nieprawidłowe dane rewersu: {reverse[1].name}.')
        if max(int(metadata['wydanie_naklad']), int(metadata['wzor_numer'])) > SQLITE_MAX_INTEGER:
            raise ValueError(f'Za duża wartość liczbowa w nazwie: {reverse[1].name}.')
        #             front_filename, reverse_filename, description, metadata)
        pairs.append((front[1], reverse[1], front[2], metadata))
    return pairs

def import_scans(input_pattern):
    pattern_path = Path(input_pattern)
    tmp = pattern_path.glob("*.jpg")

    files = [p for p in tmp if p.is_file()]
    #
    # for input_file in files:
    #     # Pomijamy ewentualne katalogi, które mogłyby pasować do wzorca (np. *.*)
    #     if not input_file.is_file():
    #         continue
    #     print(input_file)

    read_postcard_scans(files)

if __name__ == '__main__':
    import_scans(IMPORT_PATH)