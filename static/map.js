'use strict';

const $ = id => document.getElementById(id);
const query = new URLSearchParams(location.search);
const queue = query.get('tryb') === 'oznaczanie';
const patternId = queue ? null : query.get('wzor_id');
let offset = 0, queueIndex = 0, queueLimit, queueFilters = new URLSearchParams();
const map = L.map('map', {maxZoom: 20, minZoom: 2}).setView([51.248, 22.566], 14);
const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxNativeZoom: 19, maxZoom: 20,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
}).addTo(map);
tiles.on('tileerror', () => $('tileError').hidden = false);
tiles.on('tileload', () => $('tileError').hidden = true);
const pins = L.layerGroup().addTo(map);
const sectors = L.layerGroup().addTo(map);
const editor = $('location');
let pattern, draft, target, targetPin, radiusCircle, active, controller, placement;
let overlay, scanURL, corner;

function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
}

function notify(text = '', error = false) {
    $('notice').textContent = text;
    $('notice').classList.toggle('error', error);
    if (error) $('notice').scrollIntoView({block: 'nearest'});
}

async function request(url, options) {
    const response = await fetch(url, options);
    if (response.status === 404) throw Error('Nie znaleziono wzoru z wydaniami.');
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) throw Error(data?.error || 'Nie udało się pobrać danych mapy.');
    return data;
}

function title(p) {
    return [p.miasto_nazwa, [p.wydawca_key, p.wzor_numer].filter(v => v != null).join('-')].filter(Boolean).join(' · ');
}

const viewer = $('photoViewer');
viewer.onclick = () => viewer.close();
viewer.onclose = () => $('fullPhoto').removeAttribute('src');

function thumbnail(p) {
    const button = element('button', null, 'zoom-photo');
    button.type = 'button';
    button.title = 'Powiększ zdjęcie';
    button.setAttribute('aria-haspopup', 'dialog');
    const img = element('img');
    img.loading = 'lazy';
    img.alt = 'Awers ' + title(p);
    img.src = '/images/' + p.awers_id + '_mini.jpg';
    button.append(img);
    button.onclick = () => {
        $('fullPhoto').alt = img.alt;
        $('fullPhoto').src = '/images/' + p.awers_id + '.jpg';
        viewer.showModal();
    };
    return button;
}

function photo(p, point) {
    const box = element('div', null, 'photo');
    const card = element('a', 'Zobacz wydanie', 'card-link');
    card.href = '/view/' + p.wydanie_id;
    if (p.awers_id) box.append(thumbnail(p));
    const years = [...new Set([p.rok_od, p.rok_do])].filter(Boolean).join('–');
    box.append(element('strong', title(p)),
        element('small', [p.autor_nazwa, p.wydawca_nazwa, years].filter(Boolean).join(' · ')));
    if (p.wzor_opis) box.append(element('div', p.wzor_opis, 'description'));
    if (point) {
        if (point.opis) box.append(element('b', point.opis));
        box.append(element('small', pointInfo(point)));
    }
    box.append(card);
    if (!patternId && !queue) {
        const link = element('a', 'Lokalizacja na mapie', 'card-link');
        link.href = '/mapa?wzor_id=' + p.wzor_id;
        box.append(link);
    }
    return box;
}

function pointInfo(point) {
    return point.azymut == null ? 'Bez kierunku' :
        'Azymut ' + point.azymut + '° · kąt ' + point.kat + '° · ' + point.zasieg + ' m';
}

function icon(text, style = '') {
    const size = Math.max(28, 10 + String(text).length * 8);
    return L.divIcon({className: 'pin ' + style, html: String(text), iconSize: [size, size]});
}

