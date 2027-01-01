"""Konta katalogu i uprawnienia do źródeł oraz wydań."""


def register_user(db, claims):
    """Zapamiętaj tylko dane potrzebne do rozpoznania konta w katalogu."""
    sub = claims['sub']
    name = claims.get('name') or claims.get('nickname') or claims.get('preferred_username')
    db.execute("""
        INSERT INTO users (sub, name, email) VALUES (?, ?, ?)
        ON CONFLICT(sub) DO UPDATE SET name = excluded.name, email = excluded.email
    """, (sub, name, claims.get('email')))


def account_access(db, sub, admins):
    account = db.execute('SELECT user_id FROM users WHERE sub = ?', (sub,)).fetchone()
    user_id = account['user_id'] if account else None
    sources = {row['zrodlo_id']: row['zrodla_nazwa'] for row in db.execute(
        'SELECT zrodlo_id, zrodla_nazwa FROM zrodla WHERE administrator_id = ? ORDER BY zrodlo_id',
        (user_id,)
    )}
    return dict(user_id=user_id, is_admin=sub in admins, managed_sources=sources,
                can_import=sub in admins or bool(sources))


def can_edit(user, card):
    return bool(user.get('is_admin') or (
        user.get('user_id') and user['user_id'] == card['added_by']
        and card['zrodlo_id'] in user['managed_sources']
    ))


def can_edit_pattern(db, user, card):
    if user.get('is_admin'):
        return True
    if not can_edit(user, card):
        return False
    # Wspólny wzór można zmieniać tylko mając prawo do każdego jego wydania.
    return db.execute("""
        SELECT 1 FROM wydanie w LEFT JOIN zrodla s ON w.zrodlo_id = s.zrodlo_id
        WHERE w.wzor_id = ? AND (w.added_by IS NOT ? OR s.administrator_id IS NOT ?) LIMIT 1
    """, (card['wzor_id'], user['user_id'], user['user_id'])).fetchone() is None
