"""Dane profilu przekazane przez Auth0 przy logowaniu."""

import json


PROVIDERS = {'google-oauth2': 'Google', 'google': 'Google', 'facebook': 'Facebook'}
CREDENTIALS = {'accesstoken', 'accesstokensecret', 'refreshtoken', 'idtoken',
               'clientsecret', 'password', 'token'}

FIELD_LABELS = {
    'name': 'Nazwa wyświetlana',
    'nickname': 'Pseudonim',
    'given_name': 'Imię',
    'family_name': 'Nazwisko',
    'preferred_username': 'Nazwa użytkownika',
    'email': 'Adres e-mail',
    'email_verified': 'Potwierdzony adres e-mail',
    'phone_number': 'Numer telefonu',
    'phone_number_verified': 'Potwierdzony numer telefonu',
    'picture': 'Adres zdjęcia',
    'locale': 'Język i region',
    'updated_at': 'Ostatnia aktualizacja',
    'sub': 'Identyfikator użytkownika',
    'iss': 'Wystawca',
    'aud': 'Odbiorca',
    'iat': 'Czas wystawienia',
    'exp': 'Czas wygaśnięcia',
}


def is_credential(key):
    # Pola niestandardowe mogą mieć prefiks URL i różne konwencje nazewnictwa.
    name = key.rsplit('/', 1)[-1].replace('_', '').replace('-', '').casefold()
    return name in CREDENTIALS


def profile_data(value):
    # Dane powiązanych kont (identities) też mogą zawierać tokeny dostępu.
    if isinstance(value, dict):
        return {key: profile_data(item) for key, item in value.items()
                if not is_credential(key)}
    if isinstance(value, list):
        return [profile_data(item) for item in value]
    return value


def identity_provider(claims):
    # Auth0 zwykle zapisuje identyfikator w postaci „dostawca|id”.
    subject = claims.get('sub')
    prefix = subject.split('|', 1)[0] if isinstance(subject, str) and '|' in subject else None
    candidates = [claims.get('provider'), claims.get('connection'), prefix]
    identities = claims.get('identities')
    if isinstance(identities, list) and len(identities) == 1 and isinstance(identities[0], dict):
        candidates.extend([identities[0].get('provider'), identities[0].get('connection')])
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.casefold() in PROVIDERS:
            return PROVIDERS[candidate.casefold()]
    return 'Nieustalony'


def profile_fields(claims):
    # Najpierw znane pola, potem wszystkie pozostałe, również niestandardowe.
    for key in dict.fromkeys([*FIELD_LABELS, *claims]):
        if key in claims:
            value = claims[key]
            if isinstance(value, bool):
                value = 'Tak (true)' if value else 'Nie (false)'
            elif not isinstance(value, str) or not value:
                value = json.dumps(value, ensure_ascii=False, indent=2)
            yield key, FIELD_LABELS.get(key), value