const radians = Math.PI / 180;
function sectorPath(point) {
    const center = [point.lat, point.lon];
    if (point.azymut == null) return [center];
    const phi = point.lat * radians;
    const arc = point.zasieg / 6371000;
    const steps = 2 * Math.ceil(point.kat / 10);
    const path = [center];
    for (let i = 0; i <= steps; i++) {
        const direction = (point.azymut + point.kat * (i / steps - 0.5)) * radians;
        const end = Math.asin(Math.sin(phi) * Math.cos(arc) +
            Math.cos(phi) * Math.sin(arc) * Math.cos(direction));
        const delta = Math.atan2(Math.sin(direction) * Math.sin(arc) * Math.cos(phi),
            Math.cos(arc) - Math.sin(phi) * Math.sin(end));
        path.push([end / radians, point.lon + delta / radians]);
    }
    return path;
}

function drawSector(path, selected = false) {
    if (path.length === 1) return null;
    return L.polygon(path, {color: selected ? '#a44309' : '#006659', weight: 2, interactive: false,
        fillColor: selected ? '#ff9e22' : '#12a68d', fillOpacity: 0.25}).addTo(sectors);
}

function focusOn(path) {
    if (path.length) map.fitBounds(path, {padding: [38, 38], maxZoom: 17});
}

function centerOnTown(center) {
    if (center) {
        map.setView(center.coords, 14, {animate: false});
    } else {
        map.setView([52, 19], 6, {animate: false});
    }
    $('centerNote').textContent = center ? 'Widok początkowy · ' + center.name :
        'Brak współrzędnych miejscowości. Wskaż miejsce na mapie.';
    if (center?.geonames) {
        const source = element('a', 'GeoNames');
        source.href = 'https://www.geonames.org/';
        source.target = '_blank';
        source.rel = 'noopener';
        $('centerNote').append(' · ', source);
    }
    $('centerNote').hidden = false;
}

function resultButton(p, label, description, onClick) {
    const row = element('div', null, 'result');
    if (!patternId && p.awers_id) row.append(thumbnail(p));
    const select = element('button', label, 'select-result');
    if (description) select.append(element('small', description));
    select.onclick = onClick;
    row.append(select);
    return row;
}

function showQueue({patterns, total, limit}) {
    $('counts').textContent = 'Do oznaczenia: ' + total;
    $('results').replaceChildren();
    $('pager').hidden = total <= limit;
    $('previousPage').disabled = offset === 0;
    $('nextPage').disabled = offset + limit >= total;
    $('previousPage').onclick = () => { offset -= limit; load(); };
    $('nextPage').onclick = () => { offset += limit; load(); };
    $('start').hidden = !patterns.length;
    $('start').onclick = () => openQueue(patterns[0], offset);
    for (const [i, p] of patterns.entries()) {
        const index = offset + i;
        $('results').append(resultButton(p, (index + 1) + '. ' + title(p), p.wzor_opis,
            () => openQueue(p, index)));
    }
    if (!total) notify('Brak wzorów do oznaczenia dla wybranych filtrów.');
}

async function openQueue(item, index) {
    controller?.abort();
    const current = controller = new AbortController();
    try {
        const data = await request('/api/mapa?wzor_id=' + item.wzor_id, {signal: current.signal});
        if (current !== controller) return;
        if (!data.can_edit || data.patterns[0].locations.length) {
            await load();
            notify('Lista się zmieniła. Wybierz inny wzór.');
            return;
        }
        queueIndex = index;
        pattern = data.patterns[0];
        $('filters').hidden = $('pager').hidden = true;
        $('selected').hidden = false;
        $('reference').replaceChildren(photo(pattern));
        centerOnTown(data.center);
        editing(true);
        $('selected').parentElement.scrollTop = 0;
    } catch (error) {
        if (current === controller) notify(error.message, true);
    }
}

function leaveQueue(next = null) {
    if (draft.length && !confirm('Porzucić niezapisane lokalizacje?')) return;
    editing(false);
    load(next);
}
$('backQueue').onclick = () => leaveQueue();
$('skip').onclick = () => leaveQueue(queueIndex + 1);

