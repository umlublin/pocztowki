import re
from dataclasses import dataclass


def parse_kilo(text):
    if text[-1] == 'k':
        return int(text[:-1])*1000
    return int(text)

def parse_postcard_meta(text: str) -> dict:
  """
  Parsuje ciąg znaków z metadanymi pocztówki.
  Format: numer_wzoru naklad [cenzura] [zamowienie] [%rok] [@autor] [#tag ...] [+miejscowosc] [&zrodlo]
  """
  # 1. Rozdzielamy część pozycyjną (przed pierwszym znakiem %, @, #, + lub &)
  #    od części z parametrami dodatkowymi.
  match_extra = re.search(r"[%@#+&]", text)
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
      "zrodlo": None,
  }

  # 3. Parsowanie parametrów dodatkowych (łapie wszystko do kolejnego znacznika lub końca linii)
  #    Dzięki temu zadziałają też wartości ze spacjami, np. "@Jan Kowalski" czy "+Lublin Stare Miasto"
  pattern = r"([%@#+&])([^%@#+&]*)"
  for prefix, value in re.findall(pattern, extra_part):
    value = value.strip()
    if prefix == "&":
      if not value or result["zrodlo"] is not None:
        raise ValueError("Podaj jeden niepusty kod źródła po &.")
      result["zrodlo"] = value
      continue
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


SCAN_FILENAME = re.compile(
    r'(?P<prefix>.*?(?<![0-9])(?P<number>[0-9]{1,19}))\s+(?P<metadata>.+)\.jpg', re.IGNORECASE
)


@dataclass
class ScanPair:
    prefix: str
    front: object
    reverse: object
    description: str
    metadata: dict
    markdown: object = None


def pair_scans(files, filename, max_value):
    """Wspólne reguły dla plików lokalnych i plików przesłanych do API."""
    scans = {}
    descriptions = {}
    for file in files:
        name = filename(file) or ''
        if name.lower().endswith('.md'):
            key = name[:-3].casefold()
            if key in descriptions:
                raise ValueError(f'Powtarza się plik opisu: {name}.')
            descriptions[key] = file
            continue
        match = SCAN_FILENAME.fullmatch(name)
        if not match or not match['metadata'].strip():
            raise ValueError(f'Nieprawidłowa nazwa pliku: {name}.')
        number = int(match['number'])
        if number in scans:
            raise ValueError(f'Powtarza się numer skanu {number}.')
        scans[number] = (match['prefix'], file, match['metadata'].strip())

    if not scans or len(scans) % 2:
        raise ValueError('Upuść pary plików JPG: po jednym awersie i rewersie.')
    ordered = [scans[number] for number in sorted(scans)]
    pairs = []
    for (prefix, front, description), (back_prefix, reverse, text) in zip(ordered[::2], ordered[1::2]):
        matches = [descriptions.pop(key) for key in (prefix.casefold(), back_prefix.casefold())
                   if key in descriptions]
        if len(matches) > 1:
            raise ValueError(f'Wybierz tylko jeden opis Markdown dla pary {prefix} i {back_prefix}.')
        try:
            metadata = parse_postcard_meta(text)
            number = int(metadata['wzor_numer'])
        except (IndexError, ValueError, TypeError):
            raise ValueError(f'Nieprawidłowe dane rewersu: {filename(reverse)}.') from None
        if max(metadata['wydanie_naklad'], number) > max_value:
            raise ValueError(f'Za duża wartość liczbowa w nazwie: {filename(reverse)}.')
        pairs.append(ScanPair(prefix, front, reverse, description, metadata, matches[0] if matches else None))
    if descriptions:
        unmatched = next(iter(descriptions.values()))
        raise ValueError(f'Brak skanu o prefiksie pasującym do pliku {filename(unmatched)}.')
    return pairs
