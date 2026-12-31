import json
import re
from pathlib import Path

import requests
from parsers import parse_postcard_meta
from dotenv import find_dotenv, load_dotenv
from os import environ as env

SCAN_FILENAME = re.compile(r'(?P<prefix>.*?(?<![0-9])(?P<number>[0-9]{1,19}))\s+(?P<metadata>.+)\.jpg', re.IGNORECASE)
ENV_FILE = find_dotenv()
if ENV_FILE:
    print("Load .env values from", ENV_FILE)
    load_dotenv(ENV_FILE)

IMPORT_PATH = env.get("IMPORT_PATH")
# IMPORT_PATH = 'D:/historia/pocztowki_skan/!nowe/61-Z Ruch-Wieleobrazów crop/'  #zaimportowane
#IMPORT_PATH = 'D:/historia/pocztowki_skan/!nowe/27-Z Ruch-Wieleobrazów crop/' #zaimportowane
# IMPORT_PATH = 'D:/historia/pocztowki_skan/!nowe/27- Ruch-z allegro/'
#IMPORT_PATH = 'D:/historia/pocztowki_skan/!nowe/27- Ruch Nowy skan crop/'

MY_TOKEN = env.get("MY_TOKEN")
MY_URL = env.get("MY_URL")

def read_status(json_filename):
    try:
      with open(IMPORT_PATH + '/' + json_filename, "r", encoding="utf-8") as plik:
        return json.load(plik)
    except FileNotFoundError:
        return {}


def write_status(json_filename, metadata):
    with open(IMPORT_PATH + '/' + json_filename, "w", encoding="utf-8") as plik:
        json.dump(metadata, plik, ensure_ascii=False, indent=4)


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
        prefix = match['prefix']
        if number in numbers:
            raise ValueError(f'Powtarza się numer skanu {number}.')
        numbers.add(number)
        scans.append((prefix, file, match['metadata'].strip()))
    #0 - name, 1- filename, 2 - metadata
    scans.sort(key=lambda scan: scan[0])
    for front, reverse in zip(scans[::2], scans[1::2]):
        metadata = parse_postcard_meta(reverse[2])
        # print(metadata)
        if not metadata or not metadata['wydanie_numer'].strip():
            raise ValueError(f'Nieprawidłowe dane rewersu: {reverse[1].name}.')
        if max(int(metadata['wydanie_naklad']), int(metadata['wzor_numer'])) > 10_000_000:
            raise ValueError(f'Za duża wartość liczbowa w nazwie: {reverse[1].name}.')
        #             front_filename, reverse_filename, description, metadata)
        metadata['description'] = front[2]
        status=read_status(f"{front[0]}.json")
        id=status.get("id",None)
        if not id:
            id = send_to_server(front[0], front[1], reverse[1])
            metadata['id'] = id
            write_status(f"{front[0]}.json", metadata)


def send_to_server(prefix, front_filename, reverse_filename):
    print(front_filename.name)
    print(reverse_filename.name)
    try:
        with front_filename.open('rb') as front, reverse_filename.open('rb') as reverse:
            response = requests.post(
                f"{MY_URL}/api/cards/import",
                files=[('files', (front_filename.name, front)), ('files', (reverse_filename.name, reverse))],
                timeout=30, headers={"Authorization": f"Bearer {MY_TOKEN}"}
            )
        if response.status_code in (200, 201):
            result = response.json()
            for warning in result.get('warnings', []):
                if warning['code'] == 'duplicate':
                    print(f"Ostrzeżenie: {prefix} to duplikat wydania ID {warning['wydanie_id']}.")
                    return warning['wydanie_id']
            if result['wydania']:
                print("Sukces:", result['wydania'][0])
                return result['wydania'][0]
        elif response.status_code == 400:
            print("Validation error:", response.json())
        else:
            response.raise_for_status()
    except requests.exceptions.RequestException as e:
        print("Error:", e)
    return None

def import_scans(input_pattern):
    pattern_path = Path(input_pattern)
    tmp = pattern_path.glob("*.jpg")
    files = [p for p in tmp if p.is_file()]
    read_postcard_scans(files)

if __name__ == '__main__':
    if not IMPORT_PATH:
        raise SystemExit('Ustaw IMPORT_PATH na katalog ze skanami.')
    import_scans(IMPORT_PATH)