function showResults(patterns) {
    pins.clearLayers();
    sectors.clearLayers();
    $('results').replaceChildren();
    const points = [];
    let count = 0;
    for (const p of patterns) {
        for (const [i, point] of p.locations.entries()) {
            count++;
            const path = sectorPath(point);
            drawSector(path);
            for (const coord of path) points.push(coord);
            const label = patternId ? i + 1 : count;
            const pin = L.marker(path[0], {icon: icon(label), title: title(p)}).addTo(pins);
            const open = () => {
                if (placement) return place(pin.getLatLng());
                focusOn(path);
                L.popup({offset: [0, -12], maxWidth: 240}).setLatLng(path[0])
                    .setContent(photo(p, point)).openOn(map);
            };
            pin.on('click', open);
            const heading = label + '. ' + (patternId ? point.opis || 'Ujęcie' : title(p));
            const description = patternId ? '' : point.opis || p.wzor_opis;
            $('results').append(resultButton(p, heading, description, open));
        }
    }
    $('counts').textContent = 'Wzory: ' + patterns.length + ' · Lokalizacje: ' + count;
    if (target) points.push(target);
    if (radiusCircle) {
        const bounds = radiusCircle.getBounds();
        points.push(bounds.getNorthWest(), bounds.getSouthEast());
    }
    focusOn(points);
    if (!count) notify(patternId ? 'Ten wzór nie ma jeszcze lokalizacji.' :
        'Brak lokalizacji. Zmień filtry lub wybierz wzór z listy „Wzory”, aby zobaczyć jego mapę.');
}

async function load(next = null) {
    controller?.abort();
    const current = controller = new AbortController();
    const filters = queue ? queueFilters : new FormData($('filters'));
    const params = new URLSearchParams(patternId ? {wzor_id: patternId} : filters);
    if (queue) {
        if (next !== null) offset = Math.floor(next / queueLimit) * queueLimit;
        params.set('bez_lokalizacji', '1');
        params.set('offset', offset);
        $('results').replaceChildren();
        $('start').hidden = $('pager').hidden = true;
    }
    radiusCircle?.remove();
    radiusCircle = null;
    if (target) {
        const radius = Number($('radius').value);
        $('targetNote').hidden = Boolean(radius);
        if (radius) {
            params.set('promien', radius);
            radiusCircle = L.circle(target, {radius, color: '#762e74', weight: 2,
                interactive: false, dashArray: '5 5', fillOpacity: 0.05}).addTo(map);
        }
        params.set('lat', target.lat);
        params.set('lon', target.lng);
    }
    notify('Ładowanie mapy…');
    try {
        const data = await request('/api/mapa?' + params, {signal: current.signal});
        if (current !== controller) return;
        notify();
        if (queue) {
            queueLimit = data.limit;
            if (offset && !data.patterns.length) {
                offset = 0;
                return load(next === null ? null : 0);
            }
            showQueue(data);
            if (next !== null && data.total) {
                if (next >= data.total && offset) return load(0);
                const index = next % data.total;
                return openQueue(data.patterns[index - offset], index);
            }
            return;
        }
        if (patternId) {
            $('centerNote').hidden = true;
            if (!data.patterns[0].locations.length) centerOnTown(data.center);
            pattern = data.patterns[0];
            $('selected').hidden = false;
            $('reference').replaceChildren(photo(pattern));
            $('edit').hidden = !data.can_edit;
            $('edit').textContent = pattern.locations.length ? 'Edytuj lokalizacje' : 'Dodaj lokalizację';
        }
        showResults(data.patterns);
        if (patternId && query.get('dodaj') === '1') {
            query.delete('dodaj');
            history.replaceState(null, '', location.pathname + '?' + query);
            if (data.can_edit && !pattern.locations.length) editing(true);
        }
    } catch (error) {
        if (current === controller) notify(error.message, true);
    }
}

