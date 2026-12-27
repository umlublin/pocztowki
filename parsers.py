import re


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