update wydanie
set cenzura_id = NULL where wydanie_cenzura is NULL;

#poprawic cenzure na
http://127.0.0.1:5000/view/6
http://127.0.0.1:5000/view/7
http://127.0.0.1:5000/view/324

# wszystkie rozbieznosci
select
wydanie.wydanie_rok,
cenzura.year_from
from wydanie join cenzura on wydanie.cenzura_id = cenzura.cenzura_id
where wydanie.cenzura_id is not NULL and wydanie.wydanie_rok = 0

#poprawienie
UPDATE wydanie
SET wydanie_rok = cenzura.year_from
FROM cenzura
WHERE wydanie.cenzura_id = cenzura.cenzura_id
  AND wydanie.wydanie_rok = 0
  AND cenzura.year_from IS NOT NULL
  AND cenzura.year_from > 0;