function placing(mode, hint) {
    placement = mode;
    map.closePopup();
    $('map').classList.toggle('placing', Boolean(mode));
    $('instruction').hidden = !mode;
    $('instruction').replaceChildren();
    if (corner) {
        corner.remove();
        corner = null;
    }
    if (mode) {
        const cancel = element('button', 'Anuluj');
        cancel.onclick = () => placing(null);
        $('instruction').append(hint, cancel);
    }
}

function pointAt(latlng) {
    return {lat: +latlng.lat.toFixed(7), lon: +latlng.wrap().lng.toFixed(7)};
}

function place(latlng) {
    const mode = placement;
    if (!mode) return;
    if (mode === 'northWest') {
        placing('southEast', 'Wskaż prawy dolny róg planu.');
        corner = L.circleMarker(latlng, {radius: 6, interactive: false}).addTo(map);
        return;
    }
    if (mode === 'southEast') {
        const nw = corner.getLatLng();
        if (nw.lat <= latlng.lat || nw.lng >= latlng.lng) {
            notify('Drugi róg musi być na południowy wschód od pierwszego.', true);
            return;
        }
        overlay?.remove();
        overlay = L.imageOverlay(scanURL, [nw, latlng], {opacity: $('opacity').value / 100}).addTo(map);
        notify();
    } else if (mode === 'target') {
        target = latlng.wrap();
        targetPin?.remove();
        targetPin = L.marker(target, {icon: icon('×', 'focus'), interactive: false}).addTo(map);
        $('target').textContent = 'Zmień wskazany punkt';
        load();
    } else if (mode === 'add') {
        draft.push({...pointAt(latlng), azymut: null, kat: 60, zasieg: 200, opis: ''});
        choose(draft.length - 1);
    } else if (mode === 'move') {
        Object.assign(draft[active], pointAt(latlng));
        choose(active);
    } else if (mode === 'aim') {
        if (!setDirection(draft[active], latlng)) {
            notify('Wskaż cel w odległości od 1 m do 50 km.', true);
            return;
        }
        choose(active);
    }
    placing(null);
}
map.on('click', event => place(event.latlng));

function bearingTo(point, latlng) {
    const phi = point.lat * radians, end = latlng.lat * radians;
    const delta = (latlng.lng - point.lon) * radians;
    const bearing = Math.atan2(Math.sin(delta) * Math.cos(end),
        Math.cos(phi) * Math.sin(end) - Math.sin(phi) * Math.cos(end) * Math.cos(delta));
    return (bearing / radians + 360) % 360;
}

function setDirection(point, latlng) {
    const length = L.latLng(point.lat, point.lon).distanceTo(latlng);
    if (length < 1 || length > 50000) return false;
    point.azymut = +bearingTo(point, latlng).toFixed(2) % 360;
    point.zasieg = Math.min(50000, Math.ceil(length + 0.1));
    return true;
}

function sectorHandles(point, path, polygon) {
    // Pozycja 0 to aparat, a 1 i ostatnia to końce łuku.
    const positions = arc => [arc[arc.length / 2], arc[1], arc[arc.length - 1]];
    const handles = positions(path).map((position, index) => {
        const angle = index !== 0;
        const size = angle ? 16 : 22;
        return L.marker(position, {
            icon: L.divIcon({className: angle ? 'angle-handle' : 'direction-handle', iconSize: [size, size]}),
            title: angle ? 'Przeciągnij, aby zmienić kąt widzenia' : 'Przeciągnij, aby zmienić kierunek i zasięg',
            draggable: true, autoPan: true, zIndexOffset: angle ? 900 : 1000
        }).addTo(pins);
    });
    function update() {
        const arc = sectorPath(point);
        polygon.setLatLngs(arc);
        positions(arc).forEach((position, i) => handles[i].setLatLng(position));
    }
    handles.forEach((handle, i) => {
        handle.on('drag', () => {
            if (!editor.checkValidity()) return;
            const target = handle.getLatLng();
            if (i === 0) {
                if (!setDirection(point, target)) return;
                editor.elements.azymut.value = point.azymut;
                editor.elements.zasieg.value = point.zasieg;
            } else {
                // Najkrótsza różnica azymutów działa również przy przejściu przez północ.
                const delta = (bearingTo(point, target) - point.azymut + 540) % 360 - 180;
                point.kat = Math.max(1, Math.min(180, Math.round(2 * Math.abs(delta))));
                editor.elements.kat.value = $('angleRange').value = point.kat;
            }
            update();
        });
        handle.on('dragend', () => {
            update();
            editor.reportValidity();
        });
    });
}

