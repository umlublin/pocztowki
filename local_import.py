import re
from pathlib import Path

import requests
from server import SQLITE_MAX_INTEGER
from parsers import parse_postcard_meta
from dotenv import find_dotenv, load_dotenv
from os import environ as env

IMPORT_PATH = "import"
SCAN_FILENAME = re.compile(r'.*?(?<![0-9])(?P<number>[0-9]{1,19})\s+(?P<metadata>.+)\.jpg', re.IGNORECASE)
ENV_FILE = find_dotenv()
if ENV_FILE:
    print("Load .env values from", ENV_FILE)
    load_dotenv(ENV_FILE)

MY_TOKEN = env.get("MY_TOKEN")
MY_URL = env.get("MY_URL")

def read_postcard_scans(files):
    if not files or len(files) % 2:
        raise ValueError('Upuść pary plików JPG: po jednym awersie i rewersie.')
    scans = []
    numbers = set()
    for file in files:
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
    for front, reverse in zip(scans[::2], scans[1::2]):
        metadata = parse_postcard_meta(reverse[2])
        print(metadata)
        if not metadata or not metadata['autor'].strip():
            raise ValueError(f'Nieprawidłowe dane rewersu: {reverse[1].name}.')
        if max(int(metadata['wydanie_naklad']), int(metadata['wzor_numer'])) > SQLITE_MAX_INTEGER:
            raise ValueError(f'Za duża wartość liczbowa w nazwie: {reverse[1].name}.')
        #             front_filename, reverse_filename, description, metadata)
        metadata['description'] = front[2]
        send_to_server(front[1], reverse[1], metadata)

def send_to_server(front_filename, reverse_filename, metadata):
    print(front_filename.name)
    print(reverse_filename.name)
    print(metadata) #narazie ignorujemy
    try:
      response=requests.post(f"{MY_URL}/api/cards/import",
                  files={'file1':(front_filename.name,open(front_filename,'rb')),
                         'file2':(reverse_filename.name,open(reverse_filename,'rb'))
                         },timeout=30, headers={"Authorization": f"Bearer {MY_TOKEN}"})
      response.raise_for_status()
      print("Sukces:", response.status_code)
    except requests.exceptions.RequestException as e:
      print("Błąd:", e)

def import_scans(input_pattern):
    pattern_path = Path(input_pattern)
    tmp = pattern_path.glob("*.jpg")
    files = [p for p in tmp if p.is_file()]
    read_postcard_scans(files)

if __name__ == '__main__':
    import_scans(IMPORT_PATH)