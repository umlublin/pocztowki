import json
from contextlib import ExitStack
from pathlib import Path

import requests
from parsers import pair_scans
from dotenv import find_dotenv, load_dotenv
from os import environ as env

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
    for pair in pair_scans(files, lambda file: file.name, 10_000_000):
        status_file = f"{pair.prefix}.json"
        if not read_status(status_file).get("id"):
            edition_id = send_to_server(pair)
            write_status(status_file, {**pair.metadata, 'description': pair.description, 'id': edition_id})


def send_to_server(pair):
    try:
        paths = [pair.front, pair.reverse]
        if pair.markdown is not None:
            paths.append(pair.markdown)
        with ExitStack() as stack:
            files = []
            for path in paths:
                print(path.name)
                files.append(('files', (path.name, stack.enter_context(path.open('rb')))))
            response = requests.post(
                f"{MY_URL}/api/cards/import", files=files,
                timeout=30, headers={"Authorization": f"Bearer {MY_TOKEN}"}
            )
        if response.status_code in (200, 201):
            result = response.json()
            for warning in result.get('warnings', []):
                if warning['code'] == 'duplicate':
                    print(f"Ostrzeżenie: {pair.prefix} to duplikat wydania ID {warning['wydanie_id']}.")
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
    files = [p for p in Path(input_pattern).iterdir() if p.is_file() and p.suffix.lower() in ('.jpg', '.md')]
    read_postcard_scans(files)

if __name__ == '__main__':
    if not IMPORT_PATH:
        raise SystemExit('Ustaw IMPORT_PATH na katalog ze skanami.')
    import_scans(IMPORT_PATH)