function redrawDraft() {
    sectors.clearLayers();
    pins.clearLayers();
    $('directionHelp').hidden = draft[active]?.azymut == null;
    $('angleRange').value = draft[active]?.kat ?? 60;
    draft.forEach((point, index) => {
        const path = sectorPath(point);
        const polygon = drawSector(path, index === active);
        if (polygon && index === active) sectorHandles(point, path, polygon);
        const pin = L.marker([point.lat, point.lon], {
            draggable: !placement, icon: icon(index + 1, index === active ? 'active' : '')
        }).addTo(pins);
        pin.on('click', () => {
            if (placement) return place(pin.getLatLng());
            if (editor.reportValidity()) choose(index);
        });
        pin.on('dragend', () => {
            if (!editor.reportValidity()) return redrawDraft();
            Object.assign(point, pointAt(pin.getLatLng()));
            choose(index);
        });
    });
}

function choose(index) {
    placing(null);
    notify();
    active = index;
    if (!queue) $('counts').textContent = 'Wzory: 1 · Lokalizacje: ' + draft.length;
    $('saveNext').disabled = $('save').disabled = queue && !draft.length;
    $('tabs').replaceChildren();
    draft.forEach((point, i) => {
        const button = element('button', i + 1);
        button.title = point.opis || 'Ujęcie ' + (i + 1);
        button.setAttribute('aria-pressed', String(i === active));
        button.onclick = () => {
            if (!editor.reportValidity()) return;
            choose(i);
            map.panTo([point.lat, point.lon]);
        };
        $('tabs').append(button);
    });
    editor.hidden = !draft.length;
    for (const input of editor.querySelectorAll('input[name]')) {
        input.disabled = !draft.length;
        input.value = draft[active]?.[input.name] ?? '';
    }
    $('add').disabled = draft.length >= 100;
    redrawDraft();
}

function editing(enabled) {
    placing(null);
    $('editor').hidden = !enabled;
    $('queueNav').hidden = !queue || !enabled;
    $('cancel').hidden = queue;
    $('edit').hidden = enabled;
    $('results').hidden = enabled;
    draft = enabled ? pattern.locations.map(point => ({...point})) : null;
    if (enabled) {
        choose(0);
        if (!draft.length) $('add').click();
    } else if (queue) {
        pins.clearLayers();
        sectors.clearLayers();
        $('selected').hidden = true;
        $('filters').hidden = false;
    } else {
        notify();
        showResults([pattern]);
    }
}
$('edit').onclick = () => editing(true);
$('cancel').onclick = () => editing(false);
$('add').onclick = () => {
    if (editor.reportValidity()) placing('add', 'Kliknij miejsce wykonania zdjęcia.');
};
$('move').onclick = () => placing('move', 'Wskaż nowe miejsce wykonania zdjęcia.');
$('aim').onclick = () => {
    if (editor.reportValidity()) placing('aim', 'Kliknij cel zdjęcia, aby ustawić kierunek i zasięg.');
};
$('remove').onclick = () => {
    draft.splice(active, 1);
    choose(Math.max(0, active - 1));
};
editor.onchange = event => {
    if (['lat', 'lon'].includes(event.target.name) && editor.checkValidity()) {
        const point = draft[active];
        map.panTo([point.lat, point.lon]);
    }
};
editor.onsubmit = event => event.preventDefault();
editor.oninput = event => {
    if (event.target === $('angleRange')) editor.elements.kat.value = event.target.value;
    if (!editor.checkValidity()) return;
    for (const input of editor.querySelectorAll('input[name]')) {
        draft[active][input.name] = input.name === 'opis' ? input.value : input.value === '' ? null : input.valueAsNumber;
    }
    redrawDraft();
};
$('save').onclick = () => save(false);
$('saveNext').onclick = () => save(true);
async function save(advance) {
    if (!editor.reportValidity()) return;
    placing(null);
    if (!draft.length && pattern.locations.length && !confirm('Usunąć wszystkie lokalizacje tego wzoru?')) return;
    $('editor').inert = $('queueNav').inert = $('map').inert = true;
    try {
        await request('/api/wzory/' + pattern.wzor_id + '/lokalizacje', {
            method: 'PUT', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({original_ids: pattern.locations.map(p => p.id), locations: draft})
        });
        editing(false);
        $('edit').hidden = true;
        await load(advance ? queueIndex : null);
    } catch (error) {
        notify(error.message, true);
    } finally {
        $('editor').inert = $('queueNav').inert = $('map').inert = false;
    }
}

$('scan').onchange = () => {
    const file = $('scan').files[0];
    if (!file) return;
    $('clearPlan').click();
    if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
        notify('Wybierz obraz JPG, PNG lub WebP.', true);
        return;
    }
    scanURL = URL.createObjectURL(file);
    $('preview').onload = () => {
        $('preview').hidden = $('planOptions').hidden = false;
        $('align').click();
    };
    $('preview').onerror = () => notify('Nie udało się odczytać obrazu.', true);
    $('preview').src = scanURL;
};
$('opacity').oninput = () => overlay?.setOpacity($('opacity').value / 100);
$('align').onclick = () => placing('northWest', 'Wskaż lewy górny róg planu.');
$('clearPlan').onclick = () => {
    placing(null);
    overlay?.remove();
    overlay = null;
    if (scanURL) URL.revokeObjectURL(scanURL);
    $('scan').value = '';
    $('preview').hidden = $('planOptions').hidden = true;
};
$('target').onclick = () => placing('target', 'Wskaż na mapie budynek lub inny obiekt.');
$('radius').onchange = () => {
    if (target) load();
    else $('target').click();
};
$('filters').onsubmit = event => {
    event.preventDefault();
    placing(null);
    offset = 0;
    if (queue) queueFilters = new URLSearchParams(new FormData($('filters')));
    load();
};
$('filters').onreset = () => {
    placing(null);
    offset = 0;
    queueFilters = new URLSearchParams();
    target = null;
    targetPin?.remove();
    $('targetNote').hidden = true;
    $('target').textContent = 'Wskaż punkt na mapie';
    setTimeout(load, 0);
};
document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !viewer.open) placing(null);
});
window.addEventListener('beforeunload', event => {
    if (draft && JSON.stringify(draft) !== JSON.stringify(pattern.locations)) {
        event.preventDefault();
        event.returnValue = true;
    }
});
if (!patternId) {
    if (queue) {
        $('save').textContent = 'Zapisz i wróć do listy';
        $('save').classList.remove('primary');
    }
    $('filters').hidden = false;
    $('spatialFilters').hidden = queue;
    $('queueHint').hidden = !queue;
    request('/api/filters').then(data => {
        for (const row of data.miasta) $('filters').elements.miasto_id.add(new Option(row.miasto_nazwa, row.miasto_id));
        for (const row of data.autorzy) $('filters').elements.autor_id.add(new Option(row.autor_nazwa, row.autor_id));
        for (const row of data.wydawcy) $('filters').elements.wydawca_id.add(new Option(row.wydawca_nazwa, row.wydawca_id));
    }).catch(error => notify(error.message, true));
}
load();
